# syntax=docker/dockerfile:1
# 后端一体化镜像（含 FastAPI API、已构建前端静态产物、免费本地 ONNX 向量模型权重）
# 构建前请先在本地或通过前端阶段生成 web/dist（多阶段构建会自动构建前端）。
FROM node:22-slim AS web-builder
WORKDIR /build/web
COPY web/package.json ./
RUN npm install --no-audit --no-fund --registry=https://registry.npmmirror.com
COPY web/index.html web/vite.config.js ./
COPY web/src ./src
RUN npm run build

FROM python:3.13-slim AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_MODE=mock \
    APP_ENV=production \
    EMBEDDING_PROVIDER=local \
    LOCAL_EMBEDDING_BACKEND=onnx

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -i https://mirrors.aliyun.com/pypi/simple/ -r requirements.txt

COPY pyproject.toml ./
COPY src ./src
COPY data/corpus ./data/corpus
COPY data/eval ./data/eval
RUN mkdir -p data/runtime data/quarantine

# 安装本地源码包，使 aftercare 可在任意目录导入
RUN pip install --no-deps -e .

# 预下载免费本地 ONNX 向量模型权重（约 24MB），容器运行期无需访问外网下载模型
RUN python -c "from aftercare.retrieval.embeddings import ensure_onnx_model_files; from pathlib import Path; ensure_onnx_model_files(Path('/app/data/models/bge-small-zh-v1.5-onnx'))"

COPY --from=web-builder /build/web/dist ./web/dist

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health/ready', timeout=3)" || exit 1

CMD ["uvicorn", "aftercare.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
