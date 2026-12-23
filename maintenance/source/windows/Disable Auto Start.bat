@echo off
setlocal
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0auto_start.ps1" -Action disable
set "COLLECTOR_EXIT=%ERRORLEVEL%"
echo.
if not "%COLLECTOR_NO_PAUSE%"=="1" (
  echo 按任意鍵繼續…
  pause >nul
)
exit /b %COLLECTOR_EXIT%
