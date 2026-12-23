# Agent 定义静态审计（Agent 构建页「配置审计」）

- **需求范围**：功能主路径 / 错误处理 / 配置一致性 / 管理台可操作
- **规格来源**：2026-12-23 设计确认（静态审计落点在 Agent 构建页；确定性规则无 LLM）
- **被测对象**：`parlant-agent-server/app/services/definition_audit.py`、`routers/agents.py::audit_agent`、`parlant-agent-web/src/components/AuditResultModal.tsx`、`pages/Build.tsx`

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-AUDIT-01 | 功能主路径 | WHEN 一份配置自洽的定义（指南/旅程/工具/检索器/关系引用均完整、id 唯一）被审计，THE SYSTEM SHALL 返回 `ok=true`、`summary.errors=0` 且 `issues` 为空 | `tests/test_definition_audit.py::test_clean_definition_passes__AC_AUDIT_01` |
| AC-AUDIT-02 | 错误处理 / 输入边界 | IF 存在重复的 guideline/journey/state/tool/retriever/canned/variable/glossary 标识，或指南引用了未定义的 tool/retriever/journey/canned_response，THEN 审计 SHALL 给出对应 error/warning issue（含 `code/severity/path/message`），`ok=false`（存在 error 时） | `tests/test_definition_audit.py::test_duplicates_and_unknown_references__AC_AUDIT_02` |
| AC-AUDIT-03 | 功能主路径 / 错误处理（旅程） | WHEN 旅程存在 entry_node 缺失或不存在、transition 目标不存在、fork 无出边、tool 状态无工具、状态引用未知工具/检索器、不可达状态，THE SYSTEM SHALL 逐项给出对应 issue（不可达/缺出边为 warning，结构缺失为 error） | `tests/test_definition_audit.py::test_journey_structure_checks__AC_AUDIT_03` |
| AC-AUDIT-04 | 功能主路径 / 边界条件（其余配置） | WHEN 存在空条件/空动作/重复条件指南、检索器缺 endpoint/dataset_ids/api_key、global=true 又被绑定、变量未知工具/freshness 无工具、relationship kind 非法或实体未知（合法实体＝guideline / observation / journey / tool 定义），THE SYSTEM SHALL 给出对应 issue | `tests/test_definition_audit.py::test_guideline_retriever_variable_relationship_checks__AC_AUDIT_04` |
| AC-AUDIT-05 | 功能主路径 / 兼容性（API） | WHEN 调用 `POST /api/agents/{id}/audit` 并传入 `definition`，THE SYSTEM SHALL 审计该传入定义并返回审计结果；未传定义时 SHALL 依次读取指定版本→草稿→已发布定义；技能不存在时返回 404 | `tests/test_definition_audit.py::test_audit_endpoint_uses_body_or_stored_definition__AC_AUDIT_05` |
| AC-AUDIT-06 | 功能主路径（web） | WHEN 打开审计结果弹窗，THE SYSTEM SHALL 显示错误/警告/提示计数并按严重级排序展示每条 issue 的 code、message、path 与建议；无 issue 时显示通过提示 | `parlant-agent-web/src/components/AuditResultModal.test.tsx::renders issues sorted with summary and suggestions__AC_AUDIT_06` |
