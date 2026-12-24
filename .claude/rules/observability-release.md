# 发布可观测性规范：指标采集 / 监控 / 告警 / APM（上线前检查）

> 本规范为**发布上线前的 harness 检查配置**：当前阶段可暂不实现采集/监控/告警，但每个上线版本必须逐项评估并在发布说明中记录状态（已实现/延期原因/负责人）。与 `engineering-standards.md` §7（可观测性）和 §8（性能规范）配合使用。

## 1. 目标与原则（参考业界实践）
- **三类信号统一**：Traces（请求/阶段链路，已有 Langfuse OTel）、Metrics（时序聚合）、Logs（结构化事件）并行；用 `trace_id` / `request_id` 互相关联（参考 OpenTelemetry Signals）。
- **Vendor-neutral 采集**：优先用 OpenTelemetry SDK/Collector 统一接收与转发（批处理、重试、脱敏、采样都在 Collector 层做），避免应用代码绑定单一后端；小规模可直连后端，规模扩大后加 Collector（参考 OTel Collector 文档）。
- **指标用 Prometheus 语义**：RED 方法（Rate/Errors/Duration）覆盖服务，低基数 labels；告警走 Prometheus Alertmanager / Grafana Alerting（参考 Prometheus alerting 实践：少而准、面向用户症状、带 runbook 链接）。
- **告警面向 SLO/症状**：优先告警「用户可感知的症状」（问答 p95、错误率、SSE 断流、无回复），而不是每个内部原因都 page；按 SLO/错误预算设置告警阈值与静默窗口（SRE Workbook `alerting-on-slos`）。
- **日志可检索**：生产结构化 JSON 日志进入 ELK/OpenSearch（或 Loki）；保留 `timestamp/level/service/business/trace_id/request_id/session_id/agent_id/message`，做索引与保留期管理，脱敏密钥/PII。
- **APM 选型（开源/自建优先）**：
  - 轻量起步：OpenTelemetry Collector + Prometheus + Grafana + Alertmanager + Loki（日志）/Tempo（trace）；三应用现有 Langfuse 可继续做 LLM trace 主视图；
  - 一站式 APM：SigNoz（OTel + ClickHouse，trace/metrics/logs + 告警一体）或 Grafana 全家桶；
  - 错误追踪：Sentry（前后端异常聚合）；
  - 黑盒/可用性：Prometheus blackbox_exporter 或 Uptime Kuma 监控 health/SSE 端点；
  - 不建议把所有东西只塞进 Langfuse：Langfuse 偏 LLM trace，不替代服务 metrics/告警与日志检索。
- **元监控**：监控/告警链路自身要可用（Collector/Prometheus/Alertmanager 存活、告警送达测试），避免静默失败（Prometheus alerting 元监控建议）。

## 2. 指标采集清单（必须覆盖的埋点）
### 3 应用通用
- `http_requests_total{service,method,route,status}` + `http_request_duration_seconds` histogram（route 用模板路径，禁止 session_id/user_id label）；
- `runtime_proxy_requests_total{route,status}`、下游超时/502 数量；
- 进程资源：CPU/内存/事件循环 lag（runtime FastAPI/uvicorn）、连接池/队列长度；
- Kafka/Redis/Mongo/MySQL/MinIO 可达性与错误计数（无则跳过）；
- 后台任务：`artifact_upload_total{status}`、`artifact_upload_duration_seconds`、过期清理结果、diagnosis job 状态。

### 问答链路业务埋点（结构化日志优先，必要时加 counter/histogram）
- `turn`：`trace_id, session_id, agent_id, mode(draft/published), source, status, total_latency_ms, first_response_ms, empty_reply`；
- `tool`：`tool_name, status(ok/error/timeout), duration_ms, payload_bytes, error_code`；
- `retriever`：`retriever_id, status(hit/empty/error/timeout), duration_ms, hit_count, raw_chars`；
- `skill`：`skill, mode(script/llm), status, duration_ms, error_code, output_chars, truncated`；
- `evidence_fusion`：`status(ok/low_confidence/no_results/conflict), normalized_count, deduped, threshold_passed, kept, dropped_threshold, dropped_topk, degraded, injection_truncated, normalization_ms/dedupe_ms/embedding_ms/scoring_ms/block_ms/inject_ms/elapsed_ms`；
- `embedding`：`model, texts_count, duration_ms, degraded`；
- `llm_judge`（阶段 2）：`enabled, duration_ms, conflicts, rejected, fallback`；
- `handoff`/`diagnosis`/`widget`：关键操作结果与耗时（`session_id`、`reason`/`error_code`，不含正文/密钥）；
- 前端：页面关键错误上报（不静默吞）、SSE 断线率（如果接入前端监控）。

