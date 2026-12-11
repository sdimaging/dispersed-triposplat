@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -Preview %*
set "TOOLKIT_EXIT=%ERRORLEVEL%"
if not "%DISPERSED_TOOLKIT_NO_PAUSE%"=="1" pause
exit /b %TOOLKIT_EXIT%
