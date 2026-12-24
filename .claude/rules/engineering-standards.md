# 统一工程规范（边界条件 / 错误处理 / 多副本 / 并发 / 安全 / 兼容 / 可观测）

> 全项目强制。新功能设计评审与交付前必须对照；Stop hook 对可自动化的项做拦截校验。
> 判定原则：**每个要求都要能落到测试/断言或明确的代码机制上，不写“已考虑”。**

## 1. 边界条件
- 所有外部输入（HTTP body/query/header、SSE/消息、文件上传 zip、变量、模型输出、外部 API 响应）在边界层显式校验：类型、必填、长度上限、枚举、范围、空白串、Unicode/中文编码、`None`、空列表、重复项、超大 payload。
- 必须显式定义并测试：空/缺失/非法/边界值（0、负数、最大长度、超时、部分失败）。
- 所有外部调用必须有**超时**（httpx/requests/boto3/subprocess 均有 timeout）；有界重试与退避；禁止无上限循环/无界 `asyncio.create_task`；大结果必须截断并标明 `truncated`。
- 列表接口必须有分页/limit 上限；上传必须限制文件数/单文件大小/总大小（zip 防路径穿越与 zip bomb）。
- 每条边界规则至少有一个对应测试（见 `testing.md`）。

## 2. 错误处理
- API 错误统一映射为明确的 HTTP 状态码 + 可读 `detail`（或稳定错误码，如 `INSUFFICIENT_STOCK`）；保留语义：400/422 参数、401/403 鉴权、404 不存在、409 冲突、502 下游失败。
- 禁止把内部堆栈、连接串、密钥回传前端；日志可记录类型+上下文但必须脱敏。
- 禁止裸 `except:` 与无说明的静默吞错；捕获宽异常必须 `# noqa: BLE001` 并附原因，且至少写 warning 日志；可降级能力（检索、通知、指标）失败不得中断主链路。
- 前端必须处理 loading / 空态 / 错误态 / 重试恢复，错误信息对用户可读；不要只 `console.error`。
- 异步任务/子进程必须在超时、取消、异常路径清理（kill/wait/cancel），不得泄漏。

## 3. 多副本（多 pod）部署
- 正确性状态不得依赖进程内存：会话/配置/队列/台账/对象存储以 Mongo/MySQL/MinIO 或 **无状态令牌（HMAC）** 为准；进程内缓存只允许作为可重建加速层（如评估缓存、hook pending map）。
- 所有实例可互换：新副本启动即可接管；应用启动/关闭幂等；后台任务（评估、清理）多副本重复执行必须安全。
- 幂等性：写接口支持 request_id/message_id 幂等；数据库用唯一约束/原子条件 UPDATE/UPSERT，不依赖先查后写（可参考 `claim_handoff` 原子 UPDATE）。
- 配置（URL/端口/密钥/开关）全部来自 env/Settings，不写死本机地址；跨副本共享限流/配额需外部存储。
- 新增内存态必须写明为什么单副本安全或多副本行为一致，并在规则评审中说明。

## 4. 业务并发
- 共享资源竞争使用数据库原子操作（条件 UPDATE、唯一索引、事务）或显式锁；禁止 read-modify-write 竞态。
- 并发重复请求（双击/重试/SSE 重放）必须幂等（去重/upsert）；SSE offset 单调、重连续传。
- 异步并发调用使用 `asyncio.gather`/超时控制；共享可变全局字典读写注意事件循环单线程但需防跨请求泄漏（按 trace/session key + TTL GC）。
- 并发/竞态场景必须有测试（如 409 冲突、重复消息不双写、超时取消）。

## 5. 安全
- 密钥/凭据只放 `.env`、环境变量或密钥管理，**禁止提交 git、写日志、写前端、写测试夹具/文档示例真实值**；`.env.example` 只留占位符。
- 除明确公开端点（如 `/api/widget/*` 用 key+token+域名白名单、`/api/auth/mode`）外，所有 API 必须经鉴权/授权依赖；内部端点必须校验 `X-Internal-Token`。
- 输入校验 + 输出编码：防路径穿越（zip/文件读取）、命令注入（禁止 `shell=True` / 拼接 shell）、SQL 注入（只用 ORM/参数化，禁止字符串拼接 SQL）、SSRF（外部 URL 仅来自配置/白名单）、XSS（React 默认转义，禁止 `dangerouslySetInnerHTML`/`innerHTML` 写入不可信内容）。
- 禁止 `eval`/`exec`/`pickle.load`/不安全 `yaml.load`；子进程参数用列表传参不复用 shell；文件/对象存储 key 做规范化与前缀校验。
- 服务间内部 HTTP 客户端必须 `trust_env=False` 直连并设置超时；CORS 白名单最小化；敏感字段（api_key/secret/token）不得出现在响应/异常/日志。
- 依赖变更必须通过 SCA 扫描（`/security-scan` 或 hooks）。

## 6. 兼容性
- API/SSE 契约变更必须向后兼容（只增可选字段，不改语义/不改名；破坏性变更需版本化并同步 web types/client）。
- 定义层 JSON（`agent-definition.json`）旧数据必须可加载：新字段有默认值、容忍 `null`；`parlant-agent-runtime/app/models/definition.py` 与前端 `api/agentDefinition.ts` 同步修改。
- 数据库变更必须幂等迁移（`ensure_schema` 中 information_schema 检查后再 ALTER），兼容已有表；不得破坏已有行。
- 保持既有 Agent/渠道/会话行为不回退：不要改其它 Agent 的全局默认；行为变更通过配置开关或仅新增路径。
- Python 3.11、Node/Vite/React 版本按各子项目锁定；不要引入需要本机编译的特殊依赖（见 CLAUDE.md Parlant 坑）。
- 不允许在同步代码中做阻塞网络/文件大 IO（async 路由内用 async 客户端或 `asyncio.to_thread`）。

