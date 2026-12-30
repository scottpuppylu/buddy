# 第一次啟動：問金鑰、填設定頁、開起來、打開聊天頁。由 Line.ps1 載入。
# 用的是 Line.ps1 的變數和函式（$runtime、$python、Get-Config、Start-Bridge、Stop-All、$watchdog…）。
# 登記的動作：Start、Reload、Stop、Status、AnthropicKey、DeepSeekKey 換成這裡的，多了 Chat 和 Setup。畫面都是繁體中文。
# 金鑰只在 Line.ps1 和它開的服務裡；給設定頁的只有「有哪幾家」。

$folder = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)   # 專案資料夾
$firstSetup = Join-Path $bridge 'first_setup.py'
$hostDir = Join-Path $folder 'runtime\xl-host'
$lineCommand = 'powershell -ExecutionPolicy Bypass -File .\Line.ps1 -Action'
$openAgain = '再按兩下一次資料夾裡的「打開夥伴」。'   # 平常是按兩下 打開夥伴.cmd、關掉夥伴.cmd（裡面就是這支的 Start 和 Stop）
$providers = @{
    anthropic = @{ Name = 'Anthropic'; Field = 'AnthropicKey'; Page = 'https://platform.claude.com/settings/keys' }
    deepseek  = @{ Name = 'DeepSeek'; Field = 'DeepSeekKey'; Page = 'https://platform.deepseek.com/api_keys' }
}
$env:OPENBLAS_NUM_THREADS = '1'  # 畫圖用的 numpy 預設替每個核心先占一塊記憶體（核心多的電腦會占到幾百 MB）；一條就夠
$readySeconds = 120   # 引擎和聊天服務各最多等幾秒
. (Join-Path $PSScriptRoot 'state.ps1')

function Say([string]$Text, [string]$Color = 'Gray') { Write-Host $Text -ForegroundColor $Color }
function Say-Good([string]$Text) { Write-Host '  [好] ' -ForegroundColor Green -NoNewline; Write-Host $Text }

function Stop-Here([string]$Why, [string[]]$Fix) {
    Write-Host ''
    Say $Why 'Red'
    Say "  怎麼辦：$($Fix[0])" 'White'
    foreach ($line in @($Fix | Select-Object -Skip 1)) { Say "          $line" 'White' }
    exit 1
}

function Test-Ready {
    # 兩個環境都在，而且是照現在這份清單裝完的。
    foreach ($exe in $python, $dshPython) { if (Get-InstallProblem '環境' $exe) { return $false } }
    Test-Installed $folder
}

function Assert-Installed { if (-not (Test-Ready)) { Stop-Here '還沒有裝好。' @('按兩下資料夾裡的「打開夥伴」，它會先裝好再打開。') } }

function Install-First {
    # 還沒裝、上次裝到一半、或更新後清單變了：說清楚要裝什麼，他按 Enter 才開始。失敗的原因和怎麼辦 setup.ps1 會印。
    if (Test-Ready) { return }
    if (Test-Path -LiteralPath (Join-Path $folder 'runtime\setup.log')) { Say '還沒有全部裝好：上次沒裝完，或是你更新了檔案。會接著裝，裝好的部分會跳過。' 'White' }
    else { Say '第一次打開，要先裝好才能用。' 'White' }
    Say '  要裝：程式用的 Python 套件、找記憶用的模型、中文字典、聊天引擎的外掛'
    Say '  大小：下載約 500 MB，裝好約占 0.9 GB'
    Say "  位置：$folder\runtime（只寫在這個資料夾裡，不改系統設定）"
    Say '  時間：大約 5 到 10 分鐘，看網路快慢；裝好會自己接著打開'
    Say '  另外：之後按「打開夥伴」「關掉夥伴」，Windows 不會再跳「安全性警告」（只有這兩個檔；它們是從網路下載的才會跳）'
    $null = Read-Host -Prompt '按 Enter 開始裝；不想裝就把這個視窗關掉'
    # 和他自己在警告視窗把「開啟這個檔案前一定要先詢問」的勾拿掉一樣，只動這兩個檔，上面說過
    foreach ($name in '打開夥伴.cmd', '關掉夥伴.cmd') { Unblock-File -LiteralPath (Join-Path $folder $name) -ErrorAction SilentlyContinue }
    & (Join-Path $folder 'setup.ps1') -FromStart
    if ($LASTEXITCODE -ne 0) { exit 1 }
    Write-Host ''
}

