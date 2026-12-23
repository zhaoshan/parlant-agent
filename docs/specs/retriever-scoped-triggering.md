# 检索器作用域触发：Guideline / Journey State 绑定（存量能力补规格）

- **需求范围**：功能主路径 / 并发去重 / 边界条件 / 错误处理 / 多副本安全（无进程内注册残留）
- **规格来源**：`docs/02-concepts/06-检索器Retrievers.md`「本项目实现」；`parlant-agent-runtime/app/extensions/retrieval.py`
- **被测对象**：`_active_global_retrievers`、`_scoped_retrievers`、`_base_id`、`_last_customer_query`
- **说明**：追溯验收标准（characterization spec）。触发判定对齐 SDK `Guideline/JourneyState.attach_retriever` 的语义，但由中心化 hook 计算（热加载/卸载无残留）。

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-RETR-01 | 功能主路径 / 边界条件 | WHEN 检索器 `global=true` 且 `status=active` 且 endpoint/dataset_ids/api_key 齐全，THE SYSTEM SHALL 由 `_active_global_retrievers` 返回；缺少任一配置项或 `status!=active` 时 SHALL 不包含在返回结果中 | `tests/test_retrieval_scoped.py::test_active_global_retrievers_filters_unconfigured__AC_RETR_01` |
| AC-RETR-02 | 功能主路径 / 兼容性 | WHEN 命中的普通指南（含 `observations`）在定义中绑定了 `retrievers`，THE SYSTEM SHALL 返回这些非 global 检索器，trigger 为 `guideline:<定义层指南 id>`；命中指南 id 带 `@draft` 等实例后缀时 SHALL 先剥后缀再匹配 | `tests/test_retrieval_scoped.py::test_guideline_scoped_trigger_and_suffix_norm__AC_RETR_02` |
| AC-RETR-03 | 功能主路径 / 兼容性 | WHEN 命中的是旅程状态节点指南（metadata 含 `journey_node`，id 形如 `journey_node:<state_id>[:<edge_id>]`），THE SYSTEM SHALL 返回该状态 `retrievers` 绑定的非 global 检索器，trigger 为 `journey_state:<定义层状态 id>` | `tests/test_retrieval_scoped.py::test_journey_state_scoped_trigger__AC_RETR_03` |
| AC-RETR-04 | 并发 / 幂等（去重） | WHILE 同一轮多个命中指南/状态引用同一个非 global 检索器，THE SYSTEM SHALL 只返回该检索器一次（按 id 去重，保留首个命中的 trigger） | `tests/test_retrieval_scoped.py::test_scoped_dedupes_same_retriever__AC_RETR_04` |
| AC-RETR-05 | 并发 / 兼容性（不重复触发） | IF 检索器为 `global=true`（已由每轮自动路径执行），THEN `_scoped_retrievers` SHALL 不返回它，即使被指南/状态绑定也绝不重复触发 | `tests/test_retrieval_scoped.py::test_global_retriever_excluded_from_scoped__AC_RETR_05` |
| AC-RETR-06 | 错误处理 / 边界条件 | IF agent 定义不存在、或无任何指南/状态绑定、或绑定引用了不存在的检索器 id，THEN `_scoped_retrievers` SHALL 返回空列表且不抛异常；配置不齐全或已停用的检索器 SHALL 被忽略 | `tests/test_retrieval_scoped.py::test_scoped_no_definition_or_invalid_bindings__AC_RETR_06` |
| AC-RETR-07 | 输入边界 | WHEN 取本轮客户消息作为检索 query，THE SYSTEM SHALL 去除首尾空白；消息缺失时 SHALL 返回空串（后续由 `retrieve` 的 `min_query_length` 判定跳过） | `tests/test_retrieval_scoped.py::test_last_customer_query_trim_and_missing__AC_RETR_07` |
| AC-RETR-08 | 功能主路径 | WHEN 指南 id / 状态节点 id 带 `@draft` 或版本后缀，`_base_id` SHALL 返回 `@` 之前部分；无后缀时原样返回 | `tests/test_retrieval_scoped.py::test_base_id_strips_instance_suffix__AC_RETR_08` |
