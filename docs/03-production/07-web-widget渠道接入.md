# Web Widget 渠道接入（阶段5 §5.8 第一步）

> 2026-12-01 落地。业务方在站点挂一段 `<script>`，访客即可与指定 Agent 对话。
> 渠道命名 `web_widget`（与 `user_sessions.source` 对齐，观测/会话列表可按渠道筛选）。

## 一、业务方接入指南

### 1. 创建部署实例

管理台「渠道部署」（/deploy）→ 新建 web widget 部署：

| 配置项 | 说明 |
|---|---|
| 名称 | 如"官网客服"/"App 内嵌版"（一个 Agent 可建多个实例，各自独立 key） |
| 域名白名单 | 每行一个，支持 `*.example.com` 通配与 `localhost`；**留空=不限制（生产强烈建议配置）** |
| 外观 | 主色 / 面板标题 / 副标题 / 欢迎语 / 气泡位置（左下/右下） |

### 2. 嵌入代码

```html
<script src="https://{server}/widget/loader.js"
        data-key="pk_xxxxxxxxxxxx"
        data-user-id="USER_ID"
        data-user-name="USER_NAME" async></script>
```

- `data-user-id`（必填语义）：业务方登录用户标识，**即会话的 customer_id**——建议由业务方后端渲染进页面（可信）；纯前端写死则任何人可冒用该身份看历史会话，风险自负
- 不传 `data-user-id` 时自动生成匿名 id（localStorage 持久，刷新不换身份）
- 动态传值（如登录后才有 userId）：脚本加载前设 `window.ParlantWidgetConfig = { key, userId, userName }`
- 宿主页有 CSP 时需放行：`script-src {server}`、`frame-src {server}`、`connect-src {server}`（loader 的 init fetch）

### 3. 访客体验

右下气泡 → 点开聊天面板（iframe）→ 流式对话；刷新页面**会话自动恢复**（历史消息渲染 + SSE 断点续传）；说"转人工"后人工坐席在坐席台（/console）接管，回复实时出现在面板（带"人工客服"徽标），交还 AI 后恢复自动回复。

## 二、架构

```
宿主页（业务方站点）
  └─ <script src="{web公网域}/widget/loader.js" data-key="pk_xxx">
       │ ① fetch POST {web公网域}/api/widget/init  ← 唯一跨域调用（text/plain 免 preflight）
       │ ② 注入气泡 + iframe（凭证经 URL hash 传入，不进访问日志/Referer）
       ▼
parlant-agent-web（公网唯一开放域名；静态资源在 public/widget/）
  ├─ /widget/loader.js / frame.html / demo.html   静态资源（vite 原样拷贝，无构建）
  └─ /api/*  反向代理 → parlant-agent-server（管理台本就依赖此代理）
       ├─ /api/widget/*   公开 API（authz 白名单；key + widget_token 自鉴权）
       │    └─ SessionService 全链路复用：建会话/台账/消息落库/SSE 旁路/人工转交
       └─ /api/agents/{id}/widgets/*   管理 CRUD（AGENT_BUILD）
```

**托管在 web 是部署约束决定**：公网只开放 parlant-agent-web 一个域名（server 仅内网），
业务方必须从 web 域引用 loader.js。同源零 CORS 的优势**不受影响**——web 域的 `/api`
本就反代到 server（管理台依赖），iframe 内聊天流量（发消息/SSE/历史）经 web 域与
frame 同源；跨域只剩 loader 的 init 一次。
**部署要求**：web 公网域必须将 `/api/*` 反代到 parlant-agent-server（与 dev 的 vite proxy 同构）。

| API | 鉴权 | 说明 |
|---|---|---|
| `POST /api/widget/init`（经 web 域代理） | key + **Origin↔域名白名单** | 建/复用会话；返回 session_id + widget_token + 外观 |
| `POST /api/widget/sessions/{id}/events?key=&token=` | key + token + 归属 | 访客发消息（服务端固定组装 source=customer，访客无法伪造 human_agent） |
| `GET .../events?key=&token=&min_offset=` | 同上 | SSE 透传（EventSource 无法带 header，凭证走 query） |
| `GET .../messages?key=&token=` | 同上 | 历史消息（恢复渲染；min_offset = max(event_offset)+1） |

