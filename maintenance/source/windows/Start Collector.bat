@echo off
setlocal
chcp 65001 >nul
set "COLLECTOR_TOOLS_DIR=%~dp0"
set "COLLECTOR_ACTION=start"
rem The fixed start action now waits for the on-demand background task.
powershell.exe -NoLogo -NoProfile -Command "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); try { $root=$env:COLLECTOR_TOOLS_DIR; $settings=Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $root 'collector-current.json') | ConvertFrom-Json; & $settings.python_executable -X utf8 (Join-Path $root 'collector_operations.py') $env:COLLECTOR_ACTION; exit $LASTEXITCODE } catch { [Console]::Error.WriteLine('無法執行行情收集操作（代碼：'+$_.Exception.GetType().Name+'）。'); exit 1 }"
set "COLLECTOR_EXIT=%ERRORLEVEL%"
echo.
if not "%COLLECTOR_NO_PAUSE%"=="1" (
  echo 按任意鍵繼續…
  pause >nul
)
exit /b %COLLECTOR_EXIT%
