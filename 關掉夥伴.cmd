@echo off
rem Double-click: turn your partner off. The window stays open only when something went wrong.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Line.ps1" -Action Stop || pause
