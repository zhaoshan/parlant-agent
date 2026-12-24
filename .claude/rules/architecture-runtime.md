---
paths:
  - "parlant-agent-runtime/**"
---
# parlant-agent-runtime 架构与约束（执行引擎，:8000 / 工具 :8818）

## 目录结构（新增能力必须落位）
```
parlant-agent-runtime/app/
├── main.py                  # 入口：install_runtime_patches → configure_langfuse_otel → p.Server
├── config/                  # Settings（env）
├── models/                  # 定义层 Pydantic schema（definition.py 是契约）
├── core/                    # AgentLoader/Builder/Unloader/Evaluator（只有这里装配 SDK 实体）
├── services/                # builtin_tools / http_tools / ragflow_retriever / agent_registry
├── extensions/              # 官方扩展点（EngineHooks、retrieval、observability）
├── patches/                 # A 类 monkey patch（必须 patch_guard.assert_anchor + main 登记）
├── routers/                 # FastAPI /internal/* 路由（require_internal_token）
└── utils/                   # 纯工具（journey_labels 等）
```

## 分层与边界
- runtime **不直接面向前端**；仅 runtime REST/SSE + `/internal/*`（必须 `require_internal_token`）。
- 定义层唯一事实源在 server Mongo；runtime 只读定义、只做加载/运行，**不得写定义层**。
- SDK 内部改动只能放 `app/patches/`：安装必须幂等、在 `app.main.install_runtime_patches()` 登记、`assert_anchor` 硬校验、并在 `docs/04-execution-chain/04-parlant升级平移指南.md` 登记锚点/风险；能走 EngineHooks 等官方扩展点（`app/extensions/`）的不写 patch。
- 热加载/卸载幂等且可重复：`AgentLoader.load` 先清理旧实体；`@draft`/版本实例的旅程/状态/指南 id 必须带实例后缀隔离；禁止绕过 loader 直接改 SDK store。
- 会话/客户/变量持久化按 settings（local 或 Mongo）；不得依赖进程 transient 状态作为业务正确性来源。
- 新工具：内置工具写在 `app/services/builtin_tools.py` 并注册进 `BUILTIN_TOOLS` + `builtin_tool_catalog()`；远程工具走 `app/services/http_tools.py`（`trust_env=False`、必填参数走 `input_schema.required`）。注意：`builtin_tools.py` 禁止 `from __future__ import annotations`（`@p.tool` 装饰器会断言失败）。
- 检索器：`app/services/ragflow_retriever.py`（纯 HTTP + 结果整理）；触发与注入在 `app/extensions/retrieval.py`（global 每轮 / guideline / journey state 绑定）。
- 观测：`app/extensions/observability/` + `app/patches/tool_call_span.py`/`span_enrichment.py`；新 span 必须带 `langfuse.observation.type` 与 input/output，观测异常不得中断引擎。

## 接口与契约
- `/internal/agents/...`、`/internal/skills/...` 等内部端点必须校验 `X-Internal-Token`，不暴露给公网。
- 工具结果统一 `ToolResult(data=...)`；失败在工具内吞错并回执（LLM 可见），不抛未捕获异常。
- SSE/事件 DTO：`source`/`kind` 在顶层，`data` 内是 message/chunks/status/tool_calls；改字段必须兼容 web + server。
- 定义 schema 新字段必须可选且有默认值，同步更新 `parlant-agent-web/src/api/agentDefinition.ts`；不要把业务断言放入变量默认值（全量注入 LLM，见 CLAUDE.md）。

## 日志规范（强制）
- 统一行格式（structlog 输出时间戳/级别，本服务用 `app/utils/log_format.py` 补前缀）：
  ```
  2026-12-24 10:08:24 [info    ] [business] [trace_id] 具体日志内容
  ```
  - `business`：小写 kebab-case 或 `模块:子类型`，如 `builtin-tools`、`retriever:<retriever_id>`、`evidence-fusion`、`skill-runner:<name>`、`retrieval`；禁止再在消息里重复 `[business]` 前缀。
  - `trace_id`：有则必带（`context.tracer.trace_id` 优先；工具/检索器内用 `EntityContext` / `current_trace_id()`）；确实无 trace 时可省略该 bracket。
  - 统一使用 `app/utils/log_format.py` 的 `log_info/log_warning/log_debug/log_error/current_trace_id/trace_id_for_context`；**禁止在工具/检索器/融合/技能执行等主链路使用裸 `print`**。
- 请求/处理级日志必须可定位：每个请求至少记录 `trace_id`、`session_id`、`agent_id`（适用时）；`evidence_fusion` 必须记录归一化来源摘要（source/parse_mode/items/rejected/truncated/warnings）、去重/阈值/top_k 各阶段数量与 final 注入条数/截断标记。
- 失败必须可定位：解析降级（`normalize_degraded`）、失败/跳过来源（`skipped_events`）、降级原因（embedding 不可用/超时）、异常（type + 截断 message）使用 WARNING/ERROR 并带 `trace_id`；禁止静默吞错。
- 敏感/大内容约束：禁止记录密钥、token、api_key、完整 prompt/完整工具或技能输出、PII；需要记录数据详情时必须使用白名单摘要并截断（如 `title ≤40`、`content_preview ≤50` 字符、`url ≤120`、`error ≤300`），列表需有上限（默认 ≤50 条）。
- 日志失败不影响主链路（观测/格式化异常必须捕获并降级）。

## 禁止规则
- 禁止 `trust_env=True`/默认代理访问 127.0.0.1 或 server（必须 `trust_env=False` 且带 timeout）。
- 禁止硬编码密钥/URL/端口/模型名（走 settings/env 或定义层）。
- 禁止在 async 路径中调用阻塞网络/子进程/大文件 IO；外部调用必须 timeout。
- 禁止无界 `asyncio.create_task`（必须保存引用、TTL GC/取消，或 await 超时）；禁止静默 `except: pass`（必须 noqa + 日志/理由）。
- 禁止改 `../parlant` 源码除非更新升级平移指南；禁止绕过 `patch_guard` 安装 patch。
- 禁止把调试 print 留在主链路，统一使用 `app/utils/log_format.py` 的日志格式（见「日志规范」；带 `trace_id` 与 `[business]` 前缀）。
