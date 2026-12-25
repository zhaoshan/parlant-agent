# 界面一致性优化规格（参考会话窗 / 编排界面风格）

> 2026-12-25。范围：parlant-agent-web 视觉/布局一致性优化；不改变菜单、路由、页面核心内容与业务流程。

## 设计约定

- 参考「会话窗风格」「编排界面风格」：
  - 两栏左侧导航使用不同色阶 + 纵向轻渐变：主导航（Sidebar）`nav-primary-bg`（冷灰蓝渐变），
    二级栏（构建模块 / 模拟对话会话 / 自动仿真脚本 / 观测会话 / 坐席队列）`rail-secondary-bg`（近白渐变）；
    主内容区使用白色 `var(--surface)`；各栏位以细分割线 `var(--line)` 区分。
  - 一级主菜单栏宽度 `240px`，菜单项单行不换行（图标 + 省略号截断，参考编排界面风格）；二级栏宽度统一 `300px`。
  - 追踪与观测页两栏（会话列表 / 按轮次对话）各自独立纵向滚动，页面本身不整体滚动。
  - 选中项使用浅紫主色弱底 + 主色描边；会话气泡统一：客户消息浅紫底，Agent 消息浅灰底，人工消息 warning 色。
  - 主内容保持左对齐、限制阅读宽度，右侧留白；减少内容卡片嵌套，用分割线与标题形成层级。
- 涉及页面：Sidebar、Simulate、Console、Observability、AutoSim、Build、Deploy、Skills、Versions。

## 验收标准（EARS）

- **AC-UI-01** WHEN 用户在「追踪与观测」页面查看一个多轮会话，THE SYSTEM SHALL 在白色对话面板中按轮平铺展示
  （不再每轮套独立卡片），提供「轮次窗口」上一轮/下一轮定位、全部展开/收起与单轮折叠/展开；
  折叠某轮后仅隐藏该轮消息，其他轮保持可见；会话列表与对话详情两栏独立滚动（页面不整体滚动）。
- **AC-UI-02** WHEN 用户在「自动仿真」页面查看脚本详情/新建脚本/编辑脚本，THE SYSTEM SHALL 在白色主内容区
  左对齐平铺展示（右侧留白），不套独立卡片；脚本详情编辑表单可正常回填并保存。

## AC → 测试映射

| AC | 测试 |
|---|---|
| AC-UI-01 | `parlant-agent-web/src/pages/Observability.test.tsx` |
| AC-UI-02 | `parlant-agent-web/src/pages/AutoSim.test.tsx::edits a script from the flat detail view__AC_SIM_09__AC_UI_02` |

- **AC-UI-03** WHEN 用户查看左侧一级菜单，THE SYSTEM SHALL 显示「Agent构建」（无空格），菜单项保持单行不换行。

| AC | 测试 |
|---|---|
| AC-UI-03 | `parlant-agent-web/src/components/Sidebar.test.tsx` |

- **AC-UI-04** WHEN 用户拖动（或键盘调整）Agent 构建 / 模拟对话 / 自动仿真 / 追踪与观测页面的二级栏分隔线，THE SYSTEM SHALL 实时调整二级栏宽度并限制在 220~480px，持久化到 localStorage；双击恢复默认 300px。

| AC | 测试 |
|---|---|
| AC-UI-04 | `parlant-agent-web/src/components/RailResizeHandle.test.tsx` |

- **AC-UI-05** WHEN 用户在 Agent 构建的旅程节点编辑/基础信息编辑中查看长说明字段，THE SYSTEM SHALL 在字段标题右侧展示「?」提示入口，
  悬停/聚焦显示说明浮层而不是占用表单正文；节点基础信息、绑定与上下文、状态转移使用带浅灰背景的卡片分区。

| AC | 测试 |
|---|---|
| AC-UI-05 | `parlant-agent-web/src/pages/build/fields.test.tsx` |
