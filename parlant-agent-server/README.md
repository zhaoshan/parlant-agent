# parlant-agent-server

**BFF / 元数据服务**：前端唯一后端入口。承载 Agent 定义 CRUD / 版本 / 发布编排（定义层唯一写方）、会话代理（REST + SSE 透传）、技能市场、诊断、自动仿真、鉴权与观测查询；不承载 Parlant 引擎（在 runtime）。

## 启动

```bash
uv sync
cp .env.example .env   # 填 MONGO_URI / MYSQL_URI / INTERNAL_TOKEN / RUNTIME_BASE_URL 等
.venv/bin/python -m app.main   # 监听 0.0.0.0:8081
```

前置：MongoDB、MySQL、MinIO；可选 Langfuse / RAGFlow。启动 lifespan 自动幂等建表/迁移（`ensure_schema`/`ensure_indexes`）。

## 能力与主要路由

| 域 | 路由与说明 |
|---|---|
| 定义与版本 | `/api/agents`：列表/详情/保存草稿/发布/回滚/版本/旅程布局/`POST /{id}/audit` 静态审计/`eval-status` |
| 会话与台账 | `/api/customers`、`/api/sessions`（建会话、列表、关闭、删除、事件、消息历史、SSE 透传）；`user_sessions` / `session_messages`（MySQL，UTC naive） |
| 人工转交 | `/api/sessions/{id}/handoff`、`/handoff/claim`、`/handoff/return`、`/api/handoff/queue`；`/api/internal/sessions/{id}/handoff` |
| 技能市场 | `/api/skills`：预置/手动/zip、文件下载、预检/试运行、输出契约、解析预览、`evidence_fusion` 开关；`/api/internal/skills/invoke` |
| 自动仿真 | `/api/agents/{agent_id}/sim-configs`、`/api/agents/{agent_id}/sim-runs`（后台客户模拟器执行） |
| 诊断 | `/api/sessions/{session_id}/diagnosis`（异步任务 + latest） |
| 渠道 Widget | `/api/widget/*` 公开 API（key + HMAC token + Origin 白名单）；`/api/agents/{agent_id}/widgets/*` 管理 CRUD |
| 观测与设置 | `/api/traces/*`（Langfuse 代理 + artifact）、`/api/settings`（平台配置）、`/api/tools/builtin` |
| 鉴权 | `AUTH_MODE=dev|gateway`；`app/authz/` Provider/权限点/中间件；`/api/auth/*`（mode/login/refresh/sso/memberships/switch-tenant、`/api/me`） |
| 内部 | `/api/internal/*`：published-agents、settings、artifacts；与 runtime 共享 `INTERNAL_TOKEN` |

## 代码结构

```
app/
├── main.py             # lifespan 装配连接/仓储/服务、路由与中间件（WidgetCors 最外层）
├── config/settings.py  # 环境变量集中配置（含 IAM/诊断/仿真/MinIO 配置）
├── authz/              # AuthorizationContext / Provider(dev,gateway) / permissions / middleware
├── models/             # HTTP DTO + SQLAlchemy ORM（会话、技能、诊断、仿真、artifact、平台设置）
├── databases/          # MongoConnection / MySqlConnection
├── repository/         # Mongo 定义/布局/Widget；MySQL 台账/消息/技能/诊断/仿真/设置/artifact
├── services/           # agents / sessions / skills / simulation / diagnosis / settings / artifacts
├── boundary/           # RuntimeClient / LangfuseClient / MinioClient（trust_env=False + timeout）
├── routers/            # HTTP 薄层（校验 + authz require + service 调用 + 错误映射）+ internal/
└── middleware/         # WidgetCors（仅 /api/widget/）
```

## 关键约定

- 定义层 Mongo 由本服务独占写；发布 = 推 runtime 热加载成功后才置 published；草稿/版本永远向前。
- 会话有效性在台账侧判定（`status=active` 且未结束且未超时）；`request_id/user_id/user_name` 用 query 传（中文安全）。
- SSE 透传旁路是消息历史唯一落库来源（前端须保持 SSE）；修改 SSE 帧格式需同步 web Simulate/Console/Widget。
- 所有下游 HTTP `trust_env=False`；`load_agent` 超时 600s；外部边界输入校验、超时、截断与脱敏见 `.claude/rules/`。
- 已知待完善：输入审核、限流、业务审计、部分平台配置/渠道治理等，见 `docs/06-dev-process/13-能力现状与待完善.md`。
