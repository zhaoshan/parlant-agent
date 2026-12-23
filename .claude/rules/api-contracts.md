---
paths:
  - "parlant-agent-runtime/app/routers/**"
  - "parlant-agent-server/app/routers/**"
  - "parlant-agent-server/app/models/http_schemas.py"
  - "parlant-agent-web/src/api/**"
  - "parlant-agent-runtime/app/models/definition.py"
---
# 跨应用接口与数据契约规则

1. **单一事实源**：Agent 定义 schema 以 `parlant-agent-runtime/app/models/definition.py` 为准，前端类型镜像在 `parlant-agent-web/src/api/agentDefinition.ts`；任何字段增删改必须三处同步（runtime 模型、web 类型、文档/测试），新字段必须 optional + 默认值以兼容已存 Mongo 数据。
2. **REST 约定**：JSON UTF-8；时间 UTC（ISO 8601 / DB naive UTC）；错误统一 `{"detail": "..."}` + 语义化 HTTP 状态码（400/401/403/404/409/422/502）；分页使用 `limit/offset` 并返回 `count/total`；新增破坏性变更需新路径/版本，不得改旧响应字段语义。
3. **SSE 约定**：事件帧 `data: {id?, source, kind, offset, trace_id, data}`；`kind=message/status/tool/custom`；`source=customer/ai_agent/human_agent/human_agent_on_behalf_of_ai_agent`；message 流式 `chunks` 以 `null` 结束；前端解析不得依赖 `data.kind`。
4. **鉴权边界**：公开端点仅限显式白名单（`/api/auth/*` 公开项、`/api/widget/*` 以 public_key+widget_token+域名白名单自鉴权）；其余 `/api/*` 走 `require(permission)`；`/api/internal/*` 走 `X-Internal-Token`。新增公开端点必须更新 authz middleware 白名单、文档与安全测试。
5. **工具/检索器结果契约**：工具返回 `ToolResult(data=...)`；`invoke_skill` 返回 `{status, skill, exit_code?, output?, error?, truncated?}`；检索器 data 为 `{results:[{content, source, score}], total}`；失败返回错误对象不抛未捕获异常。
6. **SSE/消息落库**：消息历史通过 SSE 旁路写入 `session_messages`（`(session_id, message_id)` 幂等 upsert）；前端必须保持 SSE 打开；新增消息类型需同时支持 server 落库、web Simulate/Console、widget frame。
7. **部署/热加载契约**：`publish` 成功才切换 published；`@draft` 实例子实体 id 加 `@draft` 后缀；runtime 启动/热加载失败要显式报错不静默；Mongo 定义层由 server 独占写。
8. 契约变更必须附带：对应 AC、runtime/server/web 测试、文档更新（`docs/`）以及迁移/兼容说明。
