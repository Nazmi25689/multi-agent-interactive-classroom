#!/usr/bin/env bash
# 一键安装脚本（Linux / macOS）
# 用法：bash install.sh
set -euo pipefail

cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[错误] 找不到 python3，请先安装 Python 3.10 或更高版本。" >&2
  exit 1
fi

VER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
MAJOR="${VER%%.*}"; MINOR="${VER##*.}"
if [ "$MAJOR" -lt 3 ] || { [ "$MAJOR" -eq 3 ] && [ "$MINOR" -lt 10 ]; }; then
  echo "[错误] 需要 Python 3.10+，当前是 $VER。" >&2
  exit 1
fi

echo "==> 使用 Python $VER"
if [ ! -d ".venv" ]; then
  echo "==> 创建虚拟环境 .venv"
  "$PY" -m venv .venv
fi

if [ -f ".venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  . .venv/bin/activate
fi

echo "==> 安装依赖（国内网络会自动改用清华镜像源）"
if ! pip install -q -r requirements.txt; then
  echo "==> 直连 PyPI 失败，改用清华镜像源重试"
  pip install -q -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple \
    --trusted-host pypi.tuna.tsinghua.edu.cn
fi

if [ ! -f ".env" ]; then
  echo "==> 生成 .env（请填入你自己的模型地址与 Key）"
  cp .env.example .env
fi

echo "==> 预热中文分词词典（只需一次）"
python -c "import jieba; list(jieba.cut('预热词典'))" || true

cat <<'EOF'

安装完成。下一步：
  1. 编辑 .env，填入 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
  2. 运行 bash run.sh
  3. 浏览器打开 http://localhost:8000/

注意：.env 里不要提交到任何仓库（已加入 .gitignore）。
EOF
