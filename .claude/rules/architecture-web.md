---
paths:
  - "parlant-agent-web/**"
---
# parlant-agent-web 架构与约束（统一前端，Vite+React19+TS+Tailwind v4）

## 目录结构（新增能力必须落位）
```
parlant-agent-web/src/
├── main.tsx          # 路由（平台级路由在 AppLayout 外，如 / 与 /console）
├── api/              # client.ts（唯一 fetch 封装）+ types.ts + agentDefinition.ts（契约类型）
├── store/            # zustand：app.ts（agents/currentAgent/currentUser/sidebar）、auth.ts、build.ts
├── components/       # 通用组件（Sidebar/AppLayout/Icons/TenantMenu/Dialogs/DiffList）
├── hooks/            # 复用 hooks
├── pages/            # 页面（Console/Simulate/Observability/Deploy/Skills/Home/...）
│   └── build/        # 构建工作台模块（Guidelines/Journey/TableModules/fields/...）
├── utils/            # 纯函数（agent/diff/definitionImport）
└── test/             # Vitest setup
```

## 分层与边界
- 所有后端请求走 `src/api/client.ts`（统一 BASE、Bearer token、401 静默刷新、错误 detail 提取）；页面禁止散落 `fetch('/api/...')`（EventSource/下载等已有 helper 除外）。
- 契约类型放 `src/api/types.ts`（会话/台账/技能/widget）与 `src/api/agentDefinition.ts`（agent-definition JSON）；与后端 schema 同步修改，保持向后兼容（字段可选）。
- 配置驱动页面：保存定义走 draft 槽（构建页加载 `?version=draft` 回落 published）；不绕过 server 直接调 runtime；`/api` 走同源代理。
- SSE 解析契约：`source/kind` 顶层、`data.message/chunks/status/participant`；每个页面（Simulate/Console/widget frame）解析必须兼容同一契约；EventSource/定时器必须在 effect cleanup 关闭。
- 平台级页面（人工坐席 `/console`）在 `AppLayout` 外、无当前 Agent 上下文；AgentStudio 页面在 `AppLayout` 内并可折叠侧栏（`store/app.ts` 持久化）。刷新必须保持当前 Agent（`agentsLoaded` 原子恢复，勿在列表未返回时跳 `/`）。
- 样式：语义 CSS 变量（`--bg/--surface/--line/--ink/--ink-2/--muted/--primary...`）；字号统一档位 11/12/13/14/15/16px（`text-[Npx]`），控件高度 h-7~h-9 约定；禁止重新引入未加载字体声明/裸 hex 色（尽量用 token，状态色除外）。
- 表单/列表：长文本用 `min-w-0 flex-1 truncate`，状态/徽标 `flex-none whitespace-nowrap`（防止挤压换行）；hover-only 操作需可键盘/触屏可达。

## 契约与兼容
- SPA 路由新增页面需同步 `main.tsx` 与侧栏/首页入口；生产部署需 history fallback（刷新 /obs、/console 不能 404）。
- query 传中文用 `URLSearchParams`/`encodeURIComponent`；时间统一按本地展示 UTC 数据；空/加载/错误态必须实现。
- Widget 静态资源位于 `public/widget/`（loader.js/frame.html/demo.html），嵌入代码 `WIDGET_PUBLIC_BASE_URL` 指向 web 公网域；改动 frame.html 需同步 widget 消息去重/人工徽标/转接卡。
- 删除/危险操作需确认对话框；消息发送使用乐观更新 + pending 认领去重（SSE 先到/后到均不双显）。

## 禁止规则
- 禁止直连 runtime/写死 `localhost:8081`；禁止在组件中保存密钥/凭据。
- 禁止 `dangerouslySetInnerHTML` / 直接 `innerHTML` 写不可信内容 / `eval`。
- 禁止 `any` 滥用、未清理的 EventSource/setInterval/异步 setState 泄漏、无 try/catch 的 localStorage。
- 禁止新增页面/组件不带类型定义、测试（见 testing.md）；禁止破坏现有路由刷新/深链（`/obs?trace=&session=&source=`、`/build`、`/console`）。
- 大改动后必须执行 `cd parlant-agent-web && ./node_modules/.bin/tsc -b --pretty false && npm run build`。
