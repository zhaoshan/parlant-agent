#!/usr/bin/env bash
# 构建 runtime 多 pod 验证镜像：临时上下文中保持 /parlant 与 /parlant-agent/parlant-agent-runtime
# 相对布局（pyproject 的 [tool.uv.sources] 指向 ../../parlant）。不拷贝 .env/parlant-data/.venv。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PARLANT_DIR="${PARLANT_SRC_DIR:-$REPO_ROOT/../parlant}"
BUILD_DIR="${BUILD_DIR:-/tmp/runtime-build}"
IMAGE="${IMAGE:-parlant-agent-runtime:multipod}"

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/parlant-agent"
rsync -a --exclude '.venv' --exclude '__pycache__' --exclude '.pytest_cache' \
  --exclude '.ruff_cache' --exclude '.mypy_cache' --exclude '.git' \
  "$PARLANT_DIR/" "$BUILD_DIR/parlant/"
rsync -a --exclude '.venv' --exclude '__pycache__' --exclude 'parlant-data' \
  --exclude '.pytest_cache' --exclude '.ruff_cache' --exclude '.mypy_cache' \
  --exclude '.env' "$REPO_ROOT/parlant-agent-runtime/" \
  "$BUILD_DIR/parlant-agent/parlant-agent-runtime/"

docker build --network=host -t "$IMAGE" \
  -f "$REPO_ROOT/parlant-agent-runtime/Dockerfile" "$BUILD_DIR"
