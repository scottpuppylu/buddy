param(
    [switch]$DryRun,
    # 只管聊天服務 xl-host 這一件：看（State）、開（Start）、停（Stop），印一個字就結束。Line.ps1 用這個，開的方法只有這裡一份。
    [ValidateSet('', 'State', 'Start', 'Stop')]
    [string]$XlHost = ''
)

# 背景恢復迴圈：給 Windows 的工作排程器在登入時和每 5 分鐘跑一次（安裝不會自動加；要的話自己加一個，例如取名「Buddy Watchdog」，執行 LineWatchdog.vbs）。
#   1. 檢查 bridge 18791 與 DSH 18792；任一不健康就以 hidden 方式執行 Line.ps1 -Action AutoStart。
#      手機設定頁和 App 的對外連線由 bridge 自己開關，這裡不看也不補。
#   2. 實際執行時每次寫一行到 runtime/phone/watchdog.log；-DryRun 只做唯讀檢查並印出計畫，
#      不啟程序、不執行其他腳本、不寫 log、不改任何檔案。
# 本腳本不啟動桌面程式、不呼叫 Manage.ps1 的登入動作、不改排程工作；不對 18791/18792 送 POST。
# 同一時間只跑一輪（具名 Mutex；名字跟著資料夾，同一台電腦有兩份也不會互相擋）。
$ErrorActionPreference = 'Continue'

$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$runtime = Join-Path $root 'runtime\phone'
$folderTag = -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($root.TrimEnd('\').ToLowerInvariant()))[0..7] | ForEach-Object { $_.ToString('x2') })
$logPath = Join-Path $runtime 'watchdog.log'
$lineOutLog = Join-Path $runtime 'watchdog-manage-line.log'
$lineErrLog = Join-Path $runtime 'watchdog-manage-line.err.log'
$bridgeHealthUrl = 'http://127.0.0.1:18791/health'
$dshHealthUrl = 'http://127.0.0.1:18792/health'
# AutoStart 每做完一步就寫一次 autostart-step.txt。超過 $autoStartTimeoutSeconds 秒沒有新進度才收掉；
# 有進度就繼續等，最多 $autoStartMaxSeconds 秒（排程工作本身 10 分鐘會被系統結束，前後的檢查最多約 2 分鐘）。
$autoStartStepPath = Join-Path $runtime 'autostart-step.txt'
$autoStartTimeoutSeconds = 180
$autoStartMaxSeconds = 420

$script:bridgeRunning = $null
$script:bridgeApp = $null

function Test-BridgeHealth {
    # 順便記下她正在回的那一則跑了幾秒（running_job_age_s；503 的內容也有），寫進 log 的 running=。
    # 要不要重啟由 Line.ps1 Repair-Bridge 決定（她正在回話、還沒超過設定頁的上限就先不重啟）。
    # 手機 App 開著時 /health 多一欄 app（關著沒有這欄）。門口和它的 cloudflared 由 bridge 自己重開，這裡只看、只記。
    $script:bridgeRunning = $null
    $script:bridgeApp = $null
    try {
        $health = Invoke-RestMethod $bridgeHealthUrl -TimeoutSec 2
        $script:bridgeRunning = $health.running_job_age_s
        if ($health.app) {
            $script:bridgeApp = if (-not $health.app.gateway) { 'DOWN' } elseif (-not $health.app.tunnel) { 'NO-TUNNEL' } else { 'OK' }
            if ($script:bridgeApp -ne 'OK' -and $health.app.last_error) { $script:bridgeApp += '(' + $health.app.last_error + ')' }
        }
        return $health.status -eq 'ok'
    }
    catch {
        $detail = $_.ErrorDetails
        try { if ($detail -and $detail.Message) { $script:bridgeRunning = ($detail.Message | ConvertFrom-Json).running_job_age_s } }
        catch { $script:bridgeRunning = $null }
        return $false
    }
}

function Get-DshState {
    # OK：引擎已就緒；NOTREADY：服務有回應、引擎還在啟動或自行重試中（AutoStart 救不了，不必跑）；DOWN：服務沒回應。
    try { $health = Invoke-RestMethod $dshHealthUrl -TimeoutSec 2 }
    catch { return 'DOWN' }
    if ($health.ready -eq $true) { return 'OK' }
    return 'NOTREADY'
}

function Test-DshHealth {
    # 只看服務是否活著。
    return (Get-DshState) -ne 'DOWN'
}

function Start-AutoStartAndWait {
    $lineScript = Join-Path $root 'Line.ps1'
    Remove-Item -LiteralPath $autoStartStepPath -Force -ErrorAction SilentlyContinue
    if ($lineScript -match '\s') { $lineScript = '"' + $lineScript + '"' }
    $process = Start-Process -FilePath 'powershell.exe' -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $lineScript, '-Action', 'AutoStart'
    ) -WindowStyle Hidden -RedirectStandardOutput $lineOutLog -RedirectStandardError $lineErrLog -PassThru
    $hardStop = (Get-Date).AddSeconds($autoStartMaxSeconds)
    $deadline = (Get-Date).AddSeconds($autoStartTimeoutSeconds)
    $seen = ''
    while (-not $process.HasExited -and (Get-Date) -lt $deadline -and (Get-Date) -lt $hardStop) {
        Start-Sleep -Seconds 2
        $step = try { [IO.File]::ReadAllText($autoStartStepPath) } catch { $seen }
        if ($step -ne $seen) { $seen = $step; $deadline = (Get-Date).AddSeconds($autoStartTimeoutSeconds) }
    }
    if ($process.HasExited) { return 'done' }
    # A hung AutoStart keeps the startup mutex, so every later run would return at once.
    # Stop only that powershell PID: the bridge and DSH it started run as their own
    # processes and must keep running.
    try { Stop-Process -Id $process.Id -Force -ErrorAction Stop }
    catch { Write-Warning ('AutoStart timeout: could not stop PID ' + $process.Id + ': ' + $_.Exception.Message) }
    return 'timeout'
}

function Invoke-WatchdogLogRotation([string]$Path) {
    # PowerShell 5.1 對同一路徑使用 Get-Content -Tail 500 | Set-Content 管線時，
    # Get-Content 尚未釋放檔案就讓 Set-Content 開同一路徑，會拋 IOException（檔案鎖），
    # 結果 log 永遠不輪替。改成兩步：先用變數讀完最後 500 行，再寫回；
    # 整段包 try/catch，失敗稍候重試一次，仍失敗才寫明確警告。
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        try {
            $tail = @(Get-Content -LiteralPath $Path -Tail 500)
            Set-Content -LiteralPath $Path -Value $tail -Encoding UTF8
            return $true
        }
        catch {
            if ($attempt -lt 2) { Start-Sleep -Milliseconds 300 }
            else { Write-Warning ('watchdog log rotation failed after one retry: ' + $_.Exception.Message) }
        }
    }
    return $false
}

