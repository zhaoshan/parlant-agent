# 技能作用域：agent 级 / 系统级（系统级不允许 Agent 工具调用）

- **需求范围**：功能主路径 / 权限边界 / 兼容性 / 错误处理
- **规格来源**：2026-12-23 设计确认（会话诊断 SOP 作为系统级 skill，不暴露给 Agent 工具）
- **被测对象**：`parlant-agent-server/app/models/skill.py`、`repository/skill_repository.py`、`services/skills.py`、`routers/skills.py`、`parlant-agent-web/src/pages/Skills.tsx`

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-SCOPE-01 | 功能主路径 / 兼容性 | WHEN 通过 `import_zip` 或 `create_manual` 创建技能且未显式指定 `scope`，THE SYSTEM SHALL 以 `scope="agent"` 保存并在详情/列表中返回 `scope="agent"`（既有技能行为不变） | `tests/test_skill_scope.py::test_default_scope_is_agent__AC_SCOPE_01` |
| AC-SCOPE-02 | 功能主路径 | WHEN 创建/导入时指定 `scope="system"`，THE SYSTEM SHALL 保存并返回 `scope="system"`；`list(scope="system")` 只返回系统级技能，`list(scope="agent")` 只返回 Agent 级技能 | `tests/test_skill_scope.py::test_system_scope_stored_and_filterable__AC_SCOPE_02` |
| AC-SCOPE-03 | 权限边界 / 安全 | IF Agent 通过 `invoke_skill`（`SkillService.invoke`）调用 `scope="system"` 的技能，THEN THE SYSTEM SHALL 抛出 `SkillError(403, error_code=SKILL_NOT_AGENT_ACCESSIBLE)`；`scope="agent"` 的脚本型技能调用行为不受影响 | `tests/test_skill_scope.py::test_system_skill_not_callable_by_agent_tool__AC_SCOPE_03` |
| AC-SCOPE-04 | 错误处理 / 输入边界 | IF `scope` 取值不在 `agent|system` 中，THEN 创建/导入 SHALL 抛出 `SkillError(422)` | `tests/test_skill_scope.py::test_invalid_scope_rejected__AC_SCOPE_04` |
| AC-SCOPE-05 | 功能主路径 / 权限边界 | WHEN 平台内部调用 `get_system_skill_text(name)`，THE SYSTEM SHALL 仅对 `scope="system"` 的技能返回 SKILL.md 全文；对 agent 级技能或不存在技能返回 `None` | `tests/test_skill_scope.py::test_get_system_skill_text_only_system__AC_SCOPE_05` |
| AC-SCOPE-06 | 功能主路径（web） | WHEN 技能列表/详情展示 `scope="system"` 的技能，THE SYSTEM SHALL 显示「系统级」标记（详情中标注“不供 Agent 工具调用”） | `parlant-agent-web/src/pages/Skills.test.tsx::shows system scope badge__AC_SCOPE_06` |
