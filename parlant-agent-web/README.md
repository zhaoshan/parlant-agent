# parlant-agent-web

**统一前端（AgentStudio）**：Agent 选择首页 + 浅色侧栏工作台 + 独立坐席台。

## 页面

- `/`：Agent 首页（选择/搜索/创建；无侧栏）
- `/build`、`/build/versions`：Agent 构建 11 模块（指南/旅程/变量/术语/话术/工具/检索器/关系/观察/基础信息/边界等）、版本历史与差异对比
- `/skills`：技能市场（列表/详情/预检/试运行/契约/证据融合配置/导入）
- `/deploy`：渠道部署（Web Widget 部署实例与嵌入代码）
- `/simulate`：模拟对话（会话边栏 + 新对话变量覆盖 + SSE 流式）
- `/auto-sim`：自动仿真（客户模拟器脚本/执行记录/逐轮回放）
- `/obs`：追踪与观测（会话列表 + 按轮详情 + 诊断 + Langfuse 链路/artifact）
- `/settings`：系统设置（Agent 配置/平台配置/删除）
- `/console`：人工坐席台（平台级，无 Agent 侧栏；队列/认领/回复/交还）

## 启动

```bash
npm install
npm run dev        # http://localhost:5173，/api 代理到 server :8081
npm test           # vitest run
npm run build      # tsc -b && vite build
npm run lint       # oxlint
```

静态 widget 资源位于 `public/widget/`（`loader.js` / `frame.html` / `demo.html`），由 web 公网域托管。

## 技术栈与结构

Vite + React 19 + TypeScript + Tailwind v4 + zustand + react-router v7。

```
src/
├── main.tsx / App.tsx      # 路由入口（/console 在 AppLayout 外）
├── components/             # Sidebar / AppLayout / AuthBootstrap / Dialogs / InfoTip 等
├── hooks/                  # useTenant / useResizableWidth 等
├── store/                  # zustand：app / auth / build
├── api/                    # client.ts（唯一 fetch 封装）+ types.ts + agentDefinition.ts
├── pages/                  # Home/Build/Simulate/AutoSim/Observability/Skills/Deploy/Settings/Console/Versions
│   └── build/              # 各上下文组件编辑页与 fields
└── utils/                  # agent / diff / definitionImport
```

## 约定

- 所有请求走 `src/api/client.ts`（Bearer、401 静默刷新、统一错误提取）；禁止直连 runtime 或硬编码 host。
- 样式使用语义 CSS 变量；一级主导航 240px、二级栏统一 300px 且可拖动（220~480px 持久化）；使用 `InfoTip` 浮层展示长说明。
- SSE 解析契约：`source/kind` 顶层、`data.message/chunks/status`；EventSource/定时器必须在 effect cleanup 清理。
- 新功能/缺陷修复同步补 `*.test.tsx` 与 `AC-` 引用（见 `.claude/rules/testing.md`）。