# xl-host：聊天的收發站（Discord、App、聊天頁）。runtime\xl-host\enabled.flag 存在才管它；
# 沒有旗標時這段什麼都不做、log 那行也和以前一模一樣。只起不停：xl-host 已在跑或埠被佔就不動。
# 起之前先跑 `xl_host.py --brain dsh --check`：大腦 profile main 的 native store 缺 dsh-windows-mcp 時
# 代碼 3，記 xlhost=native-missing 不起，
# 修法寫在 runtime\xl-host\xl-host.log（從桌面版 DSH 複製；或手動跑一次 --copy-native-from-desktop）。
$xlHostDir = Join-Path $root 'runtime\xl-host'
$xlHostFlag = Join-Path $xlHostDir 'enabled.flag'
$xlHostLog = Join-Path $xlHostDir 'xl-host.log'
$xlHostCheckLog = Join-Path $xlHostDir 'xl-host-check.log'
$xlHostPort = 15950
$xlHostPython = Join-Path $runtime '.venv\Scripts\pythonw.exe'
$xlHostScript = Join-Path $root 'stack\bridge\xl_host.py'
$xlHostExitNativeMissing = 3
$xlHostLockName = "Local\BuddyXlHost-$folderTag"

function Get-XlHostArguments {
    return @('-I', '-X', 'utf8', ('"' + $xlHostScript + '"'), '--db', ('"' + (Join-Path $runtime 'line.sqlite3') + '"'),
        '--owners-from-db', '--brain', 'dsh', '--port', $xlHostPort, '--log', ('"' + $xlHostLog + '"'))
}

