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

echo [ets2BetterNavVoice] 正在启动安装/更新脚本 (使用 %PS_BIN%)...
"%PS_BIN%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup.ps1"
set "EXIT_CODE=%errorlevel%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [错误] 安装或更新过程中发生异常，退出码: %EXIT_CODE%
    echo 请查看上方红色错误信息后按任意键关闭窗口。
    pause
    exit /b %EXIT_CODE%
)

echo [完成] 环境配置与更新已全部完成！现在可以双击 start.bat 启动导航。
pause
exit /b 0
