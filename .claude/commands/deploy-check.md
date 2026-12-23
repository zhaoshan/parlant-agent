---
description: 部署前检查（依赖、环境变量、数据库迁移、重启服务、契约兼容）
allowed-tools: Bash, Read
---
基于 `git diff --stat HEAD~N..HEAD`（或当前未提交变更）做部署前检查：

1. 依赖：Python 子应用是否 `pyproject.toml`/`uv.lock` 变化需 `uv sync`；web 是否需 `npm install && npm run build`。
2. 环境变量：新增/变更的 `Settings` 字段与 `.env.example` 是否同步，列出目标机器需要配置的变量（不输出真实密钥值）。
3. 数据/存储：是否有新表/新列（`ensure_schema` 幂等迁移）、bucket/索引/种子脚本（如 `scripts/seed_*.py`）、Mongo 定义层数据变更需单独同步。
4. 运行时：哪些服务需重启（server/runtime/web），重启顺序与验证命令；新增 patch/hook 是否需重启 runtime。
5. 外部依赖/网络：新增的第三方域名、端口、SSO/CORS/代理/SSE 反向代理配置（SPA fallback、proxy_buffering off）。
6. 兼容性：API/SSE/定义 schema 是否向后兼容，是否需要发布新版本或数据迁移。
输出：可执行的部署 checklist 与验收命令。
