<#
    一键启动课堂（演示用）
    ---------------------------------------------------------------
    双击本文件即可：自动检查环境 → 启动服务 → 打开浏览器。
    窗口不要关，关掉就等于停止服务。演示结束后按 Ctrl+C 或直接关窗口。
#>

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

function Say($msg, $color = "Gray") { Write-Host $msg -ForegroundColor $color }

Say ""
Say "  多智能体互动课堂 · 一键启动" "Cyan"
Say "  ------------------------------------" "DarkGray"

# 1) 找 Python：优先用项目里的 .venv
$py = Join-Path $here "..\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $py = "python"
    Say "  [提示] 没找到 .venv，改用系统 python（先跑过 install.ps1 更稳）" "Yellow"
}

# 2) 检查 .env 里的 Key
$envFile = Join-Path $here ".env"
if (-not (Test-Path $envFile)) {
    Say "  [错误] 缺少 .env 文件，请先按 .env.example 创建并填入 LLM_API_KEY" "Red"
    Read-Host "按回车退出"
    exit 1
}
$keyLine = Get-Content $envFile | Where-Object { $_ -match '^\s*LLM_API_KEY\s*=' } | Select-Object -First 1
if (-not $keyLine -or $keyLine -match '<|在这里|your|xxx') {
    Say "  [错误] .env 里的 LLM_API_KEY 还是占位符，请换成真实的 sk- 开头的 Key" "Red"
    Read-Host "按回车退出"
    exit 1
}

# 3) 端口占用检查
$busy = $null
try { $busy = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction Stop } catch { }
if ($busy) {
    Say "  [提示] 8000 端口已被占用，可能是上一次的服务还在跑。" "Yellow"
    Say "         如果它就是本项目的服务，直接打开 http://127.0.0.1:8000 即可。" "Yellow"
    Say "         若不是，请先关掉那个进程，或把下面命令里的 --port 改成 8001。" "Yellow"
}

# 4) 启动服务
Say "  正在启动服务 ..." "Gray"
$proc = Start-Process -FilePath $py `
    -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
    -PassThru -NoNewWindow

# 5) 等健康检查变 ok
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 800
    try {
        $h = Invoke-RestMethod "http://127.0.0.1:8000/health" -TimeoutSec 2
        if ($h.status -eq "ok") { $ok = $true; break }
    } catch { }
}
if (-not $ok) {
    Say "  [错误] 服务没起来。常见原因：依赖没装（跑 install.ps1）、Key 无效、端口被占。" "Red"
    Read-Host "按回车退出"
    exit 1
}

Say "  就绪：llm=$($h.llm_model)  知识块=$($h.kb_sources) 个  缺环境变量=$($h.missing_env.Count) 个" "Green"

# 6) 打开浏览器（优先 Edge 应用窗口，看着更像“应用”）
$url = "http://127.0.0.1:8000/"
$edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path $edge)) { $edge = "C:\Program Files\Microsoft\Edge\Application\msedge.exe" }
if (Test-Path $edge) {
    Start-Process -FilePath $edge -ArgumentList "--app=$url", "--window-size=1400,900", "--window-position=60,40"
} else {
    Start-Process $url
}

Say ""
Say "  ====== 演示操作顺序（照着点就行）======" "White"
Say "  1. 点右下角 [开始上课]        → 总控开场" "White"
Say "  2. 点 [下一步] ×3~4 次        → 主讲逐段讲，注意右上角进度标签" "White"
Say "  3. 输入框发问，例如：刚才那个 -1 是什么意思？  → 回车" "White"
Say "  4. 再点 [下一步] ×2~3 次      → 三个 AI 同学开始讨论" "White"
Say "  5. 点 [提前下课]              → 右侧出现知识点/重难点/错题总结" "White"
Say "  6. 点 [下载笔记（Markdown）]  → 演示成果可带走" "White"
Say ""
Say "  服务地址：$url    （本窗口别关，关了就停服务）" "DarkGray"
Say "  演示结束：在本窗口按 Ctrl+C，或直接关闭窗口。" "DarkGray"
Say ""

# 7) 前台等待，让窗口保持存活
try { while (-not $proc.HasExited) { Start-Sleep -Seconds 2 } } catch { }
Say "服务已退出。" "Yellow"
