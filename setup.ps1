# 一支裝好的安裝程式：從剛下載的資料夾，裝到主程式開得起來。平常不用自己跑：按兩下「打開夥伴」，沒裝好就會先跑這支。
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1                     安裝；可以重跑，裝好的會跳過
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Check              只看缺什麼，不裝、不寫任何檔
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -ModelsFrom D:\下載   要下載的檔已經有了：從那個資料夾拿（一樣比對）
# 只寫這個資料夾裡的 runtime\。不要系統管理員權限，不改系統設定、不動 PATH、不裝排程，不送出你的任何資料
# （只會去 pypi.org、huggingface.co、github.com、registry.npmjs.org 抓檔案）。
# 結束碼：0＝都裝好了；1＝還缺東西，畫面上會寫缺什麼、怎麼辦。
# 套件清單 stack\setup\requirements*.txt，下載清單 stack\setup\downloads.json，都有固定版本和雜湊。
param(
    [switch]$Check,
    [string]$ModelsFrom = '',
    [switch]$FromStart   # 「打開夥伴」叫的：裝完它會接著啟動，不用再說下一步
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$runtime = Join-Path $root 'runtime'
$setup = Join-Path $root 'stack\setup'
$log = Join-Path $runtime 'setup.log'
$pipLog = Join-Path $runtime 'setup-pip.log'
$rootMax = 120            # 專案資料夾的路徑最多幾個字（Windows 一個檔的完整路徑只能到 259）
$needFreeGB = 2           # 裝好約 0.9 GB，安裝途中還要放暫存檔
$pythonUrl = 'https://www.python.org/downloads/release/python-3119/'
$vcUrl = 'https://aka.ms/vs/17/release/vc_redist.x64.exe'
$envs = @(
    @{ Name = '主程式的套件'; Folder = Join-Path $runtime 'phone\.venv'; List = Join-Path $setup 'requirements.txt'; Minutes = '1 到 3 分鐘'; Build = $true },
    @{ Name = '引擎的套件'; Folder = Join-Path $runtime 'dsh-line\.venv'; List = Join-Path $setup 'requirements-engine.txt'; Minutes = '1 到 3 分鐘'; Build = $false }
)
$folders = @('phone', 'dsh-line', 'dsh-onebrain', 'xl-host', 'discord', 'models')
$script:missing = 0
$script:did = 0
$script:skipped = 0

# ---------- 畫面和紀錄 ----------

function Write-Log([string]$Text) {
    if ($Check -or -not (Test-Path -LiteralPath $runtime)) { return }
    try { Add-Content -LiteralPath $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $Text) -Encoding UTF8 } catch { }
}
function Show([string]$Text, [string]$Color = 'Gray') { Write-Host $Text -ForegroundColor $Color; Write-Log $Text }
function Show-Step([string]$Text) { Write-Host ''; Show $Text 'Cyan' }
function Show-Good([string]$Text) { Show "  [好] $Text" 'Green' }
function Show-Missing([string]$Text) { $script:missing++; Show "  [缺] $Text" 'Yellow' }
function Stop-Setup([string]$Why, [string]$Fix) {
    # 白話原因＋怎麼辦，交給最外層印出來、用結束碼 1 結束。
    throw [InvalidOperationException]::new("SETUP|$Why|$Fix")
}

# ---------- 跑別的程式 ----------

