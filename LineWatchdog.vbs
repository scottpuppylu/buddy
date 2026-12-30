' Starts LineWatchdog.ps1 without flashing a console window and waits for it, so the scheduled
' task's "do not start a new instance" and time limit apply to the real PowerShell run.
Dim dir
dir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
WScript.Quit CreateObject("WScript.Shell").Run("powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & dir & "\LineWatchdog.ps1""", 0, True)
