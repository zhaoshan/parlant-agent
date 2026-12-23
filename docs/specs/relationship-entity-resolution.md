# 定义层 Relationship 实体解析（runtime loader）

- **需求范围**：功能主路径 / 兼容性 / 错误处理（引用非法、remote 工具）
- **规格来源**：Parlant v3.3.1 源码 `core/relationships.py`（RelationshipEntityKind = GUIDELINE/TAG_ALL/TAG_ANY/TOOL；Observation 是 Guideline 同命名空间）与本项目 `builder.py`
- **被测对象**：`parlant-agent-runtime/app/core/builder.py::_resolve_relationship_entity`

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-REL-01 | 功能主路径 / 兼容性 | WHEN 引用为指南/观察 id，THE SYSTEM SHALL 解析为 `GUIDELINE` 实体（id 加实例后缀）；WHEN 引用为旅程 id，SHALL 解析为 `TAG_ALL` 旅程标签（`_Tag.for_journey_id`） | `parlant-agent-runtime/tests/test_relationship_entity.py::test_guideline_observation_journey_entities__AC_REL_01` |
| AC-REL-02 | 功能主路径 | WHEN 引用为内置工具名或已注册的 remote 自定义工具（经 `resolve_tool` 解析），THE SYSTEM SHALL 解析为 `TOOL` 实体（`ToolId` 与 `_tool_ref_to_id` 一致） | `parlant-agent-runtime/tests/test_relationship_entity.py::test_tool_entities_builtin_and_remote__AC_REL_02` |
| AC-REL-03 | 错误处理 / 边界条件 | IF 引用为空或不是任何已定义实体，THEN THE SYSTEM SHALL 返回 `None`（loader 跳过该关系并告警，不抛异常） | `parlant-agent-runtime/tests/test_relationship_entity.py::test_unknown_ref_returns_none__AC_REL_03` |
