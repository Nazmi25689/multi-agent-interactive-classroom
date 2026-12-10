# 多智能体互动课堂 —— 单容器镜像
# 构建：docker build -t classroom .
# 运行：docker run -d -p 8000:8000 --env-file .env classroom
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖，利用镜像层缓存：改代码不必重装依赖
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 再拷代码（.dockerignore 已排除 .venv / .env / jieba.cache 等）
COPY . .

# 预热 jieba 词典，避免第一个用户等待 0.4s（失败不影响启动）
RUN python -c "import jieba; list(jieba.cut('预热词典'))" || true

EXPOSE 8000

# /health 用于云平台健康检查；degraded（缺 LLM 配置）也返回 200，避免被反复重启
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
