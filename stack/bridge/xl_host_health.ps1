# 查 xl-host /health 要帶和 xl-host 同一把 token。
# xl_host.HostHandler._allowed 對 GET /health 也驗 Bearer token；不帶就是 401。
# 共用者：LineWatchdog.ps1（卡住偵測）。
# token 只在這支的函式裡讀進記憶體、放進 Authorization header：不印、不寫 log、不放進回傳值、不寫進例外訊息。
#
# Get-XlHostHealth 回傳 [pscustomobject]@{ status; health }，status 只會是下面幾種（呼叫端照字串分流，不吞錯）：
#   ok             200；health 是 /health 的內容
#   no-token       埠有在聽，但 token 檔不在或太短 → 沒辦法驗（不是服務沒開；埠沒在聽會回 no-health）
#   unauthorized   401：token 對不上（檔被換過，或埠上是別的程式）
#   forbidden      403：Host 標頭不被接受
#   no-health      連不上：服務沒開、埠沒在聽
#   timeout        連上了但 /health 在時限內沒回
#   http-<代碼>    其他 HTTP 錯誤
#   error-<種類>   其他例外（只記種類，不記訊息）

$script:XlHostTokenMin = 32  # 和 xl_host.load_or_create_token 一樣：短於 32 字 xl-host 會重建，所以不算有效

function Get-XlHostTokenPath([string]$Root) {
    # 和 xl_host.TOKEN_PATH同一個位置（看門狗起 xl-host 時不帶 --token-file，用的就是預設）。
    return (Join-Path $Root 'runtime\xl-host\host-token.txt')
}

function Read-XlHostToken([string]$Path) {
    # 讀不到或太短回 $null。內容不輸出到任何地方。
    try {
        if (-not $Path -or -not (Test-Path -LiteralPath $Path)) { return $null }
        $value = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8).Trim()
        if ($value.Length -lt $script:XlHostTokenMin) { return $null }
        return $value
    }
    catch { return $null }
}

function Get-XlHostHealthError($Exception) {
    # 把 Invoke-RestMethod 的例外分成固定幾種字串（PowerShell 5.1 是 WebException；7 是 HttpRequestException）。
    $code = $null
    try { if ($Exception.Response -and $Exception.Response.StatusCode) { $code = [int]$Exception.Response.StatusCode } } catch { }
    if ($null -eq $code) { try { if ($null -ne $Exception.StatusCode) { $code = [int]$Exception.StatusCode } } catch { } }
    if ($null -ne $code -and $code -gt 0) {
        if ($code -eq 401) { return 'unauthorized' }
        if ($code -eq 403) { return 'forbidden' }
        return ('http-' + $code)
    }
    if ($Exception -is [System.Net.WebException]) {
        $kind = [string]$Exception.Status
        if ($kind -eq 'Timeout') { return 'timeout' }
        if ($kind -in @('ConnectFailure', 'NameResolutionFailure')) { return 'no-health' }
        return ('error-' + $kind)
    }
    if ($Exception -is [System.TimeoutException] -or $Exception -is [System.Threading.Tasks.TaskCanceledException]) { return 'timeout' }
    $inner = $Exception.InnerException
    while ($inner) {
        if ($inner -is [System.Net.Sockets.SocketException]) { return 'no-health' }
        if ($inner -is [System.TimeoutException]) { return 'timeout' }
        $inner = $inner.InnerException
    }
    if ($Exception.Message -match 'timed out') { return 'timeout' }
    return ('error-' + $Exception.GetType().Name)
}

function Test-XlHostListening([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $connect = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        return [bool]($connect.AsyncWaitHandle.WaitOne(1000) -and $client.Connected)
    }
    catch { return $false }
    finally { $client.Close() }
}

function Get-XlHostHealth([int]$Port, [string]$TokenPath, [int]$TimeoutSec = 5) {
    $token = Read-XlHostToken $TokenPath
    if (-not $token) {
        # 沒 token 檔時先看埠：沒在聽就是服務沒開（no-health，部署照常），有在聽才是 no-token（沒辦法驗）
        $status = if (Test-XlHostListening $Port) { 'no-token' } else { 'no-health' }
        return [pscustomobject]@{ status = $status; health = $null }
    }
    try {
        $health = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $Port + '/health') -TimeoutSec $TimeoutSec `
            -Headers @{ Authorization = ('Bearer ' + $token) } -ErrorAction Stop
        return [pscustomobject]@{ status = 'ok'; health = $health }
    }
    catch { return [pscustomobject]@{ status = (Get-XlHostHealthError $_.Exception); health = $null } }
    finally { $token = $null }
}

function Get-XlHostBusy($Health) {
    # redeploy 用：/health 的 inflight（正在想）、queue（排隊）、pending／sending（待送／送出中）有一個大於 0 就算忙。
    # waking（閒時醒來正在生成，另一把鎖、不算 inflight）也算忙；舊版 xl-host 沒這欄就當 0。
    # 其他欄位（stats、errors、rotations、adapters 這些歷史或統計）一律不看，不算忙。回傳 $null＝閒置。
    $busy = $false
    foreach ($field in @('inflight', 'queue', 'pending', 'sending', 'waking')) {
        $value = 0
        try { $value = [int]$Health.$field } catch { $value = 0 }
        if ($value -gt 0) { $busy = $true }
    }
    if (-not $busy) { return $null }
    return ('inflight=' + [int]$Health.inflight + ' age=' + $Health.inflight_age_s + ' queue=' + [int]$Health.queue +
        ' pending=' + [int]$Health.pending + ' sending=' + [int]$Health.sending +
        ' waking=' + [int]$Health.waking + ' waking_age=' + $Health.waking_age_s)
}
