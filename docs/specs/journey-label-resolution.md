# 旅程 index → 节点名称解析（存量能力补规格）

- **需求范围**：功能主路径 / 边界条件 / 兼容性（复刻 SDK 投影 BFS 序号）
- **规格来源**：`docs/06-dev-process/05-观测插桩去hack化改造.md`；`parlant-agent-runtime/app/utils/journey_labels.py`
- **被测对象**：`journey_labels(journey)`、`JourneyLabelResolver.labels(journey_key, definition)`
- **说明**：追溯验收标准（characterization spec）。index 是 Parlant 投影指南 `journey_node.index` 的 BFS 序号（root=1，entry=2，之后按出边顺序 BFS）。

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-JLABEL-01 | 功能主路径 / 兼容性 | WHEN 对旅程定义执行 `journey_labels`，THE SYSTEM SHALL 从虚拟根 `__root__` 出发按出边顺序 BFS 分配 index（root=1、entry_node=2、其后按 `states[].transitions` 顺序），返回 `{str(index): 名称}` | `tests/test_journey_labels.py::test_bfs_index_and_order__AC_JLABEL_01` |
| AC-JLABEL-02 | 功能主路径 / 边界条件 | WHEN 节点有 `title` 时标签优先取 `title`（strip 空白）；无 `title` 时回退 `description`；两者皆空时 SHALL 回退为 `node{index}`（虚拟根节点同样为 `node1`） | `tests/test_journey_labels.py::test_label_precedence_and_fallback__AC_JLABEL_02` |
| AC-JLABEL-03 | 边界条件 | WHEN 标签长度超过 12 个字符，THE SYSTEM SHALL 截断为前 11 字符 + `…`；长度恰好 12 时 SHALL 原样保留 | `tests/test_journey_labels.py::test_label_truncation_at_12__AC_JLABEL_03` |
| AC-JLABEL-04 | 边界条件 / 防环 | WHILE 旅程存在自环或同一 (边, 目标) 重复边，或存在不可达状态，THE SYSTEM SHALL 跳过已访问 (边缘, 目标) 组合、每个节点只分配一次 index，且不可达状态不产生标签 | `tests/test_journey_labels.py::test_cycles_duplicate_edges_and_unreachable_states__AC_JLABEL_04` |
| AC-JLABEL-05 | 功能主路径 / 兼容性 | WHEN 用带实例后缀的引擎旅程 id（如 `jny_abc@draft`）调用 `JourneyLabelResolver.labels`，THE SYSTEM SHALL 剥掉 `@` 后缀匹配定义层旅程并返回其 index→名称映射；旅程不存在或定义为空时 SHALL 返回 `{}` | `tests/test_journey_labels.py::test_resolver_suffix_and_missing__AC_JLABEL_05` |
