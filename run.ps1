# 启动脚本（Windows / PowerShell）。先执行 install.ps1。
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path ".env")) {
    Write-Host "[提示] 未找到 .env，先复制一份：Copy-Item .env.example .env，并填入模型 Key。" -ForegroundColor Yellow
}

$port = if ($env:PORT) { $env:PORT } else { "8000" }
$uvicorn = Join-Path $PSScriptRoot ".venv\Scripts\uvicorn.exe"
if (-not (Test-Path $uvicorn)) {
    Write-Host "[错误] 未找到 .venv，请先运行 install.ps1。" -ForegroundColor Red
    exit 1
}

Write-Host "==> 课堂启动中：http://localhost:$port/"
Write-Host "==> 健康检查：http://localhost:$port/health"
& $uvicorn app.main:app --host 0.0.0.0 --port $port
