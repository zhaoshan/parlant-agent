# parlant-agent-runtime 多 pod 验证镜像（构建 context 需包含 /parlant 与 /parlant-agent/parlant-agent-runtime）
# 说明：不拷贝 .env / parlant-data / .venv；运行期环境变量由 --env-file 注入。
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_NO_CACHE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir "uv>=0.5"

WORKDIR /workspace/parlant-agent/parlant-agent-runtime

COPY parlant /workspace/parlant
COPY parlant-agent/parlant-agent-runtime/pyproject.toml ./pyproject.toml
COPY parlant-agent/parlant-agent-runtime/uv.lock ./uv.lock
COPY parlant-agent/parlant-agent-runtime/app ./app

RUN uv sync --frozen --no-dev

EXPOSE 8000 8818
CMD [".venv/bin/python", "-m", "app.main"]
