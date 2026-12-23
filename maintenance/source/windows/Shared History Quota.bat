@echo off
setlocal
chcp 65001 >nul
echo 此舊版入口已停用。收集器管理自身歷史請求，跨應用額度由使用者管理。
echo.
if not "%COLLECTOR_NO_PAUSE%"=="1" (
  echo 按任意鍵繼續…
  pause >nul
)
