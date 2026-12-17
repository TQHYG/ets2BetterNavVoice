#Requires -Version 5.1
$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[错误] 未找到虚拟环境 .venv，请先双击运行 setup_update.bat 完成初始化配置！" -ForegroundColor Red
    exit 1
}

Push-Location $ProjectRoot
try {
    & $VenvPython -m voice_app.launcher
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