## 7. 可观测性
- 结构化日志（structlog/logging）带上下文字段：`request_id`、`session_id`、`agent_id`、`trace_id`（有则带）；禁止打印密钥/PII；错误日志包含异常类型与关键输入（截断）。
- 新外部调用（LLM/检索/工具/HTTP）必须可观测：接入 OpenTelemetry/Langfuse span，含 input/output/metadata 或 duration、错误级别；新增工具需能被 `tool_span` patch 覆盖（或显式记录）。
- 新 API/关键业务流程需有可定位日志或指标（耗时、队列长度、失败原因）；前端关键失败态记录但不泄露敏感信息。
- 观测代码不得成为主链路单点：观测失败静默降级（`try/except` + 必要 noqa），不得影响响应正确性。

## 8. 性能规范（阶段耗时与问答全链路预算）

> 性能是功能的一部分：任何新功能（工具/检索器/技能/融合/中间件/前端）在设计与交付前必须评估其对「一轮问答全链路」的耗时影响，并在日志/span 中带 `*_ms` 阶段计时。不得以“功能正常”作为交付标准。

### 8.1 硬性要求
- **外部调用批量与超时**：LLM/embedding/检索/工具/HTTP 必须显式 timeout + 有界重试/降级；同类多条输入必须批量请求（禁止在请求路径逐条调用 N 次外部服务）。
- **请求路径零阻塞**：非关键路径工作（artifact 上传、日志落盘、指标上报、通知、统计）必须异步/后台且失败仅告警；禁止在请求路径同步写大对象、同步 boto3/文件/网络 IO。
- **可降级**：embedding/LLM/检索/artifact 失败或超时必须降级（仍返回答案/证据/跳过），并记录 `degraded`/warning（带 trace_id）；不得因观测/优化组件拖垮主链路。
- **缓存**：重复的 embedding/检索/配置拉取允许使用带 TTL 或内容哈希的缓存；进程内缓存只能做加速层，正确性状态仍以 DB/Mongo 为准。
- **禁止回归**：新功能不得让已测基准显著退化；涉及问答链路的变更需记录基线（p50/p95）并更新本规范/验收测试中的预算断言或人工复核记录。

### 8.2 阶段时间预算（默认基线，可配置但不得静默放宽）

| 阶段 | 目标（正常） | 告警阈值 | 硬超时/降级 |
|---|---|---|---|
| 普通 API（非下游） | p95 ≤ 300ms | p95 > 800ms | 请求超时按 Settings |
| DB/Mongo 单次查询 | p95 ≤ 50ms | p95 > 200ms | 按客户端 timeout |
| 工具调用（内置/remote/技能） | p95 ≤ 5s（外部服务） | > 8s | 工具 timeout（技能 30s / 文本技能 60s） |
| RAGFlow 检索 | p95 ≤ 3s | > 6s | retriever timeout（默认 30s，配置优先） |
| evidence_fusion 确定性阶段（归一化+去重+打分+证据块+注入） | p95 ≤ 100ms | > 300ms | 不得阻塞 |
| embedding 批量（≤20 条，单次调用） | p95 ≤ 3.5s | > 5s | timeout 10s，超时降权重重归一化降级；需同步评估 `min_final_score` |
| LLM 冲突判定（阶段 2，可选，单次批量） | p95 ≤ 6s | > 8s | timeout 8s，降级为不判冲突（`ok`） |
| artifact 原文上传（后台异步） | 后台 p95 ≤ 5s | 失败/超时 > 10s | 不占问答路径；失败仅 WARNING |
| 一轮问答端到端（SSE 首响 → 最终回复） | p95 ≤ 15s | p95 > 20s / p99 > 30s | 各外部调用超时上限兜底 |

> 基线参考（2026-12-24 实测）：20 条文本 embedding（`nemotron-3.5-embed-1b`）warm 2.75~3.07s、首次冷调用 12.16s；`evidence_fusion` 总耗时 2.8~5.7s 主要由 embedding 外部调用决定。embedding/LLM 慢请求必须降级并告警，禁止在等待中无界重试。

### 8.3 计时与观测要求
- 每个新阶段必须记录 `*_ms` 耗时（结构化日志 + Langfuse span metadata，带 `trace_id`）；`evidence_fusion` 已记录 `normalization_ms / dedupe_ms / embedding_ms / scoring_ms / block_ms / inject_ms / elapsed_ms`。
- 外部调用 span 必须包含 input/output（有界预览+artifact 引用）与耗时/错误级别；失败/降级必须可计数（`degraded`、`warnings`、`error_code`）。
- 性能预算的自动化测试应验证「计时字段存在/非负/超时降级路径」；不在单测中硬断言真实外部时延以免抖动。
- 上线前按 `.claude/rules/observability-release.md` 检查指标采集、监控看板与告警。

## 9. 交付门禁（Stop hook）
`.claude/hooks/stop-delivery-gate.sh` 在每次收尾时自动检查：lint、类型检查（TS/Python）、SAST（bandit + 自定义策略）、secret 扫描、测试文件与 AC 引用约束、受限测试执行。失败会把原因返回给 Claude 要求修复；可使用 `/quality-gate` 手动跑全量、`/security-scan` 跑 SAST+SCA。**不得通过删除测试/改小规则来绕过门禁**；规则调整需同步更新本文件与验收说明。