## 三、安全模型（三层及各自边界）

| 层 | 防什么 | **不防什么** |
|---|---|---|
| public_key（pk_） | 无 key 不可接入 | key 公开是设计使然（同 Intercom publishable key），防不了"抄 key" |
| 域名白名单（Origin 头硬校验） | 别的**网站**盗挂你的 key（浏览器场景：Origin 由浏览器强制附带，页面 JS 不可伪造） | curl/服务端脚本可伪造 Origin——**接受此边界**，缓解=可随时停用/删除实例止损，速率限制列后续项 |
| widget_token（HMAC-SHA256(deployment.secret, session_id)[:32]） | "key 公开 + session_id 泄露"组合下的会话越权读写/冒领（无状态、重启不失效、多 pod 安全；恢复会话必须出示原 token） | — |

其它：init 失败统一 403 同文案（不区分 key 错/域名错，减小探测面）；`/widget/frame` 响应不得带 X-Frame-Options/frame-ancestors（生产网关若加需豁免该路径）；message 上限 4000 字符。

## 四、数据与配置

- **Mongo `widget_deployments`**：deployment_id / public_key（唯一索引）/ secret（HMAC 密钥，永不出接口）/ agent_id / name / allowed_domains / appearance / enabled
- **MySQL `user_sessions`**：新增 `deployment_id` 列（会话归属校验 + 渠道筛选）；source=`web_widget`
- **server `.env`**：`WIDGET_PUBLIC_BASE_URL`（嵌入代码里的**web 公网基址**，dev 默认 `http://localhost:5173`，生产配 web 对外域名）
- **widget 静态资源**：`parlant-agent-web/public/widget/`（loader.js / frame.html / demo.html——零依赖 vanilla 单文件，vite 原样拷贝；API 契约见 server `app/routers/widget.py`）
- widget CORS：`app/middleware/widget_cors.py` 只作用于 `/api/widget/`（固定 `ACAO:*`、无 credentials），**必须注册在全局 CORSMiddleware 之后**（最外层——Starlette 对未知 Origin 的 preflight 直接 400 短路，内层方案无效）

## 五、本地验证

1. server/runtime/web 启动；某 Agent 已发布
2. /deploy 新建实例（白名单含 `localhost`）→ 复制 key
3. 开 `http://localhost:5173/widget/demo.html?key=pk_xxx&user=cus_002`（vite 直接托管 public/）
4. 气泡 → 对话 → 刷新恢复 → 台账 `source=web_widget` → 说"转人工" → /console 接管闭环
5. **真实跨源验证**：`python3 -m http.server 8901 -d parlant-agent-web/public/widget` 后开
   `http://localhost:8901/demo.html?key=pk_xxx`（demo 与 API 不同源，loader 从 5173 引用——
   需把 demo.html 里 loader 的 src 改为 `http://localhost:5173/widget/loader.js`）→
   白名单含 localhost 正常；改为其它域 → init 403、气泡不出现

## 六、边界与后续项

| 项 | 归属 |
|---|---|
| 版本 × 渠道部署矩阵（agent_deployments / `{agent_id}@{version}` 实例化 / 快速回滚） | 阶段5 后续；当前 widget 会话绑定当前 published |
| 速率限制 / 配额 / 风控 | 后续（Origin 伪造边界的配套缓解） |
| 钉钉 / 飞书机器人渠道 | 阶段5 后续（渠道适配层经 server 转发，见 06 号文） |
| 附件/图片、markdown 富渲染、满意度评价、移动端专项 | 按需 |
| user_id 撞名（widget 用户与管理台手工客户同 id 视为同一人） | 文档约定；如需隔离可加 `w:` 前缀 |