function Read-Settings {
    # 金鑰用 Windows 帳號加密：整個資料夾搬到別台電腦、換了帳號就打不開。
    try { $config = Get-Config }
    catch { Stop-Here '存金鑰的檔案打不開。換了電腦或 Windows 帳號就會這樣。' @("刪掉 $settings，再跑一次，重新貼金鑰。對話和設定不會不見。") }
    if ($config) { $config } else { @{} }
}

function Get-KeyNames {
    # 有哪幾家的金鑰，用逗號隔開。只有名字，沒有金鑰。
    $config = Read-Settings
    @('anthropic', 'deepseek' | Where-Object { $config[$providers[$_].Field] }) -join ','
}

function Set-ModelKey([string]$Kind) {
    # 問一把金鑰，跟那一家確認能用才存。存好回 $true。
    $who = $providers[$Kind]
    $config = Read-Settings
    Say "$($who.Name) 的金鑰在 $($who.Page) 申請，要先儲值才能用。"
    for ($try = 1; $try -le 3; $try++) {
        $value = Clean-Key (Read-Host -Prompt '貼上金鑰，按 Enter（貼上去的字不會顯示，或只看到星號）' -AsSecureString)
        if (-not $value.Length) {
            if ($config[$who.Field]) { Say '沒有貼新的，用原本存的那一把。'; return $true }
            Say '沒有貼金鑰。' 'Yellow'
            return $false
        }
        try { Confirm-ModelKey $Kind $value }
        catch {
            $code = try { [int]$_.Exception.Response.StatusCode } catch { 0 }
            if ($code -in 401, 403) { Say "$($who.Name) 說這把金鑰不對（收到 $($value.Length) 個字）。回到金鑰的頁面整把重新複製，再貼一次。" 'Yellow' }
            elseif ($code) { Say "$($who.Name) 現在沒辦法確認（$code）。等一下再貼一次。" 'Yellow' }
            else { Say "連不到 $($who.Name)。看網路有沒有通，再貼一次。" 'Yellow' }
            continue
        }
        $config[$who.Field] = $value
        New-Item -ItemType Directory -Force -Path $runtime | Out-Null
        Save-Config $config
        Say-Good '金鑰是對的，存好了（用你的 Windows 帳號加密，只存在這台電腦）'
        return $true
    }
    return $false
}

function Confirm-HasKey {
    if (Get-KeyNames) { return }
    Say '你的夥伴要用一把模型金鑰才能想事情、說話。用哪一家？' 'White'
    Say '  1  Anthropic（Claude）'
    Say '  2  DeepSeek'
    $kind = $null
    for ($try = 1; $try -le 3 -and -not $kind; $try++) {
        $kind = @{ '1' = 'anthropic'; '2' = 'deepseek' }["$(Read-Host -Prompt '打 1 或 2，按 Enter')".Trim()]
    }
    if (-not $kind -or -not (Set-ModelKey $kind)) {
        Stop-Here '沒有金鑰，還不能開始。' @("準備好金鑰之後，$openAgain")
    }
}

function Test-Mine {
    # 主程式是不是這個資料夾的、在不在跑。連接埠被別的程式用就停下來講。
    $where = '這台電腦上可能已經有另一份在跑，先把那一份停掉；不是的話，重開機再試。'
    try { $mine = [bool](Get-Listener) } catch { Stop-Here "連接埠 $port 被別的程式用了。" @($where) }
    if ((Test-PortListening $dshPort) -and -not (Get-DshService)) { Stop-Here "連接埠 $dshPort 被別的程式用了。" @($where) }
    if ((& $watchdog -XlHost State) -eq 'PORT-BUSY') { Stop-Here '聊天服務要用的連接埠被別的程式用了。' @($where) }
    $mine
}

function Invoke-FirstSetup([string[]]$Arguments) {
    # 畫面照印，回結束碼（見 first_setup.py 檔頭）。
    $all = @('-X', 'utf8', $firstSetup) + $Arguments + @('--db', (Join-Path $runtime 'line.sqlite3'), '--base', $address)
    if ($NoBrowser) { $all += '--no-browser' }
    $keep = [Console]::OutputEncoding
    $ErrorActionPreference = 'Continue'
    try {
        try { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) } catch { }
        & $python @all 2>(Join-Path $runtime 'first-setup-error.log') | ForEach-Object { Write-Host "  $_" }
        $LASTEXITCODE
    }
    finally { try { [Console]::OutputEncoding = $keep } catch { } }
}

