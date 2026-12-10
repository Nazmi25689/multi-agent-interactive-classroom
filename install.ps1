# 一键安装脚本（Windows / PowerShell）
# 用法：右键“使用 PowerShell 运行”，或在当前目录执行：
#   powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$py = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $py) { $py = (Get-Command python3 -ErrorAction SilentlyContinue) }
if (-not $py) {
    Write-Host "[错误] 找不到 python，请先安装 Python 3.10 或更高版本。" -ForegroundColor Red
    exit 1
}

$ver = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
$major, $minor = $ver.Split(".")
if ([int]$major -lt 3 -or ([int]$major -eq 3 -and [int]$minor -lt 10)) {
    Write-Host "[错误] 需要 Python 3.10+，当前是 $ver。" -ForegroundColor Red
    exit 1
}

Write-Host "==> 使用 Python $ver"
if (-not (Test-Path ".venv")) {
    Write-Host "==> 创建虚拟环境 .venv"
    & python -m venv .venv
}

Write-Host "==> 安装依赖"
$pip = Join-Path $PSScriptRoot ".venv\Scripts\pip.exe"
& $pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "==> 直连 PyPI 失败，改用清华镜像源重试"
    & $pip install -q -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
}

if (-not (Test-Path ".env")) {
    Write-Host "==> 生成 .env（请填入你自己的模型地址与 Key）"
    Copy-Item ".env.example" ".env"
}

Write-Host "==> 预热中文分词词典（只需一次）"
& (Join-Path $PSScriptRoot ".venv\Scripts\python.exe") -c "import jieba; list(jieba.cut('预热词典'))"

Write-Host ""
Write-Host "安装完成。下一步：" -ForegroundColor Green
Write-Host "  1. 编辑 .env，填入 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL"
Write-Host "  2. 运行 powershell -ExecutionPolicy Bypass -File run.ps1"
Write-Host "  3. 浏览器打开 http://localhost:8000/"
Write-Host ""
Write-Host "注意：.env 里不要提交到任何仓库（已加入 .gitignore）。"