### 日志规范（与 architecture-{runtime,server}.md 一致）
- 生产使用 JSON 或固定字段结构化日志，至少包含：`timestamp, level, service, business, trace_id/request_id, session_id/agent_id(适用), message, duration_ms(适用), error_code(适用)`；
- 统一格式：`时间戳 [level] [business] [trace_id] 内容`（开发控制台可读，收集层按 JSON 字段解析）；
- 禁止输出密钥/PII/完整工具原文/完整 prompt；原文走 artifact 引用（`raw_ref`）；
- 日志级别：正常关键节点 INFO、降级/失败 WARNING、异常 ERROR；避免每 token/每条 streaming chunk 打日志；
- ELK/OpenSearch/Loki 中建立索引模板与保留策略（如 7~30 天，按合规调整）。

## 3. 监控看板与告警建议（上线前至少具备）
### 看板（Grafana / SigNoz / Kibana）
1. **服务总览**：QPS、成功率/5xx、p50/p95/p99、活跃 SSE 连接、进程资源、runtime↔server 下游错误；
2. **问答链路**：端到端耗时分解（工具/检索/embedding/evidence_fusion/LLM）、各阶段 p95、超时与降级次数；
3. **工具与技能**：按工具/技能的成功率、超时率、错误码 Top、平均耗时；
4. **evidence_fusion**：status 分布（ok/low_confidence/no_results/conflict）、degraded 比例、kept/dropped、注入截断比例；
5. **artifact/存储**：上传失败率、上传延迟、MinIO/MySQL/Mongo 错误；
6. **人工/诊断/渠道**：转人工量、认领/交还、诊断失败、widget 初始化失败。

### 初始告警（与 §8 预算对齐；上线前按流量/业务确认）
- 问答端到端 p95 > 20s（5~10 分钟窗口）或 p99 > 30s → WARNING/PAGE；
- `evidence_fusion` p95 > 8s 或 embedding p95 > 5s 且占比升高 → WARNING；
- 工具/技能错误率 > 5%（10 分钟）或超时率 > 2% → WARNING；
- HTTP 5xx 比例 > 1%（5 分钟）或 runtime→server 502/超时突增 → PAGE；
- SSE 断流/异常关闭率 > 2% 或首响应 > 5s → WARNING；
- `low_confidence` / `no_results` 比例突增（如较 1h 基线翻倍）→ WARNING（提示检索/embedding/阈值异常）；
- artifact 上传失败率 > 10% 或 MinIO/MySQL 不可达 → WARNING（不阻塞对话但影响排障）；
- 诊断任务失败率 > 20% 或队列积压 → WARNING；
- 存活探测（/health、/api/health）连续失败/黑盒探测失败 → PAGE；
- 监控自身：Collector/Prometheus/Alertmanager 不可达或用测试告警链路失败 → 运维告警。

### 告警质量要求
- 告警必须有 runbook/排障链接（至少指向 trace 查询/日志查询/相关 docs）与 owner；
- 支持分组/抑制/静默/维护窗口，避免风暴；告警恢复后应能自动 RESOLVED；
- 只对可行动的症状告警；不要把普通 INFO 日志转成告警；
- 发布前验证一条测试告警能到达值班渠道（邮件/IM/电话按团队约定）。

## 4. 发布前检查清单（Release Observability Readiness）
- [ ] 新增/修改流程有结构化日志（带 trace_id/业务标签）与阶段耗时字段；
- [ ] 新增外部依赖有 timeout/降级/错误计数，且计入 metrics/log；
- [ ] 关键路径已定义 SLO/性能预算（对照 engineering-standards §8），没有明显退化；
- [ ] 有对应看板或明确延期项（记录负责人/计划版本）；
- [ ] 关键失败/超时/降级有告警规则（或明确仅先指标后告警的过渡方案）；
- [ ] 日志/artifact 保留期、脱敏、访问权限已确认；
- [ ] 告警通道与升级路径已验证（含监控自身可用性）；
- [ ] 成本/采样策略已评估（高基数 labels、全量日志、trace 采样）。

## 5. 当前项目状态（记录）
- 已具备：Langfuse OTLP trace（含 tool/retriever/evidence_fusion/LLM spans）、结构化日志（统一格式 + trace_id）、artifact 原始结果归档（MinIO + MySQL TTL）。
- 待实现（上线前）：Prometheus metrics 导出（建议 runtime/server 增加 `/metrics` 或 OTel Collector 接收）、ELK/OpenSearch/Loki 日志采集与看板、Alertmanager/Grafana 告警规则、黑盒探测与元监控。
- 参考来源：OpenTelemetry Signals/Collector 文档、Prometheus Overview/Alerting practices、Google SRE Workbook: Alerting on SLOs、Elastic Observability、SigNoz Architecture 文档（2026-12 查阅）。