function Test-Filled { (Invoke-FirstSetup @('check')) -eq 0 }

function Open-SetupPage {
    # 她沒在跑的時候：打開設定頁，等他按了儲存。
    Say '打開設定頁。在瀏覽器填名字、怎麼叫你、個性，按最下面的「儲存」，再回來看這個視窗。' 'White'
    $code = Invoke-FirstSetup @('first', '--keys', (Get-KeyNames))
    if ($code -eq 0) { return }
    if ($code -eq 3) { Stop-Here '設定頁關掉了，還沒有存。' @($openAgain, '填好之後按最下面的「儲存」。') }
    Stop-Here "設定頁沒有開起來（$code）。" @("重開機，$openAgain", "還是一樣就到專案頁面回報，附上 $(Join-Path $runtime 'first-setup-error.log') 的最後幾行。")
}

function Wait-Until([scriptblock]$Ready) {
    # 每兩秒看一次、加一個點。
    $until = (Get-Date).AddSeconds($readySeconds)
    $dots = $false
    while ($true) {
        if (& $Ready) { if ($dots) { Write-Host '' }; return $true }
        if ((Get-Date) -ge $until) { if ($dots) { Write-Host '' }; return $false }
        Write-Host '.' -NoNewline
        $dots = $true
        Start-Sleep -Seconds 2
    }
}

function Start-Everything {
    $again = @('按兩下「關掉夥伴」，再按兩下「打開夥伴」。', '還是一樣就到專案頁面回報，附上這個檔的最後幾行：')
    $flag = Join-Path $hostDir 'enabled.flag'
    if (-not (Test-Path -LiteralPath $flag)) {
        New-Item -ItemType Directory -Force -Path $hostDir | Out-Null
        [IO.File]::WriteAllText($flag, 'chat service on')
    }
    Say '正在啟動，大約一分鐘。' 'White'
    try { Start-Bridge } catch { Stop-Here '主程式沒有開起來。' ($again + (Join-Path $runtime 'line-error.log')) }
    Say-Good '主程式'
    $engineLog = Join-Path $dshRoot 'dsh-service-error.log'
    try { Start-DshService } catch { Stop-Here '引擎沒有開起來。' ($again + $engineLog) }
    if (-not (Wait-Until { (Test-DshService).ready -eq $true })) { Stop-Here '引擎開了，但是一直沒有準備好。' ($again + $engineLog) }
    Say-Good '引擎'
    $state = & $watchdog -XlHost Start
    if ($state -eq 'native-missing') {
        Remove-Item -LiteralPath (Get-InstallFile $folder) -ErrorAction SilentlyContinue  # 下次打開就會先跑安裝
        Stop-Here '聊天引擎的外掛沒有裝好，或版本不對。' @($openAgain, '它會把缺的補好再打開。')
    }
    if ($state -notin @('OK', 'started', 'STARTING') -or -not (Wait-Until { (& $watchdog -XlHost State) -eq 'OK' })) {
        Stop-Here "聊天服務沒有開起來（$state）。" ($again + (Join-Path $hostDir 'xl-host.log'))
    }
    Say-Good '聊天服務'
}

function Open-ChatPage {
    if ((Invoke-FirstSetup @('talk')) -ne 0) { Stop-Here '聊天頁沒有打開。' @("等一分鐘，$openAgain") }
    Say '聊天頁打開了。這個視窗可以關掉，它會在背景繼續跑。' 'Green'
    Say '  再打開聊天頁：按兩下「打開夥伴」'
    Say '  改名字、個性：聊天頁右上角的「名字和個性」'
    Say '  停掉：        按兩下「關掉夥伴」'
}

function Use-StartLock([scriptblock]$Do) {
    # 開兩個視窗一起按也只做一次。
    $lock = [Threading.Mutex]::new($false, "Local\BuddyLineStartup-$folderTag")
    $mine = $false
    try { $mine = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $mine = $true }
    if (-not $mine) { Stop-Here '另一個視窗正在安裝或啟動。' @('看那個視窗；設定頁還開著的話，先把它填完。') }
    try { & $Do } finally { $lock.ReleaseMutex(); $lock.Dispose() }
}

