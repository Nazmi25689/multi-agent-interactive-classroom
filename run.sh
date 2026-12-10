#!/usr/bin/env bash
# 启动脚本（Linux / macOS）。先执行 bash install.sh。
set -euo pipefail
cd "$(dirname "$0")"

if [ -f ".venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  . .venv/bin/activate
fi

if [ ! -f ".env" ]; then
  echo "[提示] 未找到 .env，先复制一份：cp .env.example .env，并填入模型 Key。" >&2
fi

PORT="${PORT:-8000}"
echo "==> 课堂启动中：http://localhost:${PORT}/"
echo "==> 健康检查：http://localhost:${PORT}/health"
exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
