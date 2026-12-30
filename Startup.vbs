' Login shortcut target: runs "Manage.ps1 -Action Startup" with no console window at all
' (a powershell.exe shortcut still flashes one; someone may be in a game, so nothing may pop up).
' Does not wait, so login is not held up. Output goes to runtime\startup.log as before.
Dim dir
dir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ""& '" & dir & "\Manage.ps1' -Action Startup *> '" & dir & "\runtime\startup.log'""", 0, False