function Get-XlHostProcess {
    try {
        return @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction Stop |
            Where-Object { "$($_.CommandLine)".Replace('/', '\') -match ('(?<!\w)' + [regex]::Escape($xlHostScript) + '(?=["\s]|$)') -and  # 只認這個資料夾自己的那支
                $_.CommandLine -match 'xl_host\.py' -and $_.CommandLine -notmatch '--check' -and
                $_.CommandLine -match ('--port"?\s+"?{0}(?!\d)' -f $xlHostPort) })  # 測試也會跑 xl_host.py，埠對才是正式那支
    }
    catch { return @() }
}

function Test-XlHostPort {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $connect = $client.BeginConnect('127.0.0.1', $xlHostPort, $null, $null)
        return [bool]($connect.AsyncWaitHandle.WaitOne(1000) -and $client.Connected)
    }
    catch { return $false }
    finally { $client.Close() }
}

function Get-XlHostState {
    # off：沒有旗標（不管）；OK：程序在、埠有開；STARTING：程序在、埠還沒開；MISSING：該起沒起；PORT-BUSY：埠被別的程式佔。
    if (-not (Test-Path -LiteralPath $xlHostFlag)) { return 'off' }
    $running = @(Get-XlHostProcess).Count -gt 0
    $port = Test-XlHostPort
    if ($running -and $port) { return 'OK' }
    if ($running) { return 'STARTING' }
    if ($port) { return 'PORT-BUSY' }
    return 'MISSING'
}

# 啟動前的檢查平常 5 秒內做完；電腦滿載時 30 秒不夠，少了它服務就起不來。
# 排程工作 10 分鐘會被系統結束（autostart 最多用掉 420 秒），所以從腳本開始算 540 秒內要做完；時間不夠就縮回原本的 30 秒。
$hostCheckWaitMs = 90000
$scriptClock = [Diagnostics.Stopwatch]::StartNew()
function Get-HostCheckWait {
    $left = 540000 - $scriptClock.ElapsedMilliseconds
    return [int][Math]::Max(30000, [Math]::Min($hostCheckWaitMs, $left))
}

function Start-XlHostIfEnabled {
    # 看門狗和 Line.ps1 同時叫也只開一個：拿到鎖才看、才開。等不到就是另一邊正在開。
    $lock = [Threading.Mutex]::new($false, $xlHostLockName)
    $mine = $false
    try {
        try { $mine = $lock.WaitOne((Get-HostCheckWait)) } catch [Threading.AbandonedMutexException] { $mine = $true }
        if (-not $mine) { return 'STARTING' }
        $state = Get-XlHostState
        if ($state -ne 'MISSING') { return $state }
        if (-not (Test-Path -LiteralPath $xlHostPython)) { return 'no-python' }
        $check = Start-Process -FilePath $xlHostPython -ArgumentList @('-I', '-X', 'utf8', ('"' + $xlHostScript + '"'),
            '--brain', 'dsh', '--check') -WindowStyle Hidden -RedirectStandardOutput $xlHostCheckLog -PassThru
        $null = $check.Handle  # PowerShell 5.1：先拿 Handle，結束後 ExitCode 才讀得到
        if (-not $check.WaitForExit((Get-HostCheckWait))) {
            Stop-Process -Id $check.Id -Force -ErrorAction SilentlyContinue
            return 'check-timeout'
        }
        if ($check.ExitCode -eq $xlHostExitNativeMissing) { return 'native-missing' }
        if ($check.ExitCode -ne 0) { return ('check-failed(' + $check.ExitCode + ')') }
        Start-Process -FilePath $xlHostPython -ArgumentList (Get-XlHostArguments) -WindowStyle Hidden | Out-Null
        return 'started'
    }
    finally { if ($mine) { $lock.ReleaseMutex() }; $lock.Dispose() }
}

function Stop-XlHost {
    # Line.ps1 的 Stop、Reload 用。先等正在開的那一下做完，才不會停完又冒出一個。
    $lock = [Threading.Mutex]::new($false, $xlHostLockName)
    $mine = $false
    try {
        try { $mine = $lock.WaitOne((Get-HostCheckWait)) } catch [Threading.AbandonedMutexException] { $mine = $true }
        foreach ($proc in @(Get-XlHostProcess)) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue }
        for ($i = 0; $i -lt 20; $i++) {
            if (-not @(Get-XlHostProcess).Count) { return 'stopped' }
            Start-Sleep -Milliseconds 500
        }
        return 'still-running'
    }
    finally { if ($mine) { $lock.ReleaseMutex() }; $lock.Dispose() }
}

