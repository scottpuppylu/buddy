@echo off
rem Double-click: turn your partner on and open the chat page. The window stays open only when something went wrong.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Line.ps1" -Action Start || pause