function Test-AllUp { (Test-BridgeOk) -and (Test-DshService).ready -eq $true -and (& $watchdog -XlHost State) -eq 'OK' }

function Stop-Partner {
    # 只停這個資料夾的。別的程式用了連接埠時 Stop-Bridge 會丟例外，那不是我們的，不算沒停乾淨。
    $why = ''
    try { Stop-All } catch { $why = $_.Exception.Message }
    $left = @()
    try { if (Get-Listener) { $left += '主程式' } } catch { }
    if (Get-DshService) { $left += '引擎' }
    if ((& $watchdog -XlHost State) -in @('OK', 'STARTING')) { $left += '聊天服務' }
    if ($left.Count) { Stop-Here "沒有停乾淨：$($left -join '、')還在跑。$why" @('再按兩下一次「關掉夥伴」；還是一樣就重開機。') }
}

function Start-Partner {
    Use-StartLock {
        Install-First
        $running = Test-Mine
        Confirm-HasKey
        if ($running -and (Test-Filled) -and (Test-AllUp)) { return }
        if (-not (Test-Filled)) {
            if ($running) { Stop-Partner }  # 名字和個性是啟動時讀的：先填再開
            Open-SetupPage
        }
        Start-Everything
    }
    Open-ChatPage
}

$moreActions['Start'] = { Start-Partner }
$moreActions['Chat'] = $moreActions['Start']
$moreActions['Setup'] = {
    Assert-Installed
    $running = Test-Mine
    if (-not (Test-Filled)) { Start-Partner; return }
    if (-not $running) { Use-StartLock { Open-SetupPage }; Say '存好了。開始聊天：按兩下「打開夥伴」' 'Green'; return }
    if ((Invoke-FirstSetup @('first')) -ne 0) { Stop-Here '設定頁沒有打開。' @('等一分鐘再跑一次：', "$lineCommand Setup") }
    Say '設定頁打開了。改完按最下面的「儲存」，再重開一次才會用新的：' 'White'
    Say "  $lineCommand Reload"
}
$moreActions['Reload'] = {
    Assert-Installed
    Say '正在關掉。' 'White'
    Stop-Partner
    Use-StartLock {
        $null = Test-Mine
        Confirm-HasKey
        if (-not (Test-Filled)) { Open-SetupPage }
        Start-Everything
    }
    Say '重開好了。回到瀏覽器的聊天頁，重新整理就能接著聊。' 'Green'
    Say "  聊天頁關掉了就跑：$lineCommand Chat"
}
$moreActions['Stop'] = {
    Say '正在關掉。' 'White'
    Stop-Partner
    Say '停掉了。' 'Green'
    Say '  再打開：按兩下「打開夥伴」'
}
$moreActions['Status'] = {
    Assert-Installed
    $names = Get-KeyNames
    if ($names) { Say-Good "金鑰：$(@($names -split ',' | ForEach-Object { $providers[$_].Name }) -join '、')" } else { Say '  [缺] 金鑰' 'Yellow' }
    if (Test-Filled) { Say-Good '名字和個性' } else { Say '  [缺] 名字和個性' 'Yellow' }
    $parts = @(
        @{ Name = '主程式'; Up = $(try { [bool](Get-Listener) -and (Test-BridgeOk) } catch { $false }) },
        @{ Name = '引擎'; Up = [bool](Get-DshService) -and (Test-DshService).ready -eq $true },
        @{ Name = '聊天服務'; Up = (& $watchdog -XlHost State) -eq 'OK' })
    foreach ($part in $parts) { if ($part.Up) { Say-Good "$($part.Name)在跑" } else { Say "  [停] $($part.Name)沒有在跑" 'Yellow' } }
    if (@($parts | Where-Object { -not $_.Up }).Count) { Say "  打開：$lineCommand Start" 'White' } else { Say "  聊天：$lineCommand Chat" 'White' }
}
function Set-KeyAction([string]$Kind) {
    if (-not (Set-ModelKey $Kind)) { Stop-Here '金鑰沒有存。' @('準備好之後再跑一次同一行。') }
    Say "  重開一次才會用新的金鑰：$lineCommand Reload"
}
$moreActions['AnthropicKey'] = { Set-KeyAction 'anthropic' }
$moreActions['DeepSeekKey'] = { Set-KeyAction 'deepseek' }