function Invoke-Tool([string]$Exe, [string[]]$Arguments, [string]$OutFile, [switch]$Dots) {
    # 輸出寫到檔（UTF-8），回結束碼。中途被關掉就把它一起收掉。
    $quoted = $Arguments | ForEach-Object { if ($_ -match '[\s]') { '"' + $_ + '"' } else { $_ } }
    $process = Start-Process -FilePath $Exe -ArgumentList $quoted -WorkingDirectory $setup -NoNewWindow -PassThru `
        -RedirectStandardOutput $OutFile -RedirectStandardError "$OutFile.err"
    $null = $process.Handle  # PowerShell 5.1：先拿 Handle，結束後 ExitCode 才讀得到
    try {
        while (-not $process.WaitForExit(3000)) { if ($Dots) { Write-Host '.' -NoNewline } }
        $process.WaitForExit()
        if ($Dots) { Write-Host '' }
        return $process.ExitCode
    }
    finally {
        if (-not $process.HasExited) { $process.Kill() }
        # 錯誤訊息接在同一個檔後面，回報問題時只要看一個檔
        try {
            [IO.File]::AppendAllText($OutFile, [IO.File]::ReadAllText("$OutFile.err"))
            Remove-Item -LiteralPath "$OutFile.err" -Force
        }
        catch { Write-Log "合併 $OutFile.err 失敗：$($_.Exception.Message)" }
    }
}

# ---------- 這台電腦 ----------

function Find-Python {
    # 找 64 位元的 Python 3.11。回完整路徑；沒有就回 $null。只問版本，不改任何東西。
    $places = @()
    if (Get-Command py.exe -ErrorAction SilentlyContinue) { $places += , @('py.exe', '-3.11') }
    foreach ($key in 'HKCU:\Software\Python\PythonCore\3.11\InstallPath', 'HKLM:\Software\Python\PythonCore\3.11\InstallPath') {
        $item = Get-Item -LiteralPath $key -ErrorAction SilentlyContinue
        if ($item -and $item.GetValue('')) { $places += , @((Join-Path $item.GetValue('') 'python.exe')) }
    }
    foreach ($found in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) { $places += , @($found.Source) }
    # 路徑可能有中文：讓 Python 用 base64 印出來，不受視窗編碼影響
    $ask = 'import sys,base64;print(sys.version_info[0]*100+sys.version_info[1],sys.maxsize>2**32,sys.prefix==sys.base_prefix,base64.b64encode(sys.executable.encode()).decode())'
    foreach ($place in $places) {
        if ($place[0] -ne 'py.exe' -and -not (Test-Path -LiteralPath $place[0])) { continue }
        $arguments = @($place | Select-Object -Skip 1) + @('-I', '-c', $ask)
        $ErrorActionPreference = 'Continue'
        try { $answer = [string](& $place[0] @arguments 2>$null | Select-Object -Last 1) } catch { $answer = '' }
        $ErrorActionPreference = 'Stop'
        if ($answer -match '^311 True True (\S+)$') {
            return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Matches[1]))
        }
    }
    return $null
}

function Test-Computer([bool]$NeedSpace) {
    # 每一項都看完再停，一次講清楚。
    Show-Step '1/5 看這台電腦'
    $fix = @()
    if (-not [Environment]::Is64BitOperatingSystem -or ($env:PROCESSOR_ARCHITEW6432, $env:PROCESSOR_ARCHITECTURE) -notcontains 'AMD64' -or
        [Environment]::OSVersion.Version.Build -lt 17763) {
        Show-Missing '需要 64 位元的 Windows 10（1809 之後）或 Windows 11，而且是 Intel／AMD 的處理器。'
        $fix += '換一台符合的電腦；ARM 處理器的電腦現在還不能用。'
    }
    else { Show-Good 'Windows' }
    $script:python = Find-Python
    if ($script:python) { Show-Good "Python 3.11（$($script:python)）" }
    else {
        Show-Missing '沒有找到 64 位元的 Python 3.11（3.12 以後的版本不能代替）。'
        $fix += "到 $pythonUrl 下載「Windows installer (64-bit)」，裝好之後重跑一次。"
    }
    $dlls = @('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll' | Where-Object { -not (Test-Path -LiteralPath (Join-Path $env:SystemRoot "System32\$_")) })
    if ($dlls.Count) {
        Show-Missing '沒有 Microsoft Visual C++ 執行元件（找記憶用的模型要它才跑得起來）。'
        $fix += "到 $vcUrl 下載，按兩下安裝，裝好之後重跑一次。"
    }
    else { Show-Good 'Microsoft Visual C++ 執行元件' }
    if ($root.Length -gt $rootMax) {
        Show-Missing "這個資料夾的路徑太長（$($root.Length) 個字，最多 $rootMax）。"
        $fix += '把整個資料夾移到淺一點的地方，例如 D:\partner。'
    }
    if ($NeedSpace) {
        $free = 0
        try { $free = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($root)).AvailableFreeSpace / 1GB } catch { $free = -1 }
        if ($free -ge 0 -and $free -lt $needFreeGB) {
            Show-Missing ('磁碟空間不夠：剩 {0:N1} GB，要 {1} GB。' -f $free, $needFreeGB)
            $fix += '清出空間，或把整個資料夾移到別的磁碟。'
        }
        else { Show-Good $(if ($free -lt 0) { '磁碟空間（網路磁碟，看不到剩多少）' } else { '磁碟空間（剩 {0:N0} GB）' -f $free }) }
    }
    return $fix
}

# ---------- 兩個套件環境 ----------
# 環境資料夾裡放一張紀錄：setup-unfinished.txt＝正在裝或裝到一半；setup-ok.txt＝裝好了，內容是清單的雜湊。

function Get-ListHash($Item) {
    $both = foreach ($file in $Item.List, (Join-Path $setup 'requirements-build.txt')) {
        # 換行（CRLF／LF）不算改過
        (Get-Content -LiteralPath $file -Raw -Encoding UTF8) -replace "`r", ''
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(($both -join "`n"))) | ForEach-Object { $_.ToString('x2') }) }
    finally { $sha.Dispose() }
}
function Get-EnvState($Item) {
    $folder = $Item.Folder
    if (-not (Test-Path -LiteralPath $folder)) { return 'missing' }
    if (Test-Path -LiteralPath (Join-Path $folder 'setup-unfinished.txt')) { return 'unfinished' }
    $stamp = Join-Path $folder 'setup-ok.txt'
    if (-not (Test-Path -LiteralPath $stamp)) { return 'foreign' }
    if ((Get-Content -LiteralPath $stamp -Raw).Trim() -ne (Get-ListHash $Item)) { return 'old' }
    return 'ok'
}
function Get-EnvProblem($Item) {
    # 真的用那個環境匯入一次。好的回空字串。
    $python = Join-Path $Item.Folder 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) { return '少了 python.exe' }
    $ErrorActionPreference = 'Continue'
    $out = & $python -I -B -X utf8 (Join-Path $setup 'verify.py') $Item.List 2>&1
    if ($LASTEXITCODE -eq 0) { return '' }
    return ((@($out) | ForEach-Object { "$_" }) -join '；')
}
function Assert-NotRunning($Item) {
    $running = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Item.Folder + '\', [StringComparison]::OrdinalIgnoreCase) })
    if ($running.Count) {
        Stop-Setup "你的夥伴還在跑，$($Item.Name)現在不能換。" '按兩下「關掉夥伴」，等視窗關了再裝。'
    }
}
function Remove-OwnEnv([string]$Folder) {
    # 只刪這支程式自己建的環境（裡面有我們的紀錄），別人的不動。
    $ours = @('setup-unfinished.txt', 'setup-ok.txt' | Where-Object { Test-Path -LiteralPath (Join-Path $Folder $_) })
    if ($ours.Count) { Remove-Item -LiteralPath $Folder -Recurse -Force }
}
function Get-PipReason([string]$Text) {
    # pip 的英文錯誤換成一句白話；認不出來就請他看紀錄。
    if ($Text -match 'DO NOT MATCH THE HASHES|Hashes are required') {
        return @('下載到的套件和清單上的不一樣，所以沒有裝。', '重跑一次；還是一樣就先不要裝，到專案頁面回報。')
    }
    if ($Text -match 'No space left|Errno 28|WinError 112') { return @('磁碟空間不夠。', '清出空間後重跑。') }
    if ($Text -match 'getaddrinfo|Max retries|NewConnectionError|ConnectTimeout|ReadTimeout|timed out|ProxyError|ConnectionReset|Connection aborted|CERTIFICATE_VERIFY|SSLError') {
        return @('連不到下載套件的網站（pypi.org）。', '檢查網路後重跑；公司或學校的網路可能會擋，換一個網路試試。')
    }
    if ($Text -match 'WinError 5|WinError 32|Permission denied|Access is denied') {
        return @('有檔案被別的程式占住，或這個資料夾不能寫。', '先關掉你的夥伴和防毒軟體的掃描，再重跑；資料夾不要放在 Program Files 裡。')
    }
    if ($Text -match 'WinError 206|WinError 3\b') { return @('資料夾的路徑太長。', '把整個資料夾移到淺一點的地方，例如 D:\partner，再重跑。') }
    if ($Text -match 'Could not find a version|No matching distribution') {
        return @('套件網站（pypi.org）沒有給出清單要的版本，多半是網路連不到。', '檢查網路後重跑；網路是好的還是一樣，就到專案頁面回報。')
    }
    return @('套件沒有裝成功。', "重跑一次；還是一樣就把 $pipLog 的最後幾行貼到專案頁面回報。")
}
function Install-Env($Item) {
    $folder = $Item.Folder
    $old = "$folder.old"
    if ((Test-Path -LiteralPath $old) -and (Get-EnvState $Item) -in 'missing', 'unfinished') {
        # 上次換新版換到一半被關掉：先把舊的放回來
        Remove-OwnEnv $folder
        Move-Item -LiteralPath $old -Destination $folder
    }
    $state = Get-EnvState $Item
    if ($state -eq 'foreign') {
        Stop-Setup "$folder 已經有一個不是這支安裝程式建的環境，不敢動它。" '確定不要了，就把那個資料夾改名，再重跑。'
    }
    if ($state -eq 'ok') {
        $problem = Get-EnvProblem $Item
        if (-not $problem) { $script:skipped++; Show-Good "$($Item.Name)：已經裝好，跳過"; return }
        Show "  $($Item.Name)壞了，重裝（$problem）"
    }
    elseif ($state -eq 'unfinished') { Show "  $($Item.Name)上次裝到一半，重來" }
    elseif ($state -eq 'old') { Show "  $($Item.Name)有新的清單，換成新的" }
    if ($state -ne 'missing') { Assert-NotRunning $Item }
    if ($state -eq 'old') { Move-Item -LiteralPath $folder -Destination $old } else { Remove-OwnEnv $folder }

    Show "  正在裝$($Item.Name)，大約 $($Item.Minutes)，畫面會一直加點"
    $finished = $false
    try {
        New-Item -ItemType Directory -Force -Path $folder | Out-Null
        Set-Content -LiteralPath (Join-Path $folder 'setup-unfinished.txt') -Value '還沒裝完。按兩下「打開夥伴」會重來。' -Encoding UTF8
        if ((Invoke-Tool $script:python @('-I', '-X', 'utf8', '-m', 'venv', $folder) $pipLog) -ne 0) {
            Stop-Setup 'Python 建不出套件環境。' "把 Python 3.11 重新安裝一次（$pythonUrl），再重跑。"
        }
        # 暫時的環境變數：只給這裡開的 pip 用，用完還原
        $keep = @{}
        foreach ($pair in @{ PIP_USER = '0'; PIP_NO_INPUT = '1'; PIP_DISABLE_PIP_VERSION_CHECK = '1' }.GetEnumerator()) {
            $keep[$pair.Key] = [Environment]::GetEnvironmentVariable($pair.Key)
            [Environment]::SetEnvironmentVariable($pair.Key, $pair.Value)
        }
        try {
            $pip = @('-I', '-X', 'utf8', '-m', 'pip')
            $install = $pip + @('install', '--require-hashes', '--no-build-isolation', '--only-binary=:all:', '--no-binary=jieba', '--no-warn-script-location', '-r')
            $steps = @(, ($install + (Split-Path -Leaf $Item.List)))
            # 主環境：先裝包裝工具、不用 pip 的「臨時建置環境」（那個會自己去抓一份沒核對過雜湊的），裝完再拿掉（平常用不到）
            if ($Item.Build) { $steps = @(($install + 'requirements-build.txt'), $steps[0], ($pip + @('uninstall', '--yes', 'setuptools'))) }
            foreach ($step in $steps) {
                $code = Invoke-Tool (Join-Path $folder 'Scripts\python.exe') $step $pipLog -Dots
                if ($code -ne 0) { break }
            }
        }
        finally { foreach ($name in $keep.Keys) { [Environment]::SetEnvironmentVariable($name, $keep[$name]) } }
        if ($code -ne 0) { $reason = Get-PipReason ([IO.File]::ReadAllText($pipLog)); Stop-Setup $reason[0] $reason[1] }
        $problem = Get-EnvProblem $Item
        if ($problem) { Stop-Setup "$($Item.Name)裝了，但是打不開：$problem" '重跑一次；還是一樣就把上面這句貼到專案頁面回報。' }
        Set-Content -LiteralPath (Join-Path $folder 'setup-ok.txt') -Value (Get-ListHash $Item) -Encoding ASCII
        Remove-Item -LiteralPath (Join-Path $folder 'setup-unfinished.txt')
        $finished = $true
    }
    finally {
        if (-not $finished) {
            try { Remove-OwnEnv $folder } catch { Write-Log "刪不掉裝到一半的 $folder：$($_.Exception.Message)" }
            if ((Test-Path -LiteralPath $old) -and -not (Test-Path -LiteralPath $folder)) { Move-Item -LiteralPath $old -Destination $folder }
        }
    }
    if (Test-Path -LiteralPath $old) { Remove-OwnEnv $old }
    $script:did++
    Show-Good "$($Item.Name)：裝好了"
}

