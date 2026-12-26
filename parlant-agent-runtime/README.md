# parlant-agent-runtime

**Parlant v3.3.1 执行引擎**：加载 Agent 定义、调度 AlphaEngine 执行问答 / 旅程 / 工具。不直接面向前端，Parlant REST/SSE 仅内网；前端唯一入口是 [parlant-agent-server](../parlant-agent-server/README.md)。

## 启动

```bash
uv sync
cp .env.example .env      # 填 MONGO_URI / QDRANT_URL / 模型 / INTERNAL_TOKEN 等
.venv/bin/python -m app.main
```

监听 `127.0.0.1:8000`（REST/SSE）+ `8818`（工具服务）。启动时后台从 server 拉取 published 定义加载；server 不可达时降级加载本地示例定义。

## 当前能力

- **定义加载**：`app/core/`（`loader` 门面、`builder` 实体装配、`evaluator` 后台评估、`unloader` 级联清理）；`@draft` 等 `@` 后缀实例隔离子实体 id；tool 节点补建 REEVALUATION 关系；旅程/指南评估缓存（`evaluation_cache.json`）与模型护栏。
- **存储**：session / customer / variable store 使用共享 Mongo（`SESSION_STORE_URI` 缺省复用 `MONGO_URI`，按 store 分库）；`parlant-data/` 保留 embedding/评估缓存与日志。
- **内置工具**：`app/services/builtin_tools.py`——`journey_node_counter` / `variable_update` / `tavily_search` / `transfer_to_human` / `invoke_skill`；remote 自定义 HTTP 工具见 `app/services/http_tools.py`。
- **扩展**：`app/extensions/`——检索器触发（`retrieval`）、证据融合（`evidence_fusion`）、工具写入后变量刷新（`variable_refresh`）、观测 hooks/OTEL（`observability/`）。
- **SDK 补丁**：`app/patches/`（DeepSeek reasoning 关闭与 gen_ai span、评估/对话模型分流、评估安全与稳定哈希、工具/span 观测、trust_env 直连、工具结果上限等）；启动时 `patch_guard` 校验锚点，缺失即失败。
- **可观测**：`LANGFUSE_*` 派生 OTEL_*；统一结构化日志（`app/utils/log_format.py`）；工具/检索原始结果归档至 server artifact。

## /internal/*（需 `X-Internal-Token`）

| 端点 | 说明 |
|---|---|
| `GET /internal/health` / `GET /internal/info` | 健康与运行时模型/版本信息 |
| `GET /internal/agents` | 已加载实例列表 |
| `GET /internal/agents/{id}/eval-status` | 评估就绪状态（模拟对话门禁） |
| `POST /internal/agents/{id}/load` | 幂等热加载完整定义（支持 @draft；校验定义 agent.id） |
| `POST /internal/agents/{id}/unload` | 卸载实例及子实体 |
| `POST /internal/agents/{id}/variables/override` | 按客户维度覆盖变量（按变量名解析引擎 id） |
| `GET /internal/builtin-tools` | 内置工具目录（web 工具编辑器使用） |

> `configure_api` 在 `p.Server.__aenter__` 内调用，端点内访问单例须请求期惰性 `get_runtime()`。

## 关键约定

- 热加载实体必须后台补评估，见 `docs/06-dev-process/07-评估机制与evaluation-cache.md`。
- 服务间 httpx 客户端 `trust_env=False`（避免 macOS 系统代理劫持 127.0.0.1）；`load` 超时单独配置（server 侧 600s）。
- Parlant 对 SIGTERM 不敏感，停止用 `kill -9`；首启 embedding 预热可能较慢（保留 `cache_embeddings.json` 可秒启）。
- 详细架构、数据与排障见 `CLAUDE.md` 与 `docs/`。