# stuck=true（正在想的那一輪超過 xl_host.STUCK_AFTER 秒）連 $xlHostStuckStrikes 輪才停那個程序，
# 同一輪後面的 Start-*IfEnabled 照舊先 --check 再起；24 小時最多停 $xlHostStuckMax 次，超過只記 stuck-capped 不再停。
# /health 有 alert（例如 finish_error）只記進 log，不停。狀態檔放 xl-host 的資料夾。
# /health 要帶 xl-host 的 token（xl_host._allowed 連 /health 也驗）。查法和 token 位置在
# stack\bridge\xl_host_health.ps1；token 不印、不寫 log。查不到時回的字串分清楚：
# no-health（服務沒開）、unauthorized（401）、no-token（token 檔不在）、timeout、http-<代碼>……，不再一律記 no-health。
# 連得上卻完全不回（例如兩把鎖互等）也算卡住。電腦滿載時 5 秒可能不夠，
# 所以逾時先用 $xlHostHungWaitSec 秒再問一次，還是不回才算一次；連兩輪才停，上限和 stuck 共用。
$xlHostStuckStrikes = 2
$xlHostStuckMax = 3
$xlHostHungWaitSec = 20
$xlHostHealthHelper = Join-Path $root 'stack\bridge\xl_host_health.ps1'
$xlHostTokenPath = $null
if (Test-Path -LiteralPath $xlHostHealthHelper) {
    . $xlHostHealthHelper
    $xlHostTokenPath = Get-XlHostTokenPath $root
}

function Read-XlHostRepair([string]$Path) {
    $state = @{ strikes = 0; stops = @() }
    try {
        if (Test-Path -LiteralPath $Path) {
            $saved = [IO.File]::ReadAllText($Path) | ConvertFrom-Json
            $state.strikes = [int]$saved.strikes
            $state.stops = @($saved.stops | Where-Object { $_ })
        }
    }
    catch { }
    return $state
}

function Save-XlHostRepair([string]$Path, $State) {
    try { [IO.File]::WriteAllText($Path, (ConvertTo-Json -InputObject $State -Compress)) } catch { }
}

function Invoke-XlHostStuckCheck([int]$Port, [string]$StatePath, [scriptblock]$GetProcess, [string]$TokenPath) {
    if (-not (Get-Command Get-XlHostHealth -ErrorAction SilentlyContinue)) { return 'no-helper' }
    $probe = Get-XlHostHealth $Port $TokenPath 5
    if ($probe.status -eq 'timeout') { $probe = Get-XlHostHealth $Port $TokenPath $xlHostHungWaitSec }
    $hung = $probe.status -eq 'timeout'
    if (-not $hung -and $probe.status -ne 'ok') { return [string]$probe.status }  # 沒授權／沒開都不算卡住、不停
    $health = $probe.health
    $state = Read-XlHostRepair $StatePath
    $now = Get-Date
    $state.stops = @($state.stops | Where-Object { ($now - [datetime]::Parse($_)).TotalHours -lt 24 })
    $alert = @($health.alert | Where-Object { $_ -and $_ -ne 'stuck' })
    $note = if ($hung) { '(timeout)' } elseif ($alert.Count) { '(alert:' + ($alert -join ',') + ')' } else { '' }
    if (-not $hung -and -not $health.stuck) {
        if ($state.strikes) { $state.strikes = 0; Save-XlHostRepair $StatePath $state }
        return ('ok' + $note)
    }
    $state.strikes = [int]$state.strikes + 1
    if ($state.strikes -lt $xlHostStuckStrikes) { Save-XlHostRepair $StatePath $state; return ('stuck' + $note) }
    if ($state.stops.Count -ge $xlHostStuckMax) { Save-XlHostRepair $StatePath $state; return ('stuck-capped' + $note) }
    foreach ($proc in @(& $GetProcess)) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue }
    $state.strikes = 0
    $state.stops = @($state.stops) + @($now.ToString('o'))
    Save-XlHostRepair $StatePath $state
    return ('stuck-stopped' + $note)
}