# ---------- 下載 ----------

function Test-File([string]$Path, $Want) {
    # 大小和雜湊都對才算。有 integrity 的（npm 套件）比 SHA-512，其他比 SHA-256。
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $Path).Length -ne $Want.size) { return $false }
    if ($Want.integrity) {
        $hex = (Get-FileHash -LiteralPath $Path -Algorithm SHA512).Hash
        $bytes = [byte[]]@(for ($i = 0; $i -lt $hex.Length; $i += 2) { [Convert]::ToByte($hex.Substring($i, 2), 16) })
        return ('sha512-' + [Convert]::ToBase64String($bytes)) -ceq $Want.integrity
    }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Want.sha256
}
function Test-Item($Item) {
    $target = Join-Path $root $Item.to
    if (-not $Item.files) { return Test-File $target $Item }
    foreach ($file in $Item.files.PSObject.Properties) {
        if (-not (Test-File (Join-Path $target $file.Name) $file.Value)) { return $false }
    }
    return $true
}
function Copy-Checked([string]$From, [string]$To, $Want) {
    # 先放成 .part、比對過才改成正式的名字：中途斷掉不會留下看起來好好的壞檔。
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $To) | Out-Null
    Copy-Item -LiteralPath $From -Destination "$To.part" -Force
    if (-not (Test-File "$To.part" $Want)) {
        Remove-Item -LiteralPath "$To.part" -Force
        Stop-Setup "$From 和清單上的不一樣（可能沒下載完，或是別的版本）。" '刪掉那個檔重新下載；不放那個檔的話，安裝程式會自己下載。'
    }
    Move-Item -LiteralPath "$To.part" -Destination $To -Force
}
function Save-Url([string]$Url, [string]$To, $Want, [string]$Name) {
    # 下載到 .part；上次剩的接著抓，斷線再接三次。比對過才改成正式的名字。
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $To) | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $part = "$To.part"
    $why = ''
    for ($try = 1; $try -le 4; $try++) {
        $have = if (Test-Path -LiteralPath $part) { (Get-Item -LiteralPath $part).Length } else { 0 }
        if ($have -gt $Want.size) { Remove-Item -LiteralPath $part -Force; $have = 0 }
        if ($have -eq $Want.size) { break }
        if ($try -gt 1) { Show "  斷線了，接著抓（$why）"; Start-Sleep -Seconds (3 * $try) }
        elseif ($have) { Show ('  上次抓到 {0:N0}%，接著抓' -f (100 * $have / $Want.size)) }
        $response = $null; $in = $null; $out = $null
        try {
            $request = [Net.HttpWebRequest]::Create($Url)
            $request.UserAgent = 'setup'
            $request.Timeout = 30000
            $request.ReadWriteTimeout = 60000
            if ($have) { $request.AddRange([long]$have) }
            $response = $request.GetResponse()
            # 對方不肯接著給（回整個檔）就從頭寫
            $resume = $have -and [int]$response.StatusCode -eq 206
            $out = [IO.FileStream]::new($part, $(if ($resume) { [IO.FileMode]::Append } else { [IO.FileMode]::Create }))
            if (-not $resume) { $have = 0 }
            $in = $response.GetResponseStream()
            $buffer = [byte[]]::new(1MB)
            $next = [Math]::Floor(10 * $have / $Want.size) * 10 + 10
            while (($count = $in.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $out.Write($buffer, 0, $count)
                $have += $count
                if (100 * $have / $Want.size -ge $next) { Write-Host "  $Name $next%"; $next += 10 }
                if ($have -gt $Want.size) { break }
            }
            if ($have -lt $Want.size) { $why = '對方提早結束' }
        }
        catch {
            $why = $_.Exception.GetBaseException().Message
            $status = 0
            $web = $_.Exception
            while ($web -and $web -isnot [Net.WebException]) { $web = $web.InnerException }
            if ($web -and $web.Response) { $status = [int]$web.Response.StatusCode }
            Write-Log "download $Url try $try failed: $status $why"
            if ($status -in 401, 403, 404, 410) { Stop-Setup "$Name 的下載頁打不開（$status）。" "用瀏覽器試試 $Url ；真的不見了就到專案頁面回報。" }
        }
        finally {
            foreach ($thing in $in, $out, $response) { if ($thing) { $thing.Dispose() } }
        }
    }
    if (-not (Test-Path -LiteralPath $part) -or (Get-Item -LiteralPath $part).Length -lt $Want.size) {
        Stop-Setup "$Name 沒有下載完（$why）。" '檢查網路後重跑，會從斷掉的地方接著抓。'
    }
    if (-not (Test-File $part $Want)) {
        Remove-Item -LiteralPath $part -Force
        Stop-Setup "$Name 下載到的檔和清單上的不一樣，已經丟掉。" '重跑一次；還是一樣就先不要裝，到專案頁面回報。'
    }
    Move-Item -LiteralPath $part -Destination $To -Force
}
function Expand-Tgz([string]$Archive, $Item) {
    # Windows 內建的不會解 .tgz：用 Python 解到旁邊，再一個一個比對、搬過去
    $names = @($Item.files.PSObject.Properties | ForEach-Object { $_.Name })
    $side = "$Archive.files"
    if ((Invoke-Tool $script:python (@('-I', '-B', '-X', 'utf8', (Join-Path $setup 'unpack.py'), $Archive, $side) + $names) $pipLog) -ne 0) {
        Stop-Setup "$($Item.name)的壓縮檔解不開。" '重跑一次；還是一樣就到專案頁面回報。'
    }
    foreach ($file in $Item.files.PSObject.Properties) {
        Copy-Checked (Join-Path $side $file.Name) (Join-Path $root "$($Item.to)/$($file.Name)") $file.Value
    }
    Remove-Item -LiteralPath $side -Recurse -Force
}
function Expand-Needed([string]$Zip, $Item) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $target = Join-Path $root $Item.to
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    $archive = [IO.Compression.ZipFile]::OpenRead($Zip)
    try {
        foreach ($file in $Item.files.PSObject.Properties) {
            $entry = @($archive.Entries | Where-Object { $_.Name -eq $file.Name })[0]
            $to = Join-Path $target $file.Name
            if (-not $entry) { Stop-Setup "$($Item.name)的壓縮檔裡少了 $($file.Name)。" '重跑一次；還是一樣就到專案頁面回報。' }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, "$to.part", $true)
            if (-not (Test-File "$to.part" $file.Value)) {
                Remove-Item -LiteralPath "$to.part" -Force
                Stop-Setup "$($Item.name)解壓縮出來的 $($file.Name) 不對。" '重跑一次；防毒軟體如果跳出警告，先看它擋了什麼。'
            }
            Move-Item -LiteralPath "$to.part" -Destination $to -Force
        }
    }
    finally { $archive.Dispose() }
}
function Get-PluginProblem {
    # 外掛的名字和版本是不是引擎要的那一個。好的回空字串。
    $ErrorActionPreference = 'Continue'
    $out = & (Join-Path $envs[0].Folder 'Scripts\python.exe') -I -B -X utf8 (Join-Path $setup 'verify.py') --plugins (Join-Path $setup 'downloads.json') 2>&1
    if ($LASTEXITCODE -eq 0) { return '' }
    return ((@($out) | ForEach-Object { "$_" }) -join '；')
}
function Install-Item($Item) {
    if (Test-Item $Item) { $script:skipped++; Show-Good "$($Item.name)：已經有了，跳過"; return }
    $target = Join-Path $root $Item.to
    $leaf = Split-Path -Leaf $Item.to
    $places = @()
    if ($ModelsFrom) { $places = @((Join-Path $ModelsFrom ($Item.to -replace '^runtime/models/', '')), (Join-Path $ModelsFrom $leaf)) }
    elseif (-not $Item.files) { $places = @(Join-Path $root $leaf) }  # 自己用瀏覽器下載、放在「打開夥伴」旁邊的
    if ($Item.files) {
        $zipName = Split-Path -Leaf ([Uri]$Item.url).AbsolutePath
        $last = @($Item.files.PSObject.Properties)[-1].Name  # 清單最後一個是主要的檔（llama-server.exe、package.json）
        $unpacked = @($places | Where-Object { Test-Path -LiteralPath (Join-Path $_ $last) })[0]
        if ($unpacked) {
            foreach ($file in $Item.files.PSObject.Properties) {
                $from = Join-Path $unpacked $file.Name
                if (-not (Test-Path -LiteralPath $from)) { Stop-Setup "$unpacked 裡少了 $($file.Name)。" '不要加 -ModelsFrom，讓安裝程式自己下載。' }
                Copy-Checked $from (Join-Path $target $file.Name) $file.Value
            }
        }
        else {
            $zip = Join-Path $runtime "setup-downloads\$zipName"
            $given = if ($ModelsFrom) { Join-Path $ModelsFrom $zipName }
            if ($given -and (Test-Path -LiteralPath $given)) { Copy-Checked $given $zip $Item }
            elseif (-not (Test-File $zip $Item)) {
                Show ("  下載$($Item.name)（{0:N1} MB）" -f ($Item.size / 1MB))
                Save-Url $Item.url $zip $Item $Item.name
            }
            if ($zipName.EndsWith('.tgz')) { Expand-Tgz $zip $Item } else { Expand-Needed $zip $Item }
            Remove-Item -LiteralPath $zip -Force
            if (-not @(Get-ChildItem -LiteralPath (Split-Path -Parent $zip) -Force).Count) { Remove-Item -LiteralPath (Split-Path -Parent $zip) }
        }
    }
    else {
        $given = @($places | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })[0]
        if ($given) { Copy-Checked $given $target $Item; Show "  用了你放的 $given，那一份可以刪掉了" }
        else {
            Show ("  下載$($Item.name)（{0:N0} MB）" -f ($Item.size / 1MB))
            Save-Url $Item.url $target $Item $Item.name
        }
    }
    $script:did++
    Show-Good "$($Item.name)：放好了"
}

