# 链路观测原始结果归档（trace artifacts）

> 目标：Langfuse 中 tool/retriever span 保留**有界预览 + 摘要引用**，完整原始结果落 MinIO + MySQL 元数据，
> 通过带鉴权接口按 `trace_id` 查看/下载；补全排查能力同时避免 Langfuse payload 膨胀、敏感数据无界留存。

## 验收标准（EARS）

- **AC-ART-01**：WHEN runtime 完成一次工具调用（如 `invoke_skill` / `tavily_search`），THE SYSTEM SHALL 将完整 `ToolResult.data` 通过内部端点上架为 artifact（MinIO 对象 + MySQL 元数据：trace_id/kind/name/size/sha256/storage_key/expires_at），并在 `tool:<name>` span metadata 写入 `output_chars`/`output_sha256`/`output_truncated`/`raw_ref`（可获取时）。
- **AC-ART-02**：WHEN RAGFlow 检索器返回结果，THE SYSTEM SHALL 保存原始 HTTP 响应（含未截断 chunk）为 artifact，且在 `retriever:<id>` span metadata 写入 `raw_ref`/`raw_chars`/`raw_sha256`；注入 LLM 的检索 data 仍按 `MAX_CHUNK_CHARS=500` 截断。
- **AC-ART-03**：Langfuse 工具 span 输出预览 SHALL 受可配置上限约束（默认 8000 字符，超限标记 `…(truncated)` 且 `output_truncated=true`）；runtime SHALL 以非阻塞方式调度 artifact 上传（预生成 artifact_id/raw_ref 立即写入 span，HTTP 上传在后台任务执行，超时默认 10s）；IF artifact 上传失败/超时/服务端不可用，THEN THE SYSTEM SHALL 记录带 trace_id 的 WARNING 日志且不阻断工具执行与 span 上报；span 仍写入 `output_chars`/`output_sha256`。
- **AC-ART-04**：server SHALL 提供 `POST /api/internal/artifacts`（`X-Internal-Token` 校验）与 `GET /api/traces/{trace_id}/artifacts`、`GET /api/traces/{trace_id}/artifacts/{artifact_id}`（`TRACE_READ` 鉴权）；IF 跨 trace 访问不存在的 artifact，THEN THE SYSTEM SHALL 返回 404；IF payload 超上限/非法 trace_id/kind，THEN THE SYSTEM SHALL 返回 4xx 结构化错误且不落存储；IF MinIO 不可用，THEN THE SYSTEM SHALL 返回 503 且不写元数据。
- **AC-ART-05**：artifact 元数据 SHALL 记录 `expires_at`（默认 TTL 30 天，可配）并支持过期清理（删除 MinIO 对象 + MySQL 行）；IF 单 payload 超过 `TRACE_ARTIFACT_MAX_BYTES`（默认 2MB），THEN THE SYSTEM SHALL 拒绝（`ARTIFACT_TOO_LARGE`）。

- **AC-ART-06**：WHEN 观测页节点详情存在 `raw_ref`/`artifact_id` metadata，THE SYSTEM SHALL 展示「原始结果已归档」入口；点击后按鉴权接口加载并弹窗展示原始 JSON（超长截断展示并提示下载），支持「下载 JSON」；IF 加载失败，THEN THE SYSTEM SHALL 展示可读错误并提供重试；IF `output_truncated=true`，THEN UI SHALL 提示当前 Output 为有界预览。

## 测试映射

- server：`tests/test_trace_artifacts.py`（存储/大小校验/跨 trace 404/鉴权/内部端点/MinIO 失败 503/过期清理）
- runtime：`tests/test_trace_artifacts.py`（upload 成功/失败降级/统计摘要）、`tests/test_tool_span_artifact.py`（tool span metadata+预览截断）、`tests/test_retriever_artifact.py`（raw artifact + prompt 仍 500 截断）
- web：`src/components/ArtifactViewer.test.tsx`（raw_ref 解析/加载展示/错误重试）
