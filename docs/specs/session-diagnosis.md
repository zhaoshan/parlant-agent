# 会话诊断（异步任务 + 逐轮核验 + 结果查看）

- **需求范围**：功能主路径 / 异步状态机 / 并发幂等 / 错误处理 / 版本兼容（草稿 vs 正式）/ 可观测 / 管理台
- **规格来源**：2026-12-23 设计确认（会话诊断落点在追踪与观测·会话记录页；第三阶段批量/定时诊断暂不做）
- **被测对象**：`session_diagnoses` 表（`app/models/diagnosis.py`、`repository/diagnosis_repository.py`）、`app/services/diagnosis.py`、`app/routers/diagnosis.py`、`parlant-agent-web/src/components/DiagnosisPanel.tsx`、`pages/Observability.tsx`
- **诊断模型**：独立配置 `DIAGNOSIS_LLM_MODEL_NAME / DIAGNOSIS_LLM_BASE_URL / DIAGNOSIS_LLM_API_KEY`（与对话/评估模型解耦）；系统级技能 `session_diagnosis` 提供 SOP，缺失时回退内置默认 SOP。

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-DIAG-01 | 功能主路径 / 并发幂等 / 版本记录 | WHEN 对存在的会话调用 `start(session_id)`，THE SYSTEM SHALL 创建 `session_diagnoses` 记录（status=pending，记录 agent_id、agent_version、agent_status=draft|published、definition_hash、turn_count、message_count、last_message_offset）并启动后台任务；WHILE 该会话已有 pending/running 诊断，再次 start SHALL 复用并返回 `reused=true` 不新建；IF 会话不存在，THEN 抛出 404 | `tests/test_diagnosis.py::test_start_creates_record_and_reuses_active__AC_DIAG_01` |
| AC-DIAG-02 | 功能主路径 / 版本识别 | WHEN 会话台账为草稿实例（`agent_model_version=draft` / instance 带 `@draft`），THE SYSTEM SHALL 记录 `agent_status="draft", agent_version="draft"` 并以草稿定义计算 `definition_hash`；正式版本问答 SHALL 记录 `agent_status="published"` 与版本号/定义 hash | `tests/test_diagnosis.py::test_version_metadata_draft_and_published__AC_DIAG_02` |
| AC-DIAG-03 | 错误处理 | IF 未配置诊断模型（`DIAGNOSIS_LLM_MODEL_NAME` 或 `BASE_URL` 为空），THEN 任务 SHALL 转为 `failed` 并记录明确原因（含“未配置诊断模型”），不抛未捕获异常 | `tests/test_diagnosis.py::test_missing_diagnosis_model_marks_failed__AC_DIAG_03` |
| AC-DIAG-04 | 功能主路径 / 可观测 | WHEN 后台任务执行，THE SYSTEM SHALL 按 request_id 分轮收集消息与每轮 trace 证据（指南匹配/工具/检索器/prompt 长度），调用诊断模型（系统技能 SOP 优先）解析结构化 JSON，合并确定性 findings 与 LLM 判定，落库 `completed`（result 含 summary/overall/turns、sop_source、model） | `tests/test_diagnosis.py::test_run_merges_deterministic_and_llm_issues__AC_DIAG_04` |
| AC-DIAG-05 | 边界条件 / 错误处理（确定性检查） | WHEN 一轮 trace 存在工具失败/空结果、检索空命中、无指南命中、prompt 过长、空回复，THE SYSTEM SHALL 分别产出 `TOOL_ERROR` / `TOOL_EMPTY` / `RETRIEVER_EMPTY` / `GUIDELINE_MISSED` / `PROMPT_OVERFLOW` / `EMPTY_REPLY` 确定性 issue（含 evidence）；trace 拉取失败 SHALL 降级为消息级诊断而不使任务失败 | `tests/test_diagnosis.py::test_deterministic_checks_and_trace_degraded__AC_DIAG_05` |
| AC-DIAG-06 | 错误处理 / 兼容性 | IF 诊断模型返回非合法 JSON，THEN 任务 SHALL 标记 `failed` 并记录解析失败原因；fenced JSON（```json ...```）SHALL 可被正确解析 | `tests/test_diagnosis.py::test_judge_json_parsing_and_failure__AC_DIAG_06` |
| AC-DIAG-07 | 功能主路径 / 版本新鲜度 | WHEN 查询 `latest(session_id)`，THE SYSTEM SHALL 返回最近诊断并附加 `is_draft`、`is_current_version`（草稿/正式当前定义 hash 与诊断时 hash 是否一致）、`has_new_messages`（当前消息数 > 诊断时 message_count） | `tests/test_diagnosis.py::test_latest_reports_version_and_new_message_freshness__AC_DIAG_07` |
| AC-DIAG-08 | 功能主路径（API） | WHEN 调用 `POST /api/sessions/{session_id}/diagnosis`，THE SYSTEM SHALL 返回 202 与 `{diagnosis, reused}`；`GET .../diagnosis/latest` SHALL 返回 `{diagnosis}`（无记录为 null）；`DiagnosisError` SHALL 映射为对应 HTTP 状态码 | `tests/test_diagnosis.py::test_diagnosis_router_status_and_latest__AC_DIAG_08` |
| AC-DIAG-09 | 功能主路径（web） | WHEN 用户在会话记录页点击「诊断」，THE SYSTEM SHALL 发起异步诊断并展示状态（已发起/执行中/诊断完成/诊断失败）；完成后可点击「查看诊断结果」在弹窗查看总体结论与逐轮 issues（类型/严重级/详情/证据/建议）；草稿或版本已更新、有新消息时 SHALL 显示对应提示 | `parlant-agent-web/src/components/DiagnosisPanel.test.tsx::starts diagnosis polls status and opens result__AC_DIAG_09` |
| AC-DIAG-10 | 功能主路径 / 边界条件（证据完整性） | WHEN 工具/检索输出包含多条 JSON 结果（如 tavily 5 条 / invoke_skill 嵌套列表），THE SYSTEM SHALL 结构化提取多条条目（title/content/date/source/url 等）而非仅截取前 1200 字符，并在超出预算时标记 `truncated=true`；检索器摘要 SHALL 包含命中内容片段；prompt 总长度上限 120000 并在结果标注 `prompt_truncated`；SOP 要求对标注 truncated 的证据不得仅凭可见片段断言信息不存在/编造 | `tests/test_diagnosis.py::test_summarize_observations_preserves_multi_items__AC_DIAG_10` |

| AC-DIAG-11 | 诊断准确性（定义/证据/误报） | WHEN 诊断包含旅程触发器指南与列表型工具输出，THE SYSTEM SHALL 在定义摘要中带上 `journeys[].triggers/priority/composition_mode` 与引擎约定说明、在证据中给出 `matched_guideline_details` 与 `journey_trigger_guidelines`，并保留工具列表项的全部标量字段（如 id/risk_level/expected_return）；SHALL 过滤把旅程触发器指南报成“未知/未在定义中”的误报，同时保留真正未知指南的提示 | `tests/test_diagnosis.py::test_definition_triggers_tool_fields_and_false_positive_filters__AC_DIAG_11` |
| AC-DIAG-12 | 诊断准确性（约束与归类） | WHEN 诊断模型输出 `PROMPT_OVERFLOW` 但证据 `prompt_max_chars < 60000` 且无截断，THE SYSTEM SHALL 过滤该误报；系统提示词 SHALL 始终追加引擎约定/证据约束（触发器指南识别、轮次计数不得夸大、prompt 阈值、知识缺口不归为指令违规、工具结果核对不依赖 variable_mappings） | `tests/test_diagnosis.py::test_definition_triggers_tool_fields_and_false_positive_filters__AC_DIAG_11` |