# ---------- 只看 ----------

function Show-Check($Items) {
    $why = @{ missing = '還沒裝'; unfinished = '上次裝到一半'; old = '清單更新了，要換新'; foreign = '有一個不是這支程式建的環境，安裝時會停下來，不會動它' }
    Show-Step '2/5 套件'
    foreach ($item in $envs) {
        $state = Get-EnvState $item
        $problem = if ($state -eq 'ok') { Get-EnvProblem $item } else { $why[$state] }
        if ($problem) { Show-Missing "$($item.Name)：$problem" } else { Show-Good $item.Name }
    }
    Show-Step '3/5 模型、字典和外掛'
    foreach ($item in $Items) {
        if (Test-Item $item) { Show-Good $item.name } else { Show-Missing ("$($item.name)：還沒有，要下載 {0:N1} MB" -f ($item.size / 1MB)) }
    }
    Show-Step '4/5 資料夾'
    $lack = @($folders | Where-Object { -not (Test-Path -LiteralPath (Join-Path $runtime $_)) })
    if ($lack.Count) { Show-Missing "runtime 裡還沒有：$($lack -join '、')" } else { Show-Good 'runtime' }
}

function Show-Next {
    Show-Step '下一步：到這個資料夾，按兩下「打開夥伴」'
    Show '  它會問你模型金鑰，打開設定頁讓你填名字和個性，填好就打開聊天頁。會看到什麼，寫在 INSTALL.md 第 3 步。'
}