# Line.ps1 只要 xl-host 這一件事：做完就結束，不看別的、不寫 log。
if ($XlHost) {
    if ($XlHost -eq 'Start') { return Start-XlHostIfEnabled }
    if ($XlHost -eq 'Stop') { return Stop-XlHost }
    return Get-XlHostState
}

# 排程工作預設優先順序 7＝BelowNormal，往下開的 Line.ps1、DSH、xl-host 都會繼承，電腦滿載時被一般程式擠掉。
# 這裡改回 Normal（和手動啟動一樣）；bridge 自己再高一級，見 stack\bridge\proc_priority.py。
if (-not $DryRun) { try { (Get-Process -Id $PID).PriorityClass = 'Normal' } catch { } }

# 工作排程器除了 CPU，還把記憶體優先降到 2、磁碟優先降到 1（一般程式是 5 和 2），往下開的全部繼承；
# PriorityClass 不管這兩個。後果：電腦一忙，她的記憶體先被收走、資料庫排最後讀，主程式一次卡 4～30 秒、Discord 斷線。
function Set-NormalResourcePriority {
    if (-not ('XlPrio' -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class XlPrio {
    [DllImport("ntdll.dll")] static extern int NtSetInformationProcess(IntPtr h, int c, ref int v, int n);
    [DllImport("ntdll.dll")] static extern int NtQueryInformationProcess(IntPtr h, int c, out int v, int n, IntPtr r);
    static IntPtr Me { get { return new IntPtr(-1); } }
    public static bool Set(int io, int page) {
        return NtSetInformationProcess(Me, 33, ref io, 4) == 0 & NtSetInformationProcess(Me, 39, ref page, 4) == 0;
    }
    public static string Get() {
        int io, page; NtQueryInformationProcess(Me, 33, out io, 4, IntPtr.Zero);
        NtQueryInformationProcess(Me, 39, out page, 4, IntPtr.Zero); return io + "," + page;
    }
}
'@
    }
    [XlPrio]::Set(2, 5) | Out-Null
}
if (-not $DryRun) { try { Set-NormalResourcePriority } catch { } }

$bridgeOk = Test-BridgeHealth
$dshOk = Test-DshHealth

if ($DryRun) {
    $bridgeState = if ($bridgeOk) { 'OK' } else { 'DOWN' }
    $dshState = Get-DshState
    Write-Output ('[DRY-RUN] {0} bridge={1} dsh={2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $bridgeState, $dshState)
    if ($null -ne $script:bridgeRunning) { Write-Output ('[DRY-RUN] running={0}s（她正在回話；bridge 不正常時 Line.ps1 會等她回完再重啟）' -f $script:bridgeRunning) }
    Write-Output ('[DRY-RUN] 檢查端點：bridge={0} dsh={1}' -f $bridgeHealthUrl, $dshHealthUrl)
    if (-not $bridgeOk -or -not $dshOk) {
        $lineScript = Join-Path $root 'Line.ps1'
        Write-Output ('[DRY-RUN] 計畫：執行 powershell.exe -NoProfile -ExecutionPolicy Bypass -File ' + $lineScript + ' -Action AutoStart')
    }
    if ($bridgeOk -and $dshOk) {
        Write-Output '[DRY-RUN] 計畫：none（bridge／DSH 健康；不啟動任何程序、不呼叫其他腳本）'
    }
    $xlHostState = Get-XlHostState
    Write-Output ('[DRY-RUN] xlhost={0}（旗標 {1}；埠 127.0.0.1:{2}）' -f $xlHostState, $xlHostFlag, $xlHostPort)
    if ($xlHostState -eq 'MISSING') {
        Write-Output ('[DRY-RUN] 計畫：先跑 ' + $xlHostPython + ' -I -X utf8 "' + $xlHostScript + '" --brain dsh --check（代碼 3＝native store 缺 dsh-windows-mcp，記 xlhost=native-missing 不起）')
        Write-Output ('[DRY-RUN] 計畫：再以 hidden 方式執行 ' + $xlHostPython + ' ' + ((Get-XlHostArguments) -join ' '))
    }
    Write-Output ('[DRY-RUN] log={0}（-DryRun 不寫入；實際模式每次寫一行）' -f $logPath)
    exit 0
}

if (-not (Test-Path -LiteralPath $runtime)) { New-Item -ItemType Directory -Force -Path $runtime | Out-Null }

# 同一時間只跑一輪：排程透過 wscript 啟動，IgnoreNew 管不到真正的 PowerShell，靠具名 Mutex 防重疊。
$runLock = [Threading.Mutex]::new($false, "Local\BuddyWatchdog-$folderTag")
$haveLock = $false
try { $haveLock = $runLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $haveLock = $true }
if (-not $haveLock) {
    try { Add-Content -LiteralPath $logPath -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' action=skipped(previous-run-active)') -Encoding UTF8 } catch {}
    $runLock.Dispose()
    exit 0
}

$action = 'none'
$xlHostResult = $null
$xlHostStuck = $null
try {
    $bridgeOk = Test-BridgeHealth
    $dshOk = Test-DshHealth
    if (-not $bridgeOk -or -not $dshOk) {
        $autoResult = Start-AutoStartAndWait
        $action = 'autostart(service)'
        if ($autoResult -eq 'timeout') { $action = $action + '-timeout' }
    }
    # 在跑的 xl-host 先讀 /health；卡住連兩輪就停掉，下面照舊 --check 再起（24 小時最多 3 次）。
    if ((Get-XlHostState) -eq 'OK') {
        $xlHostStuck = Invoke-XlHostStuckCheck $xlHostPort (Join-Path $xlHostDir 'xl-host-repair.json') { Get-XlHostProcess } $xlHostTokenPath
        if ($xlHostStuck -like 'stuck-stopped*') {
            if ($action -eq 'none') { $action = 'xlhost-stuck-stop' } else { $action = $action + '+xlhost-stuck-stop' }
        }
    }
    # 有旗標才管 xl-host（bridge 掛了也照樣起；bridge 起來後 xl_channel 自己會接上）。
    $xlHostResult = Start-XlHostIfEnabled
    if ($xlHostResult -eq 'started') {
        if ($action -eq 'none') { $action = 'xlhost-start' } else { $action = $action + '+xlhost-start' }
    }
}
catch {
    if ($action -eq 'none') { $action = 'error' } else { $action = $action + '+error' }
    Write-Warning ('watchdog action failed: ' + $_.Exception.Message)
}

$bridgeOk = Test-BridgeHealth
$dshOk = Test-DshHealth

$bridgeState = if ($bridgeOk) { 'OK' } else { 'DOWN' }
$dshState = Get-DshState
$line = '{0} bridge={1} dsh={2} action={3}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $bridgeState, $dshState, $action
# 她正在回話時多記一欄（沒在回話時這行和以前一模一樣）。
if ($null -ne $script:bridgeRunning) { $line = $line + (' running={0}s' -f $script:bridgeRunning) }
# 手機 App 開著才多記一欄。
if ($script:bridgeApp) { $line = $line + (' app={0}' -f $script:bridgeApp) }
# 開了 xl-host 旗標才多記一欄（native-missing／check-failed 這類起不來的原因優先）。
if (Test-Path -LiteralPath $xlHostFlag) {
    $xlHostShown = if ($xlHostResult -and $xlHostResult -notin @('OK', 'started', 'STARTING', 'MISSING')) { $xlHostResult } else { Get-XlHostState }
    $line = $line + (' xlhost={0}' -f $xlHostShown)
    # 有查 /health 就記一欄
    if ($xlHostStuck) { $line = $line + (' xlhost-health={0}' -f $xlHostStuck) }
}

try {
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
    if ((Get-Item -LiteralPath $logPath).Length -gt 200KB) {
        Invoke-WatchdogLogRotation -Path $logPath | Out-Null
    }
}
catch {
    Write-Warning ('watchdog log write failed: ' + $_.Exception.Message)
}
Write-Output $line
$runLock.ReleaseMutex()
$runLock.Dispose()
exit 0
