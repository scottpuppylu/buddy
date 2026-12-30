param(
    [Parameter(Mandatory)]
    [ValidateSet('EnableStartup', 'DisableStartup', 'Startup')]
    [string]$Action
)

$ErrorActionPreference = 'Stop'
# Only the login start is managed here.

switch ($Action) {
    'Startup' {
        try { & (Join-Path $PSScriptRoot 'Line.ps1') -Action AutoStart }
        catch { Write-Warning "Startup: $($_.Exception.Message)" }
    }
    'EnableStartup' {
        $folder = [Environment]::GetFolderPath('Startup')
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut((Join-Path $folder 'Buddy.lnk'))
        # wscript + Startup.vbs: no console window at all (powershell.exe -WindowStyle Hidden still flashes one)
        $link.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe'
        $link.Arguments = "`"$(Join-Path $PSScriptRoot 'Startup.vbs')`""
        $link.WorkingDirectory = $PSScriptRoot
        $link.WindowStyle = 7
        $link.Save()
    }
    'DisableStartup' {
        $linkPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Buddy.lnk'
        if (Test-Path -LiteralPath $linkPath) { Remove-Item -LiteralPath $linkPath }
    }
}