# ---------- 開始 ----------

$lock = $null
try {
    foreach ($name in 'downloads.json', 'requirements.txt', 'requirements-engine.txt', 'requirements-build.txt', 'verify.py', 'unpack.py', 'state.ps1') {
        if (-not (Test-Path -LiteralPath (Join-Path $setup $name))) {
            Stop-Setup "專案的檔案不完整，少了 stack\setup\$name。" '重新下載整個專案、完整解壓縮，在解壓縮出來的資料夾裡跑。'
        }
    }
    . (Join-Path $setup 'state.ps1')
    if ($ModelsFrom) {
        if (-not (Test-Path -LiteralPath $ModelsFrom -PathType Container)) { Stop-Setup "找不到 -ModelsFrom 的資料夾：$ModelsFrom" '檢查路徑有沒有打錯。' }
        $ModelsFrom = (Resolve-Path -LiteralPath $ModelsFrom).ProviderPath
    }
    $items = (Get-Content -LiteralPath (Join-Path $setup 'downloads.json') -Raw -Encoding UTF8 | ConvertFrom-Json).items

    # 都裝好了就不用再看磁碟空間
    $todo = @($envs | Where-Object { (Get-EnvState $_) -ne 'ok' }).Count -or @($items | Where-Object { -not (Test-Path -LiteralPath (Join-Path $root $_.to)) }).Count

    if ($Check) {
        Show '只看缺什麼，不安裝。' 'White'
        $null = Test-Computer ([bool]$todo)
        Show-Check $items
        Show-Step '5/5 結果'
        if ($script:missing) {
            Show "  還缺 $($script:missing) 項。要裝就按兩下「打開夥伴」。" 'Yellow'
            exit 1
        }
        Show '  都裝好了。' 'Green'
        Show-Next
        exit 0
    }

    try { New-Item -ItemType Directory -Force -Path $runtime | Out-Null; [IO.File]::WriteAllText((Join-Path $runtime 'setup.lock'), '') }
    catch { Stop-Setup "這個資料夾不能寫入，或另一個安裝視窗還開著：$root" '關掉另一個視窗；資料夾不要放在 Program Files 裡，移到例如 D:\partner 再跑。' }
    $lock = [IO.File]::Open((Join-Path $runtime 'setup.lock'), 'Open', 'ReadWrite', 'None')  # 兩個視窗不會同時裝
    Write-Log '---- setup.ps1 開始 ----'
    $fix = @(Test-Computer ([bool]$todo))
    if ($fix.Count) { Stop-Setup '這台電腦還缺東西，還沒開始裝。' ($fix -join "`n          ") }

    Show-Step '2/5 裝套件'
    foreach ($item in $envs) { Install-Env $item }
    Show-Step '3/5 模型、字典和外掛'
    foreach ($item in $items) { Install-Item $item }
    Show-Step '4/5 建立資料夾'
    foreach ($item in @($items | Where-Object { $_.id -eq 'windows-mcp' })) {
        $problem = Get-PluginProblem
        if ($problem) { Stop-Setup "$($item.name)不能用：$problem" '重跑一次；還是一樣就把上面這句貼到專案頁面回報。' }
    }
    foreach ($name in $folders) { New-Item -ItemType Directory -Force -Path (Join-Path $runtime $name) | Out-Null }
    Show-Good 'runtime'
    [IO.File]::WriteAllText((Get-InstallFile $root), (Get-InstallHash $root))
    Show-Step '5/5 裝好了'
    Show "  這次裝了 $($script:did) 項，跳過 $($script:skipped) 項已經有的。紀錄在 $log" 'Green'
    if (-not $FromStart) { Show-Next }
    exit 0
}
catch {
    $text = $_.Exception.Message
    Write-Host ''
    if ($text.StartsWith('SETUP|')) {
        $parts = $text.Split('|', 3)
        Show "沒有裝完：$($parts[1])" 'Red'
        Show "  怎麼辦：$($parts[2])" 'White'
    }
    else {
        Show "沒有裝完，遇到沒料到的狀況：$text" 'Red'
        Show '  怎麼辦：重跑一次；還是一樣就把上面這句貼到專案頁面回報。' 'White'
        Write-Log "$($_.InvocationInfo.PositionMessage)"
    }
    if (-not $Check) { Show '  弄好之後，再按兩下「打開夥伴」，會接著裝，裝好的部分不會重來。' 'White' }
    exit 1
}
finally { if ($lock) { $lock.Dispose() } }
