# 裝好沒有：setup.ps1 裝完在 runtime 放一張 setup-ok.txt，內容是當時那幾份清單的雜湊；first_start.ps1（打開夥伴）看它決定要不要先裝。
# 清單換了（更新到新版）雜湊就對不上，下次打開會把有變的補好。

function Get-InstallFile([string]$Root) { Join-Path $Root 'runtime\setup-ok.txt' }

function Get-InstallHash([string]$Root) {
    $texts = foreach ($name in 'requirements.txt', 'requirements-engine.txt', 'requirements-build.txt', 'downloads.json') {
        # 換行（CRLF／LF）不算改過
        [IO.File]::ReadAllText((Join-Path $Root "stack\setup\$name")) -replace "`r", ''
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($texts -join "`n")) | ForEach-Object { $_.ToString('x2') }) }
    finally { $sha.Dispose() }
}

function Test-Installed([string]$Root) {
    $file = Get-InstallFile $Root
    (Test-Path -LiteralPath $file) -and [IO.File]::ReadAllText($file).Trim() -eq (Get-InstallHash $Root)
}
