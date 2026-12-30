param(
    [ValidateSet('Start', 'Stop', 'Status')]
    [string]$Action = 'Status'
)
# 夥伴桌寵（dsh-pet v0.4.9 綠色包）啟停。只停自己記在 runtime\pet\pet.pid 的那個 dsh-pet.exe。
# 背景呼叫請用：powershell -NoProfile -WindowStyle Hidden -File Pet.ps1 -Action Start
$ErrorActionPreference = 'Stop'
$pet = Join-Path $PSScriptRoot 'runtime\pet'
$home2 = Join-Path $pet 'home'
$exe = Join-Path $pet 'dsh-pet-0.4.9\dsh-pet-0.4.9-win-x64\dsh-pet.exe'
$pidFile = Join-Path $pet 'pet.pid'
$runtimeFile = Join-Path $home2 'dsh-pet\standalone-runtime.json'

function Get-OwnPet {
    if (-not (Test-Path -LiteralPath $pidFile)) { return $null }
    $id = 0
    if (-not [int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$id)) { return $null }
    Get-Process -Id $id -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'dsh-pet' }
}

function Get-PetHealth {
    if (-not (Test-Path -LiteralPath $runtimeFile)) { return $null }
    try {
        $rt = Get-Content -LiteralPath $runtimeFile -Raw -Encoding UTF8 | ConvertFrom-Json
        Invoke-RestMethod -Uri "http://127.0.0.1:$($rt.port)/health" -TimeoutSec 3
    } catch { $null }
}

switch ($Action) {
    'Start' {
        if (Get-OwnPet) { 'pet already running'; break }
        if (-not (Test-Path -LiteralPath $exe)) { throw "dsh-pet.exe not found under runtime\pet" }
        $env:DSH_HOME = $home2
        $env:DSH_PET_FORCE_DSF = '0'  # 不設會被放到螢幕外
        $process = Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -PassThru
        Set-Content -LiteralPath $pidFile -Value $process.Id -Encoding ascii
        "pet started pid=$($process.Id)"
    }
    'Stop' {
        $own = Get-OwnPet
        if (-not $own) { 'pet not running (or not started here; use tray > quit)'; break }
        & taskkill.exe /PID $own.Id /T /F | Out-Null
        Remove-Item -LiteralPath $pidFile -ErrorAction SilentlyContinue
        "pet stopped pid=$($own.Id)"
    }
    'Status' {
        $own = Get-OwnPet
        $health = Get-PetHealth
        $ok = $health -and $health.name -eq 'dsh-pet-app' -and $health.version -eq '0.4.9'
        "own_pid=$(if ($own) { $own.Id } else { '-' }) reachable=$([bool]$ok) version=$(if ($ok) { $health.version } else { '-' })"
    }
}
