---
paths:
  - "parlant-agent-server/**"
---
# parlant-agent-server 架构与约束（BFF/元数据，:8081）

## 目录结构（新增能力必须落位）
```
parlant-agent-server/app/
├── main.py           # lifespan 初始化连接/仓储/服务；路由注册；中间件顺序（WidgetCors 最后）
├── config/           # Settings：全部 env 集中读取（含 .env load_dotenv）
├── models/           # Pydantic HTTP body + SQLAlchemy ORM（chat_session.py / skill.py）
├── databases/        # MongoConnection / MySqlConnection
├── repository/       # 数据访问（定义层 Mongo / 台账 MySQL；ensure_schema 幂等迁移）
├── services/         # 业务编排（agents / sessions / skills；不直接暴露 HTTP）
├── boundary/         # 下游客户端：RuntimeClient / LangfuseClient / MinioClient
├── routers/          # HTTP 层（薄）：Pydantic 校验 + authz require + service 调用 + 错误映射
├── authz/            # Dev/Gateway 鉴权 + RBAC + PUBLIC_PREFIXES
├── middleware/       # CORS / WidgetCors（仅 /api/widget/）
└── scripts/          # 运维脚本（seed 等，只读/幂等）
```

## 分层与边界
- router 只做参数校验/鉴权/响应组装；业务在 service；SQL/Mongo 只在 repository；下游 HTTP 只在 boundary。
- **定义层 Mongo `agent_definitions` 由 server 独占写**；publish = 推 runtime 热加载成功后再改状态（失败不改），版本永远向前，草稿固定 draft 槽。
- 台账 MySQL：时间一律 naive UTC（`datetime.now(timezone.utc).replace(tzinfo=None)`）；列变更走 `ensure_schema` 的 information_schema 检查 + `ALTER TABLE`（幂等）；禁止破坏已有数据。
- 下游调用：所有 runtime/langfuse/minio 客户端 `trust_env=False` + timeout（load_agent 600s 例外已约定）；同步 SDK（boto3）必须 `asyncio.to_thread`。
- 公共/内部端点：除 authz `PUBLIC_PREFIXES` 白名单（`/api/auth/mode` 等、`/api/widget/*` key+token 自鉴权）外，路由必须 `Depends(require(...))`；`/api/internal/*` 必须 `require_internal_token`。web widget 域白名单 + HMAC token 不可削弱。
- 技能执行：子进程参数列表（禁止 shell=True）、临时目录 cwd、路径穿越校验、超时、stdout 截断；`required_env_vars` 只注入白名单 env；预置技能（is_preset）禁止界面修改/删除，仅内部 seed 可覆盖。
- 观测：请求错误映射统一 helper（`httpx` 下游错误→404 透传/502）；日志含 request_id/agent_id/session_id；不得打印密钥（api_key、token、MinIO secret、EASTMONEY_APIKEY）。

## 契约
- 时间戳 UTC ISO（`...Z` 或 naive UTC DB 字段）；ID 前缀约定：`gdl_/obs_/jny_/sta_/rtr_/skl_/pk_`；deploy `deployment_id` 绑定 `user_sessions.deployment_id`。
- SSE 透传（`routers/sessions.py::_maybe_record_frame`）是消息历史唯一旁路：改动 SSE 帧格式需兼容 web Simulate/Console/Widget 三处解析。
- API 错误：`HTTPException(detail=str)`；前端 client 取 `detail`；新增状态码需在规则/测试中说明。
- 新表/新列必须有 ORM 模型 + ensure_schema 迁移 + 测试。

## 日志规范（强制）
- 统一行格式（`app/main.py` 通过 `UnifiedLogFormatter` 统一时间戳与小写级别；消息由 `app/utils/log_format.py` 补前缀）：
  ```
  2026-12-24 10:08:24 [info    ] [business] [trace_id] 具体日志内容
  ```
  - `business`：小写 kebab-case，如 `authz`、`skills`、`skill-service`、`session-service`、`api-sessions`、`diagnosis`。
  - `trace_id`：有请求/链路 trace 时必带；没有 trace 时至少带 `request_id/session_id/agent_id`（按可用字段）；确实均无时可省略 trace bracket。
  - 统一使用 `app/utils/log_format.py` 的 `log_info/log_warning/log_debug/log_error`；**禁止新增裸 `print` 输出业务/错误日志**。
- 请求/处理级日志：每个请求/关键操作（技能调用、会话代理/旁路记录、转人工/认领/交还、诊断任务）需可定位（业务标签 + 请求/会话/Agent 标识 + 结果/错误码）。
- 敏感/大内容约束：禁止打印密钥（api_key/token/MinIO secret/EASTMONEY_APIKEY）、完整请求体/工具原文/PII；需要记录详情时使用白名单摘要并截断（如 `content_preview ≤50`、`error ≤300`），列表设上限（默认 ≤50 条）。
- 日志异常不影响主链路；日志中统一不打印完整堆栈到响应，错误码与可读 detail 分离。

## 禁止规则
- 禁止 web/外部直接访问 runtime；runtime 只能由 server boundary 调用。
- 禁止在 router 里写业务逻辑/SQL/下游 httpx 调用；禁止绕过 service 直接写定义层。
- 禁止硬编码 host/port/凭据；禁止在日志/异常中输出密钥/PII；日志格式遵守「日志规范」（`app/utils/log_format.py`）。
- 禁止异步路由中同步阻塞（requests/同步 boto3/文件大 IO）；禁止无 timeout 的外部请求。
- 禁止非幂等迁移、破坏已发布版本/草稿状态机、或修改 `is_preset` 保护逻辑。
