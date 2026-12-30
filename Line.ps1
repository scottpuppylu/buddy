param(
    # Which actions exist is checked right before the switch: stack\setup\first_start.ps1 adds some.
    [Parameter(Position = 0)]
    [string]$Action = 'Status',
    # VoiceKeys only: ask for one provider's key.
    [ValidateSet('', 'FishAudio')]
    [string]$Only = '',
    # Setup page and chat page: print the address instead of opening the browser (stack\setup\first_start.ps1).
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$runtime = Join-Path $PSScriptRoot 'runtime\phone'
$settings = Join-Path $runtime 'line.clixml'
$python = Join-Path $runtime '.venv\Scripts\python.exe'
$bridge = Join-Path $PSScriptRoot 'stack\bridge'
$port = 18791
$address = "http://127.0.0.1:$port"
$dshRoot = Join-Path $PSScriptRoot 'runtime\dsh-line'
$dshPython = Join-Path $dshRoot '.venv\Scripts\python.exe'
$dshService = Join-Path $PSScriptRoot 'stack\bridge\dsh_service.py'
$dshPort = 18792
$dshAddress = "http://127.0.0.1:$dshPort"

$moreActions = @{}   # -Action name -> script block, filled by stack\setup\first_start.ps1

# Two copies can run on one PC: a process belongs to this one only when its command line has this folder's full path,
# and the locks carry the folder too.
$folderTag = -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($PSScriptRoot.TrimEnd('\').ToLowerInvariant()))[0..7] | ForEach-Object { $_.ToString('x2') })
$watchdog = Join-Path $PSScriptRoot 'LineWatchdog.ps1'  # the one place that knows how to start and stop xl-host

function Test-OwnPath($CommandLine, [string]$Path) {
    "$CommandLine".Replace('/', '\') -match ('(?<!\w)' + [regex]::Escape($Path) + '(?=[\\"\s]|$)')
}

$setupCommand = 'powershell -ExecutionPolicy Bypass -File .\setup.ps1'

function Get-InstallProblem([string]$Name, [string]$Exe) {
    # 空字串＝可以用。沒有環境，或 setup.ps1 裝到一半（它會留 setup-unfinished.txt）。
    $folder = Split-Path -Parent (Split-Path -Parent $Exe)
    if (-not (Test-Path -LiteralPath $Exe)) { return "找不到$Name（$folder）。" }
    if (Test-Path -LiteralPath (Join-Path $folder 'setup-unfinished.txt')) { return "$($Name)上次沒有裝完（$folder）。" }
    ''
}

function Assert-Environment([string]$Name, [string]$Exe) {
    $problem = Get-InstallProblem $Name $Exe
    if ($problem) { throw "$problem 怎麼辦：在專案資料夾打開 PowerShell，跑 $setupCommand" }
}

function Get-Config {
    if (Test-Path -LiteralPath $settings) { Import-Clixml -LiteralPath $settings }
}

function Plain($Value) {
    if ($Value) { [Net.NetworkCredential]::new('', $Value).Password }
}

function Clean-Key($Value) {
    # Pasted keys often carry spaces, line breaks or quotes (phone keyboards, remote paste). Strip them
    # before checking; keys never contain whitespace or quotes. Returns a SecureString.
    $plain = (Plain $Value) -replace '[\s"''`]', ''
    if (-not $plain) { return $Value }
    ConvertTo-SecureString $plain -AsPlainText -Force
}

function Describe-Key($Value, $Kind) {
    # Shape only: length and the public prefix family. Never prints the key itself.
    $plain = Plain $Value
    $len = $plain.Length
    $shape = switch -Regex ($plain) {
        '^sk-ant-api\d\d-' { 'Anthropic API key (sk-ant-api..)'; break }
        '^sk-ant-admin'    { 'Anthropic ADMIN key - cannot call models, make a normal API key'; break }
        '^sk-ant-oat'      { 'Claude subscription login token - not an API key'; break }
        '^sk-ant-'         { 'Anthropic key of an unknown type'; break }
        '^sk-'             { 'key starting with sk-'; break }
        default            { 'does not start with sk- (maybe not a key, or the start was cut off)' }
    }
    $expect = switch ($Kind) {
        'anthropic' { 'about 108 characters, starts with sk-ant-api03-'; break }
        default     { 'about 35 characters, starts with sk-' }
    }
    "What was received: $len characters, $shape. Expected: $expect."
}

function Api-Reason($ErrorRecord) {
    # Both APIs answer 401 with a short JSON message that never echoes the key.
    $raw = "$($ErrorRecord.ErrorDetails.Message)"
    try { $msg = ($raw | ConvertFrom-Json).error.message } catch { $msg = $raw }
    $msg = "$msg" -replace '\s+', ' '
    if ($msg.Length -gt 200) { $msg = $msg.Substring(0, 200) }
    $msg
}

function Confirm-ModelKey([string]$Kind, $Value) {
    # Asks the provider something free with the key. Throws when it says no or cannot be reached.
    if ($Kind -eq 'anthropic') {
        Invoke-RestMethod 'https://api.anthropic.com/v1/models?limit=1' -TimeoutSec 20 `
            -Headers @{'x-api-key' = (Plain $value); 'anthropic-version' = '2023-06-01'} | Out-Null
    }
    else {
        Invoke-RestMethod 'https://api.deepseek.com/user/balance' -TimeoutSec 20 `
            -Headers @{Authorization = "Bearer $(Plain $value)"} | Out-Null
    }
}

function Read-Key($Name, $Previous) {
    $value = Read-Host -Prompt $Name -AsSecureString
    if ($value.Length) { return $value }
    if ($Previous) { return $Previous }
    throw "$Name is required."
}

function Invoke-WithDshKey([scriptblock]$Launch) {
    # DSH 主大腦用 Claude：Anthropic 金鑰只在啟動 DSH 的這一下放進環境，
    # dsh_service import 時就把 DSH_LINE_OB_ANTHROPIC_KEY 拿掉，只交給自己的子行程。沒有金鑰主大腦就不能用（只剩 DeepSeek 備援，要有存那把金鑰）。
    # DeepSeekKey 有存才一起傳（DSH_LINE_OB_DEEPSEEK_KEY），大腦才有 backup profile；
    # 只在主腦（Claude）呼叫失敗時用，到上限不會換過去。
    $config = Get-Config
    $key = if ($config) { Plain $config.AnthropicKey } else { $null }
    $backup = if ($config -and $config.DeepSeekKey) { Plain $config.DeepSeekKey } else { $null }
    if ($key) { $env:DSH_LINE_OB_ANTHROPIC_KEY = $key }
    if ($backup) { $env:DSH_LINE_OB_DEEPSEEK_KEY = $backup }
    try { & $Launch }
    finally {
        Remove-Item Env:DSH_LINE_OB_ANTHROPIC_KEY -ErrorAction SilentlyContinue
        Remove-Item Env:DSH_LINE_OB_DEEPSEEK_KEY -ErrorAction SilentlyContinue
        $key = $null
        $backup = $null
    }
}


function Save-Config($Config) {
    $Config | Export-Clixml -LiteralPath "$settings.new"
    Move-Item -LiteralPath "$settings.new" -Destination $settings -Force
}

function Get-Listener {
    $socket = Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if (-not $socket) { return }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($socket.OwningProcess)"
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.ParentProcessId)"
    if ($process.CommandLine -notmatch "uvicorn app:app --host 127\.0\.0\.1 --port $port\b" -or
        (-not (Test-OwnPath $process.CommandLine $runtime) -and -not (Test-OwnPath $parent.CommandLine $runtime))) {
        throw "Port $port is used by another process."
    }
    $process
}

function Stop-Bridge {
    $process = Get-Listener
    if ($process) {
        Stop-Process -Id $process.ProcessId
        Wait-Process -Id $process.ProcessId -Timeout 10 -ErrorAction SilentlyContinue
    }
}

function Get-DshService {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { Test-OwnPath $_.CommandLine $dshService }
}

# wait loops are bounded by the clock. Counting 60 tries of 0.5 s sleep + 3 s /health timeout took up to
# 210 s on a fully loaded PC, so the watchdog killed AutoStart before it reached the bridge.
$serviceWaitSeconds = 30

function Test-PortListening([int]$Number) {
    [bool](Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $Number -State Listen -ErrorAction SilentlyContinue)
}

function Test-DshService {
    try { return Invoke-RestMethod "$dshAddress/health" -TimeoutSec 3 }
    catch { return $null }
}

function Start-DshService {
    if (Test-DshService) { return }
    Assert-Environment '引擎的 Python 環境' $dshPython
    if (-not (Test-Path -LiteralPath $dshService)) { throw 'The DSH LINE service script is missing.' }
    if (Test-PortListening $dshPort) { throw "Port $dshPort is in use but /health is slow: not started a second time." }
    $env:PYTHONIOENCODING = 'utf-8'
    $outLog = Join-Path $dshRoot 'dsh-service.log'
    $errLog = Join-Path $dshRoot 'dsh-service-error.log'
    $script = if ($dshService -match '\s') { "`"$dshService`"" } else { $dshService }
    Invoke-WithDshKey {
        Start-Process -FilePath $dshPython -ArgumentList $script -WorkingDirectory (Split-Path -Parent $dshService) -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog
    }
    $until = (Get-Date).AddSeconds($serviceWaitSeconds)
    while ((Get-Date) -lt $until) {
        Start-Sleep -Milliseconds 500
        if (Test-DshService) { return }
    }
    throw "The DSH service did not start. See $outLog."
}

function Stop-DshService {
    # Only when it is this folder's: a copied folder has the same pipe token, so the shutdown call could reach the other one.
    if (Get-DshService) {
        try {
            # The DSH service requires its pipe token and a JSON body on every POST.
            $token = (Get-Content -LiteralPath (Join-Path $dshRoot 'pipe-token.txt') -Raw).Trim()
            Invoke-RestMethod "$dshAddress/shutdown" -Method Post -Headers @{ Authorization = "Bearer $token" } `
                -ContentType 'application/json' -Body '{}' -TimeoutSec 3 | Out-Null
        }
        catch { }
        finally { $token = $null }
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Milliseconds 500
            if (-not (Get-DshService)) { break }
        }
        foreach ($process in Get-DshService) { Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    Get-CimInstance Win32_Process -Filter "Name='deepseek-harness-sdk-runtime-win-x64.exe'" | Where-Object {
        (Test-OwnPath $_.CommandLine (Join-Path $PSScriptRoot 'runtime\dsh-onebrain')) -or (Test-OwnPath $_.CommandLine (Join-Path $dshRoot 'line.patch.yml'))
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

# The bridge does not need the DSH service to start (it calls it per request), so callers start the bridge first.
function Start-DshServices {
    try { Start-DshService } catch { Write-Warning "DSH service: $($_.Exception.Message)" }
}

# xl-host is the part that talks to her (Discord, the app, the chat page). It runs only with runtime\xl-host\enabled.flag.
function Start-XlHost {
    $state = & $watchdog -XlHost Start
    if ($state -notin @('off', 'OK', 'started', 'STARTING')) { Write-Warning "Chat service (xl-host): $state. See runtime\xl-host\xl-host.log." }
}

function Stop-All {
    try {
        Stop-Bridge
        # One that is still starting does not listen yet: left alone, it would take the port after this.
        Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
            (Test-OwnPath $_.CommandLine $python) -and $_.CommandLine -match "uvicorn app:app --host 127\.0\.0\.1 --port $port\b"
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    finally {
        & $watchdog -XlHost Stop | Out-Null
        Stop-DshService
    }
}

# How long Start-Bridge waits for /health.
$bridgeWaitSeconds = 60

function Start-Bridge {
    if (Get-Listener) { return }
    Assert-Environment '主程式的 Python 環境' $python
    $args = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action Run"
    $launcher = Start-Process -FilePath 'powershell.exe' -ArgumentList $args -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $runtime 'line-out.log') `
        -RedirectStandardError (Join-Path $runtime 'line-error.log')
    $until = (Get-Date).AddSeconds($bridgeWaitSeconds)
    while ((Get-Date) -lt $until) {
        Start-Sleep -Milliseconds 300
        if ($launcher.HasExited) { break }
        try {
            if ((Invoke-RestMethod "$address/health" -TimeoutSec 1).status -eq 'ok') { return }
        }
        catch { continue }
    }
    throw "The bridge did not start. See $runtime\line-error.log."
}

# a bridge whose worker loop died still holds the port, so Start-Bridge returns at once and the
# watchdog never restarts it. Restart it only when the listener is this bridge (Get-Listener checks the
# command line), its /health was not ok on $bridgeRepairStrikes AutoStart rounds in a row (the watchdog
# runs every 5 minutes, so a slow or still-starting bridge is not restarted), and the last repair was
# more than $bridgeRepairCooldownMinutes ago. The counter lives in runtime\phone\bridge-repair.json.
$bridgeRepairState = Join-Path $runtime 'bridge-repair.json'
$bridgeRepairStrikes = 2
$bridgeRepairCooldownMinutes = 30
$bridgeRepairStrikeMinutes = 16  # a bad round older than this (3 watchdog rounds) no longer counts
# a bad /health that still answers (503 "Worker stopped") says how long her oldest reply has
# been running (running_job_age_s) and how long to wait for it (restart_wait_s, the panel setting
# "dlv_restart_wait"). While a reply runs and is younger than that, do not restart: count the bad round and
# look again next round, so the restart comes right after she finishes. Past the limit, restart anyway (a
# stuck bridge must not wait forever). No answer at all: no body, so this changes nothing. The value below
# is only used when /health does not send restart_wait_s: 20 min = longest DSH task (900 s) + longest
# answer wait (240 s), rounded up.
$bridgeBusyMaxSeconds = 1200
$script:bridgeHealth = $null

function Test-BridgeOk {
    # Keeps the /health body, also the one of a 503, in $script:bridgeHealth for Get-BridgeBusy.
    $script:bridgeHealth = $null
    try {
        $script:bridgeHealth = Invoke-RestMethod "$address/health" -TimeoutSec 5
        return $script:bridgeHealth.status -eq 'ok'
    }
    catch {
        $detail = $_.ErrorDetails
        try { if ($detail -and $detail.Message) { $script:bridgeHealth = $detail.Message | ConvertFrom-Json } }
        catch { $script:bridgeHealth = $null }
        return $false
    }
}

function Get-BridgeBusy {
    # Her running reply from the last /health body: @{ Seconds; Limit }, or $null when none is running,
    # /health did not answer, or the body has no such field (an older bridge).
    $body = $script:bridgeHealth
    if ($null -eq $body -or $null -eq $body.running_job_age_s) { return $null }
    $limit = $bridgeBusyMaxSeconds
    if ($null -ne $body.restart_wait_s) { $limit = [int]$body.restart_wait_s }
    return @{ Seconds = [int]$body.running_job_age_s; Limit = $limit }
}

function Read-BridgeRepair {
    try {
        $saved = Get-Content -LiteralPath $bridgeRepairState -Raw -ErrorAction Stop | ConvertFrom-Json
        $strikes = [int]$saved.strikes
        # "In a row" means recent: AutoStart only runs when something is wrong, so nothing else clears an old bad round.
        $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [long]$saved.at
        if ($saved.at -and $age -gt $bridgeRepairStrikeMinutes * 60) { $strikes = 0 }
        return @{ Strikes = $strikes; Last = [string]$saved.last }
    }
    catch { return @{ Strikes = 0; Last = '' } }
}

function Save-BridgeRepair([int]$Strikes, [string]$Last) {
    try {
        @{ strikes = $Strikes; last = $Last; at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() } | ConvertTo-Json -Compress |
            Set-Content -LiteralPath $bridgeRepairState -Encoding UTF8 -ErrorAction Stop
    }
    catch { Write-Warning "Bridge repair state: $($_.Exception.Message)" }
}

function Repair-Bridge {
    # Returns what it did: ok, gone, busy, wait, cooldown or restarted. Throws when another program holds the port.
    $state = Read-BridgeRepair
    if (Test-BridgeOk) {
        if ($state.Strikes) { Save-BridgeRepair 0 $state.Last }
        return 'ok'
    }
    if (-not (Get-Listener)) { return 'gone' }
    $strikes = $state.Strikes + 1
    $busy = Get-BridgeBusy
    if ($busy -and $busy.Seconds -lt $busy.Limit) {
        # She is replying: this bad round counts, but the restart waits until she is done.
        Save-BridgeRepair $strikes $state.Last
        return "busy (reply running $($busy.Seconds)s, waits up to $($busy.Limit)s)"
    }
    if ($busy) { Write-Warning "Bridge reply has run $($busy.Seconds)s, past the $($busy.Limit)s wait." }
    if ($strikes -lt $bridgeRepairStrikes) {
        Save-BridgeRepair $strikes $state.Last
        return 'wait'
    }
    $last = [DateTime]::MinValue
    if ($state.Last -and [DateTime]::TryParse($state.Last, [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind, [ref]$last) -and
        ([DateTime]::UtcNow - $last.ToUniversalTime()).TotalMinutes -lt $bridgeRepairCooldownMinutes) {
        Save-BridgeRepair $strikes $state.Last
        return 'cooldown'
    }
    Save-BridgeRepair 0 ([DateTime]::UtcNow.ToString('o'))
    Write-Warning 'Bridge holds the port but /health is not ok: restarting it.'
    Stop-Bridge
    Start-Bridge
    return 'restarted'
}

function Invoke-BridgeCheck {
    if (-not (Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
        Start-Bridge
        return 'started'
    }
    # Another program on the port, or a failed restart: report it and let AutoStart go on.
    try { return Repair-Bridge }
    catch { return "not repaired ($($_.Exception.Message))" }
}

$autoStartStep = Join-Path $runtime 'autostart-step.txt'

function Set-AutoStartStep([string]$Name) {
    # The watchdog keeps waiting while this file changes. Also shows which step was slow: name, time.
    try { [IO.File]::WriteAllText($autoStartStep, "$Name $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')") } catch { }
}

function Invoke-AutoStart {
    # the bridge comes first (Discord is dead without it), the slow steps after it.
    # Every step is best effort: one failure stays visible as a warning and does not stop the next step.
    Set-AutoStartStep 'bridge'
    try {
        # Nothing listening: start it. A listener with a bad /health: see Repair-Bridge.
        $bridgeStep = Invoke-BridgeCheck
        if ($bridgeStep -notin @('ok', 'started')) { Write-Warning "Bridge check: $bridgeStep" }
    }
    catch { Write-Warning "Bridge: $($_.Exception.Message)" }
    Set-AutoStartStep 'dsh'
    try { Start-DshService } catch { Write-Warning "DSH service: $($_.Exception.Message)" }
    Set-AutoStartStep 'end'
}

# With stack\personas there: the first settings page and the chat page, with their own Start, Reload, Status...
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'stack\personas')) { . (Join-Path $PSScriptRoot 'stack\setup\first_start.ps1') }
$actions = @('Configure', 'VoiceKeys', 'DiscordKey', 'AnthropicKey', 'DeepSeekKey', 'Start', 'Run', 'Status', 'Stop', 'Reload', 'AutoStart', 'SocialLogin') + @($moreActions.Keys)
if ($Action -notin $actions) { throw "Unknown action '$Action'. Use one of: $(($actions | Select-Object -Unique) -join ', ')." }

if ($moreActions[$Action]) { & $moreActions[$Action]; return }
switch ($Action) {
    'Configure' {
        # Creates the settings file; everything already saved is kept.
        $config = Get-Config
        if (-not $config) { $config = @{} }
        Save-Config $config
        Stop-Bridge
        Start-Bridge
        Write-Host 'Settings saved, bridge running. Add keys with -Action DiscordKey, AnthropicKey and the other key actions.'
    }
    'VoiceKeys' {
        # Voice key (Fish Audio). Hidden input, checked with the provider,
        # stored DPAPI-encrypted in line.clixml. Enter keeps the saved value.
        $config = Get-Config
        if (-not $config) { throw 'Run -Action Configure first.' }
        Write-Host 'Paste each key at the matching prompt. The key is hidden. Enter keeps an existing value or skips.'
        foreach ($item in @(
                @{Field = 'FishAudioKey'; Label = 'Fish Audio API key'
                  Url = 'https://api.fish.audio/wallet/self/api-credit'; Header = 'Authorization'; Prefix = 'Bearer '})) {
            if ($Only -and $item.Field -ne "$($Only)Key") { continue }
            $value = Read-Host -Prompt $item.Label -AsSecureString
            if (-not $value.Length) {
                if ($config[$item.Field]) { Write-Host "$($item.Label): kept the saved key." }
                else { Write-Host "$($item.Label): skipped." }
                continue
            }
            try {
                Invoke-RestMethod $item.Url -Headers @{$item.Header = "$($item.Prefix)$(Plain $value)"} -TimeoutSec 20 | Out-Null
            }
            catch {
                $code = $_.Exception.Response.StatusCode.value__
                # The provider's reason (e.g. missing_permissions, detected_unusual_activity) never echoes the key.
                $reason = "$($_.ErrorDetails.Message)" -replace '\s+', ' '
                if ($reason.Length -gt 300) { $reason = $reason.Substring(0, 300) }
                Write-Warning "$($item.Label): the provider rejected the key (HTTP $code). Not saved. $reason"
                continue
            }
            $config[$item.Field] = $value
            Save-Config $config
            Write-Host "$($item.Label): checked and saved."
        }
    }
    'DiscordKey' {
        # Discord bot token. Hidden input, checked with GET /users/@me, stored DPAPI-encrypted in
        # line.clixml as DiscordToken. Enter keeps the saved value. The token is never printed.
        # The bridge reads it at its next start; Discord itself stays off until DISCORD_ENABLED is turned on.
        $config = Get-Config
        if (-not $config) { throw 'Run -Action Configure first.' }
        Write-Host 'Paste the Discord bot token. The token is hidden. Enter keeps the saved value.'
        $value = Read-Host -Prompt 'Discord bot token' -AsSecureString
        if (-not $value.Length) {
            if ($config['DiscordToken']) { Write-Host 'Discord bot token: kept the saved token.' }
            else { Write-Host 'Discord bot token: skipped.' }
            break
        }
        try {
            $me = Invoke-RestMethod 'https://discord.com/api/v10/users/@me' -TimeoutSec 20 `
                -UserAgent 'DiscordBot (https://localhost, 1.0)' -Headers @{Authorization = "Bot $(Plain $value)"}
        }
        catch {
            $code = $_.Exception.Response.StatusCode.value__
            # Discord's error body (e.g. 401: Unauthorized) never echoes the token.
            $reason = "$($_.ErrorDetails.Message)" -replace '\s+', ' '
            if ($reason.Length -gt 300) { $reason = $reason.Substring(0, 300) }
            throw "Discord rejected the bot token (HTTP $code). Not saved. $reason"
        }
        if (-not $me.bot) { throw 'This token does not belong to a bot account. Not saved.' }
        $config['DiscordToken'] = $value
        Save-Config $config
        Write-Host "Discord bot token: checked and saved for bot $($me.username)."
        Write-Host 'The bridge picks it up at its next start (the watchdog restarts it).'
    }
    'AnthropicKey' {
        # Anthropic API key for the DSH main brain. Hidden input, checked with
        # GET /v1/models, stored DPAPI-encrypted in line.clixml as AnthropicKey. Enter keeps the saved value.
        # DSH reads it at its next start; without it only the DeepSeek backup brain can answer (if its key is saved). The key is never printed.
        $config = Get-Config
        if (-not $config) { throw 'Run -Action Configure first.' }
        Write-Host 'Paste the Anthropic API key for DSH. The key is hidden. Enter keeps the saved value.'
        $value = Read-Host -Prompt 'Anthropic API key' -AsSecureString
        if ($value.Length) { $value = Clean-Key $value }
        if (-not $value.Length) {
            if ($config['AnthropicKey']) { Write-Host 'Anthropic API key: kept the saved key.' }
            else { Write-Host 'Anthropic API key: skipped.' }
            break
        }
        try {
            Confirm-ModelKey 'anthropic' $value
        }
        catch {
            $code = $_.Exception.Response.StatusCode.value__
            $reason = Api-Reason $_
            Write-Host (Describe-Key $value 'anthropic')
            throw "Anthropic rejected the key (HTTP $code). Not saved. $reason"
        }
        $config['AnthropicKey'] = $value
        Save-Config $config
        Write-Host 'Anthropic API key: checked and saved. DSH picks it up at its next start.'
    }
    'DeepSeekKey' {
        # DeepSeek API key for the new brain's backup profile. Used only when a Claude call fails
        # (billing, quota, 429, 5xx, timeout); never when the monthly cap is reached. Hidden input, checked with
        # GET /user/balance, stored DPAPI-encrypted in line.clixml as DeepSeekKey. Enter keeps the saved value.
        # DSH reads it at its next start. The key is never printed.
        $config = Get-Config
        if (-not $config) { throw 'Run -Action Configure first.' }
        Write-Host 'Paste the DeepSeek API key for the backup brain. The key is hidden. Enter keeps the saved value.'
        $value = Read-Host -Prompt 'DeepSeek API key' -AsSecureString
        if ($value.Length) { $value = Clean-Key $value }
        if (-not $value.Length) {
            if ($config['DeepSeekKey']) { Write-Host 'DeepSeek API key: kept the saved key.' }
            else { Write-Host 'DeepSeek API key: skipped.' }
            break
        }
        try {
            Confirm-ModelKey 'deepseek' $value
        }
        catch {
            $code = $_.Exception.Response.StatusCode.value__
            $reason = Api-Reason $_
            Write-Host (Describe-Key $value 'deepseek')
            throw "DeepSeek rejected the key (HTTP $code). Not saved. $reason"
        }
        $config['DeepSeekKey'] = $value
        Save-Config $config
        Write-Host 'DeepSeek API key: checked and saved. DSH picks it up at its next start.'
    }
    'Start' {
        try { Start-Bridge } finally { Start-DshServices; Start-XlHost }
        Write-Host "Bridge listening at $address."
    }
    'Run' {
        $config = Get-Config
        $env:DSH_URL = $dshAddress
        # The bridge opens and closes the phone's settings-page tunnel for this port itself (panel_tunnel.py).
        $env:PANEL_TUNNEL_PORT = "$port"
        # started by a scheduled task, everything inherits BelowNormal. See stack\bridge\proc_priority.py.
        $env:BRIDGE_PRIORITY = 'above_normal'
        # Fish Audio (voice and speech-to-text for Discord, the app and the desktop pet). Only in this process's env.
        $env:FISH_AUDIO_KEY = Plain $config.FishAudioKey
        # background/quick model calls go straight to Anthropic / DeepSeek (xl_quick.Direct).
        # Only in this process's env; xl_quick pops them from os.environ at import so child processes never inherit them.
        $env:XL_QUICK_ANTHROPIC_KEY = if ($config.AnthropicKey) { Plain $config.AnthropicKey } else { '' }
        $env:XL_QUICK_DEEPSEEK_KEY = if ($config.DeepSeekKey) { Plain $config.DeepSeekKey } else { '' }
        # The LINE messenger is not used any more: its keys stay saved but the bridge never gets them.
        $env:LINE_OWNER = ''
        # Discord bot token. Only in this process's env; unused while DISCORD_ENABLED is off.
        $env:DISCORD_TOKEN = Plain $config.DiscordToken
        $env:IG_APP_SECRET = ''
        $env:IG_TOKEN = ''
        $env:DB_PATH = Join-Path $runtime 'line.sqlite3'
        $env:PYTHONDONTWRITEBYTECODE = '1'
        Set-Location -LiteralPath $bridge
        & $python -m uvicorn app:app --host 127.0.0.1 --port $port --no-access-log --no-proxy-headers
        exit $LASTEXITCODE
    }
    'Status' {
        $config = Get-Config
        if ($config) { Write-Host 'Settings file: saved.' }
        else { Write-Host 'Settings file: missing. Run -Action Configure.' }
        $dsh = Test-DshService
        if ($dsh) { Write-Host "DSH service: ready ($($dsh.model), mode $($dsh.mode))." }
        else { Write-Host 'DSH service: down.' }
        Write-Host "Chat service (xl-host): $(& $watchdog -XlHost State)."
        Invoke-RestMethod "$address/health" -TimeoutSec 3
    }
    'Stop' { Stop-All }
    'SocialLogin' {
        # Closing the browser window ends it.
        Assert-Environment '主程式的 Python 環境' $python
        & $python -X utf8 (Join-Path $bridge 'social_feed.py') login
        exit $LASTEXITCODE
    }
    'Reload' {
        Stop-All
        try { Start-Bridge } finally { Start-DshServices; Start-XlHost }
        Write-Host 'Bridge reloaded.'
    }
    'AutoStart' {
        $config = Get-Config
        if (-not $config) { return }
        $lock = [Threading.Mutex]::new($false, "Local\BuddyLineStartup-$folderTag")
        try {
            # A previous AutoStart that was killed (watchdog timeout, logoff) leaves the mutex
            # abandoned; WaitOne then throws but this process does own it, so carry on.
            $owned = $false
            try { $owned = $lock.WaitOne(0) }
            catch [System.Threading.AbandonedMutexException] { $owned = $true }
            if (-not $owned) { return }
            try { Invoke-AutoStart }
            finally { $lock.ReleaseMutex() }
        }
        finally { $lock.Dispose() }
    }
}
