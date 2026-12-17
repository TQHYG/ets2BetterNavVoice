@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

set "PS_BIN=powershell.exe"
where pwsh.exe >nul 2>&1
if %errorlevel%==0 (
    set "PS_BIN=pwsh.exe"
)

"%PS_BIN%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1"
set "EXIT_CODE=%errorlevel%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [错误] 程序异常退出，退出码: %EXIT_CODE%
    pause
    exit /b %EXIT_CODE%
)

echo [已退出] ets2BetterNavVoice 已安全清理后台进程并退出。
pause
exit /b 0
