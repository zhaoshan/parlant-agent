# 14. runtime 多 pod / HA 方案评估与设计

> 更新：2026-12-26（在 2026-12-25 现状评估基础上收敛设计决策）。
> 范围：`plan/阶段5` §5.7——pod 注册/发布、健康巡检、负载均衡/故障转移、Redis Streams 队列、闲置实例 LRU；含 server 多副本。
> 结论：当前实现只具备“共享会话存储”基础，不能直接开多 pod。目标方案采用 **Redis（协调/队列/租约）+ 版本化按需加载 + 共享草稿/发布评估缓存 + 会话级串行处理 + Service DNS 负载均衡**；**主流程 server 不需要感知具体 runtime pod**，先补正确性前置，再做数据面与可选控制面。

---

## 1. 现状评估

### 1.1 已具备的基础

| 能力 | 现状 | 位置 |
|---|---|---|
| 会话/客户/变量值共享存储 | `p.Server(session_store=customer_store=variable_store=store_uri)`，store URI 缺省复用 `MONGO_URI` | `runtime/app/main.py` |
| 实例后缀隔离 | `@draft`（及未来 `@version`）后缀隔离子实体 id；旅程/状态显式 id | `runtime/app/core/helpers.py`、`core/builder.py` |
| 加载/卸载接口 | `/internal/agents/{id}/load|unload` 幂等；`X-Internal-Token` 鉴权 | `runtime/app/routers/engine_control.py` |
| SSE 基础 | runtime SSE 经 `PollingSessionListener` 轮询共享 `SessionStore`；web/server 支持 `min_offset` | Parlant `core/sessions.py`、server `routers/sessions.py` |
| 消息幂等基础 | MySQL `session_messages` 按 `(session_id, message_id)` upsert；`request_id` 前端生成 | server `repository/session_message_repository.py` |
| 实例按需加载基础 | server `_ensure_published_instance` / `_ensure_draft_instance` | server `services/sessions.py` |
| 观测基础 | Langfuse OTLP、结构化日志、trace artifact、tool/retriever spans | runtime `extensions/observability/`、`patches/` |

### 1.2 多 pod 阻塞项（必须先修）

1. **共享 `ContextVariableStore` 被加载器删重建**：`core/loader.py` 每次 load 先 `unloader.delete_entities()`，`core/unloader.py` 删除 `ContextVariableStore` 变量并级联删客户值；`core/builder.py` 用随机变量 id。多 pod 下加载互相删变量/值，变量 id 不一致导致覆盖与刷新失效。
2. **会话并发与事件 offset 非跨进程安全**：Parlant `SessionDocumentStore` 锁是进程内锁；`create_event()` 采用“最大 offset + 1 → insert”，多 pod 可重复/乱序；`BackgroundTaskService.restart` 只取消本进程任务；多 pod 会并发跑同一会话并覆盖 `agent_states`。
3. **评估状态与缓存是进程/本地文件级**：`eval_status._ENTRIES` 在内存且未知实例返回 `ready=True`；`_CachedEvaluator` 用本地 `evaluation_cache.json`，`EvaluationStore` transient；每 pod 重复评估；load 成功 ≠ 评估完成。
4. **runtime 启动与降级不适合生产多 pod**：每 pod 启动拉全量 published 串行加载；server 不可达会降级加载本地示例定义；`/internal/agents` 无 version/hash 信息。
5. **健康检查不是就绪检查**：runtime `/health`、`/internal/health` 为静态 ok，不检查 Mongo/Qdrant/模型/评估/加载；server `/health` 是聚合探活但只探一个 runtime；无 pod 标识、心跳、TTL、摘除。
6. **进程内正确性状态**：`journey_node_counter._counters` 在内存；server `_pending_requests`、`_draft_loaded`、`_draft_sessions`、诊断/仿真 `_tasks` 均在进程内；多 server 副本/重启会丢关联、草稿管理错误、启动时误把其它副本的任务置 failed。
7. **发布只推单 runtime**：`AgentDefinitionService.publish/rollback/unload` 只调一个 `RuntimeClient`；`RuntimeClient` 单 `RUNTIME_BASE_URL`，无 pod 池、重试、SSE 跨 pod 重连。
8. **当前 published 实例是裸 `agent_id`**：不支持多版本并存；后续需要 `{agent_id}@{version}`。
9. **remote 工具全局同名覆盖**：`http_tools._REMOTE_TOOLS` 以 `t.id` 为全局 key 后加载覆盖（`http_tools.py:73`）；`{agent_id}@1.0.1` 与 `@1.0.2` 同 pod 共存时，后加载会替换前者的 URL/headers/variable_mappings，多版本工具配置串扰。

---

## 2. 已确认设计决策

### 2.1 Redis 定位与边界

**引入 Redis**（本地已有实例；连接串通过 `.env` 的 `REDIS_URL` 配置，不写死、不入库、不打印密码）。

| 用途 | 数据 |
|---|---|
| 协调/正确性 | session 锁/租约、`request_id` 幂等、会话唤醒标记、`journey_node_counter`、LRU 活跃会话租约、发布锁；可选：pod 注册/心跳（仅增强运维/特殊控制面）。**处理游标事实源在 Mongo，Redis 中的 cursor 仅作加速**；无 fan-out 方案不需要 `desired_version/ack`（以 Mongo published 指针为准） |
| 通知/队列 | Redis Streams（会话唤醒/任务）、Pub/Sub（缓存/版本变更通知，仅提示，不做唯一事实） |
| 热点加速 | 评估状态聚合、平台配置缓存（可选） |
| **不放 Redis** | 会话/事件/客户/变量值等持久业务数据仍在 Mongo；单轮 EngineContext/tool_events/LLM 临时状态留在当前 pod，不序列化到 Redis |

约束：

- Redis 不可用时不能无锁并发处理；建议新会话处理请求 fail-closed（503）或只读降级；
- Redis 开启持久化/监控；锁、租约、幂等 key 都必须带 TTL；
- 业务数据以 Mongo/MySQL 为准，Redis 重建后可从持久存储恢复协调状态。
- 替代思路（仅记录，不改变首期选型）：Mongo 本身已是硬依赖且是事实源，也可用 Mongo 条件更新做租约 + change stream 做唤醒，减少一个组件；代价是延迟/实现量/连接占用，首期仍采用 Redis 方案。

建议 key 命名：`parlant:lock:session:{session_id}`、`parlant:session:pending:{session_id}`、`parlant:session:cursor:{session_id}`（仅加速副本；权威游标在 Mongo）、`parlant:idem:{session_id}:{request_id}`、`parlant:counter:{agent_id}:{session_id}`；可选运维 key：`parlant:runtime:pod:{pod_id}`。

### 2.2 版本化实例与发布指针

**一个 published 指针 + 可有多个运行中版本实例**：

```
Mongo: agent published pointer -> 1.0.2
pod 本地内存:
  {agent_id}@1.0.1  ← 旧会话继续使用
  {agent_id}@1.0.2  ← 新会话默认使用
  {agent_id}@draft  ← 草稿试跑
```

- 发布不再要求全量 fan-out；只需：
  1. 获取按 `agent_id` 的发布锁（Redis `SET NX PX` / 过期释放 + token）；
  2. 通过 Service DNS 将版本准备请求路由到任意健康 pod，调用 `POST /internal/agents/{id}@{version}/load` 并带 **`wait_eval=true`**：在**同一 pod 内同步等待**旅程评估（不通过 LB 轮询 `/eval-status`，以免打到未加载实例的 pod 返回误判 `ready=True`）；评估全部 completed 才上传/合并共享缓存；任一路程 failed/blocked 返回原因、不切指针；
  3. 原子更新 Mongo `published` 指针（条件更新：当前值等于读取时的 published 才切换；旧版本 archived）；**不引入发布作业表/异步发布队列**；
  4. 释放锁。可按需异步通知/后台预热热点版本（失败不影响发布正确性）。
- 任意 pod 收到会话请求时，按会话绑定的 `agent_instance_id = {agent_id}@{version}` 检查本地实例；没有则从 server 拉取该版本定义（+ 共享评估缓存）**按需加载**，同 pod 同版本做 single-flight 防重复加载。
- 新会话解析当前 published 指针；已有会话绑定创建时版本，不随指针变化自动切换。
- 回滚/切换版本 = 改 published 指针；新会话走目标版本，旧版本会话继续完成；无活跃会话的旧版本可被 LRU 卸载。
- 版本定义被活跃会话引用的不能物理删除。
- **旧裸 `agent_id` 会话（已确认）**：新会话全部基于 `{agent_id}@{version}`；不做旧裸会话逐条迁移、不保证旧会话继续问答；历史消息保留可查。旧会话若被重新发起问答，按当前 published 版本重新加载并评估（命中共享缓存则复用），或提示重新开启新会话。
- **变量按版本隔离（已确认）**：变量定义/值按 `{agent_id}@{version}`（及 `@draft`）隔离，变量 id 带实例作用域/确定性映射；同名变量在不同版本之间**默认不继承**，避免 v1 客户值被 v2 新 schema 误读；如未来确需跨版本继承，显式做迁移/复制规则。**变量事实源是共享 Mongo `ContextVariableStore`（非 Redis）**；结合 §1.2 的确定性变量 id / 定义值解耦一起做，卸载版本不得删除其他版本变量值；发布后客户状态清零是已接受的业务代价（如需保留可后续做同名同类型复制）。
- **确定性 id/命名空间不仅覆盖变量**：Guideline id 目前由 SDK 随机生成，`applied_guideline_ids` 跨 pod/重载会失配（已应用指南记忆丢失/重复应用）；Phase 0 将 Guideline 一并做确定性 id（按实例作用域）。remote 工具按实例命名空间/实例级 ToolEntry 隔离（`{tool_id}` 不再全局同名覆盖），并补两版本同 pod 隔离测试。
- 发布锁（普通 `SET NX PX` + 短 TTL 续期兜底即可，无需长租约/作业化）+ Mongo 条件指针更新防并发重复发布；同一 Agent 同时只允许一个发布操作（其他返回 409/等待）。发布等待评估的接口超时建议 ~120s（配置化；需与 Nginx `proxy_read_timeout` 对齐），超过 60s 告警；超时失败不切指针、可重试。

**为什么不用全量 fan-out 作为默认**：控制面更简单、无部分失败回滚问题、天然支持多版本和 LRU；代价是目标 pod 首次加载冷启动（用评估缓存 + 可选预热缓解）。若业务硬要求所有 pod 时刻持有全部实例，可额外增加后台预热，但不作为发布成功条件。

#### 草稿（draft）多 pod 策略（推荐：Redis 短 TTL 共享评估缓存，不感知 pod）

Pub/Sub/owner 路由只用于解决“草稿评估结果不在共享存储时，如何找到持有 `@draft` 实例的 pod”，与主流程的无状态路由是两件事。首期推荐**通过共享草稿评估缓存消除草稿路由需求**：

- **草稿评估结果放 Redis 短 TTL 缓存（不入 OSS/MinIO）**：key 含 `agent_id + draft_fingerprint`（如 `parlant:eval:draft:{agent_id}:{fingerprint}`，TTL 24h~7d）；仅保存评估元数据（guideline/journey properties），不是业务数据。
- **任意 pod 可按需加载 `@draft`**：收到草稿模拟请求的 pod 按 server 提供的草稿定义/fingerprint 加载 `{agent_id}@draft`；先查本地/Redis 草稿评估缓存，命中直接应用，未命中则抢 `parlant:lock:draft-eval:{agent_id}:{fingerprint}` 评估一次，结果写回 Redis，其他 pod 等待或 409 评估中后复用。
- **草稿变更**：保存后内容 fingerprint 变化 → 新 namespace，旧 fingerprint 缓存按 TTL 过期/按上限淘汰；未变则同一 fingerprint 下所有模拟会话复用，不重复评估；不写共享 OSS 避免垃圾对象。
- **定义不存在 vs 评估缓存缺失（必须区分）**：
  - server 按 `(agent_id, draft_fingerprint)` 提供草稿定义（当前 draft 槽校验 fingerprint；如需旧草稿会话继续，保存时保留短 TTL 的草稿快照，否则返回 404/409“草稿已变更，请重新发起”）；
  - **没有定义时不能“重新评估”**：评估必须有定义输入，直接返回不存在/已过期，前端重新创建草稿模拟会话；
  - **定义存在但评估缓存缺失时**才重新评估：按实体内容 hash 查本地/Redis 缓存，缺失实体在 `lock:draft-eval:{agent_id}:{fingerprint}` 下单次评估，写回 Redis（条目+TTL）；失败/blocked 也要记录状态（短 TTL，不标 completed），后续请求按重试或门禁拦截。**本地 L1 `evaluation_cache.json` 也必须按 `draft_fingerprint` 隔离**（或草稿不走全局本地 journey 缓存），否则仅改 action 文案时结构签名不变会命中旧评估。
- **评估状态**：模拟门禁读 Redis/共享评估状态，不依赖某个 pod 的 `eval_status` 内存。
- **草稿会话隔离**：台账记录 `draft_fingerprint`；如草稿变更期间还要保证旧草稿会话行为不变，可将实例 id 扩展为 `{agent_id}@draft:{fingerprint}`（需适配现有 `@draft` 判定）；否则草稿变更后新会话重新加载、旧草稿会话按试跑语义失效/重开。
- **不推荐 Pub/Sub 广播请求 + 非 owner 丢弃**：同步问答需要响应/SSE 路径，Pub/Sub 无持久化/ACK，owner pod 离线或漏消息会丢请求；若必须只在 owner 执行，应使用 Redis owner key + server 定向调用该 pod（需 per-pod 可达地址），但这会重新引入 pod 感知，复杂度高于共享草稿缓存。
- **若首期不愿实现运行时评估缓存共享**：退化方案是草稿模拟会话只路由到单一 owner pod（Redis `draft_owner:{agent_id}` + 会话绑定 `runtime_pod_id`，通过 K8s headless/pod IP 或本机映射定向）；这是局部 pod 感知，代价是 owner 故障需重载/重评、需维护 pod 地址；仅在草稿模拟量小且不可能改缓存后端时采用。

### 2.3 评估缓存共享（OSS / 对象存储）

方向确认：**评估结果上传共享对象存储，通知副本拉取复用，避免每个 pod 重复调用 LLM 评估。**

实现要点：

1. **内容寻址**：评估缓存按 guideline/journey 内容 hash 存（`guideline_evaluations_3.3.1` / `journey_evaluations_3.3.1`），不是按 agent 版本直接存；必须针对目标 `{agent_id}@{version}` 实例的 id/结构生成缓存（`@draft` 与 `@version` hash 不同，草稿缓存不能直接当 published 缓存用）。
2. **合并而非覆盖**：多个 pod 可能并发评估；上传前按条目 id/hash 合并本地与远端，带 checksum/ETag；OSS 存不可变版本化对象或 manifest，不盲目覆盖整个 `evaluation_cache.json`。
3. **运行期生效**：Parlant `_CachedEvaluator` 用本地 `JSONFileDocumentDatabase`，启动时加载进内存、运行期写回本地文件；直接替换磁盘文件不会被运行中的进程看到。需要 runtime patch：缓存同步消息到达 → 下载校验 → 在锁内按 hash 合并到 `_guideline_collection.documents` / `_journey_collection.documents` → 原子 flush；或替换共享缓存适配器。**collection proxy 不能从 hash 反推 draft/published，需用 `contextvars` 携带 `instance_id/draft_fingerprint`**（`asyncio.create_task` 会继承上下文），并覆盖 SDK 内部所有评估调用点（本地 L1 与远端合并都要按该命名空间隔离）。
4. **加载定义仍需每 pod 本地进行**：OSS 只是评估元数据缓存，不替代 Agent 定义加载/实体构建。
5. **推荐发布流程**：发布锁 → 通过 Service DNS 路由任意健康 pod 调用 `load(wait_eval=true)` 同步等待评估 → 上传合并后的缓存快照（manifest/checksum）→ 原子条件更新 published 指针；其他 pod 按需/预热时先拉缓存再 load，命中缓存不走 LLM。**已确认**：评估失败/被模型护栏 blocked 阻断发布并返回明确原因，不切换 published 指针；**不做发布作业化**（评估已验证为十几秒级；超时失败不切指针、可重试）。发布前在单 pod 评估还可避免所有 pod 重复调 LLM。
6. **权限**：建议由 server/MinIO 统一持有对象存储写权限，runtime 经 server 内部接口上下传缓存，或使用最小权限只读凭证；通知消息只带 `agent_id/version/definition_hash/cache_ref/checksum`，不带大 payload。
7. **评估 hash 粒度与复用限制**：`journey_hash_stable.py` 的旅程签名是结构签名（`journey.id + node ids + source/target/condition`），不包含 action/description，属于内容盲；`Guideline` hash 含 condition/action/tool 等内容。草稿 `@draft` 内只改 Journey action/description 时签名不变，**草稿本地 L1 缓存必须按 `draft_fingerprint` 隔离**（或把内容纳入 hash 并升级缓存版本）；版本化 published 的 `journey.id` 含 `@version`，发布新版本通常会变 hash。`_apply_single_evaluation` 只应用 `node_properties`、忽略 `edge_properties`，遇到未知 node 会抛 `ItemNotFoundError`；因此「复用草稿评估给 published」需要节点 id 重映射/跳过缺失，降为可选优化，不作为首期依赖。

#### 草稿（draft）评估缓存

草稿评估缓存不写共享 OSS/MinIO，采用 Redis 短 TTL 缓存并允许任意 pod 按需处理；完整策略见 §2.2「草稿（draft）多 pod 策略」。发布缓存只保存不可变的 `{agent_id}@{version}` 评估结果；`@draft` 与 `@version` hash 不同，草稿缓存不直接当 published 缓存用。

### 2.4 任意 pod 执行、会话串行与 Redis Streams 队列

**语义**：任意健康 pod 都可以接收下一轮请求；同一会话同一时刻只允许一个处理者；不同会话并行；单轮流式执行状态留在当前 pod。

#### 状态分类

| 状态 | 归属 |
|---|---|
| Session（含 `agent_states`、journey_paths）、Events、Customer、Context Variable values | Mongo（持久事实源） |
| session 锁/租约、pending/queued、处理游标（仅加速）、`request_id` 幂等、业务计数 | Redis（+ Mongo/MySQL 持久兜底；**游标/turn 事实源在 Mongo**） |
| EngineContext、iterations、tool_events、retrieval 临时任务、当前 SSE 连接 | 当前处理 pod，不跨 pod 同步 |
| AgentRegistry、tool configs、remote tools 注册、评估缓存本地副本、平台配置 TTL | 进程内可重建缓存 |

#### 会话锁与事件处理

- 会话锁是 Redis 租约：`SET session:lock:{id} {token} NX PX 60000`，处理期间续期，完成/异常用 token 校验的 Lua 释放；TTL 防止 pod 崩溃死锁。
- **处理游标事实源落 Mongo**：在 session 文档字段或 `session_turns` 表记录 `processed_offset` / turn 状态 / 失败标记；Redis 的 `parlant:session:cursor` 仅作加速；reconciler 以 Mongo 为准，Redis 丢数据不重放已完成轮次（现有 `session.consumption_offsets` 引擎不读，不能直接当引擎游标）。
- **Fencing（Phase 2）**：Redis 锁只是效率锁；开始处理时在 Mongo 原子递增单调 `processing_epoch`（`$inc`），关键写入（`agent_states`/cursor/turn 状态及事件）附带 `processing_epoch == current` 条件；旧持有者 epoch 不匹配写失败并立即停止处理。若首期暂缓实现，必须明确风险，不能宣称严格“同一会话唯一处理者”。
- 事件先落 Mongo（原子 offset / 唯一约束），Redis Streams 负责唤醒 worker；**Mongo 事件 + processed cursor 才是持久待办队列**。请求可经 Service DNS 落到任意 runtime pod：由该 pod 按 `(session_id, request_id)` 幂等写事件（`trigger_processing=False`）并向 Stream 投递 session wakeup；重试到其他 pod 不产生重复事件；若“事件写入成功、XADD 失败”由 reconciler 扫描补投。
- **Redis Streams 消费者模型**：
  - runtime pod 启动后运行后台 worker，加入 consumer group；
  - `XREADGROUP GROUP runtime-workers <consumer> COUNT 1 BLOCK 5000 STREAMS session_jobs >` 阻塞等待，不是忙轮询；
  - 成功完成才 `XACK`；失败/超时用 pending 重试；崩溃后 `XAUTOCLAIM` 接管；
  - 需监控 `XLEN`/pending/消费延迟，配置重试上限与 DLQ；Stream 不可无限裁剪。
  - **worker 并发度/背压**：每 pod 支持配置 `WORKER_CONCURRENCY`/信号量，不能照字面只启一个 worker（单轮 p95 15s 时单 worker 仅约 4 轮/分钟，较现进程 asyncio 并发严重退化）；同一会话仍由 session lease 串行，不同会话并行；配置队列上限、公平性/背压与积压告警。
  - **XAUTOCLAIM 细节**：`JUSTID` 不递增 delivery_count，可用于“抢不到 session 锁的接管者不计入失败投递/DLQ”（先 `JUSTID` 探测再按需 `XCLAIM`，或锁争用不计重试上限）；单次扫描上限为 `COUNT×10`，PEL 大时按返回游标循环；Redis 7.x 遇到已裁剪/XDEL 消息会从 PEL 清理，Mongo cursor reconciler 是兜底。

#### Streams pending（PEL）与故障接管

- **pending 列表在 Redis consumer group 内部（PEL），不在 Mongo**：`XREADGROUP ... >` 投递新消息时写入 PEL（`message_id / consumer / idle / delivery_count`）；消息本身仍留在 Stream 中，直到 `XDEL`/裁剪，`XACK` 只是从 PEL 删除确认记录。
- `XREADGROUP ... >` 只投递**新**消息；某个 worker 崩溃后，其他 worker 需要主动巡检 pending：
  - `XPENDING stream:session_jobs runtime-workers` 查看未 ACK 列表与 idle 时间；
  - Redis 6.2+ 用 `XAUTOCLAIM stream:session_jobs runtime-workers <consumer> <min-idle-ms> <start-id> COUNT N` 将 idle 超过阈值的 pending 消息转移给新 consumer（旧版用 `XPENDING` + `XCLAIM`）；
  - `XAUTOCLAIM` 会返回消息内容、更新 owner、重置 idle、递增 delivery_count；新 worker 处理成功后 `XACK`。
- 接管流程：原 worker 崩溃 → session 锁 TTL 过期 → 其他 worker 周期 `XAUTOCLAIM` 认领 → 获取 session 锁 → 从 Mongo 按 `event.offset > processed_cursor` 重新读取 → 处理/推进游标 → `XACK`。若原 worker 已处理完只差 ACK，接管者发现 cursor 无待处理事件时直接 `XACK`，不重复处理；配合 `turn_id/request_id` 幂等。
- 与 session 锁配合：`min-idle` 不应短于正常处理耗时，长任务需续期 session 锁；即使被误认领，抢不到 session 锁的 worker 不得处理/ACK，应延迟重试或保留 pending；设置最大 delivery_count → DLQ/告警。
- **Redis 数据丢失/Stream 被裁剪兜底**：Redis 是调度层，不保存业务事实；即使 PEL/Stream 丢失，reconciler 扫描 Mongo 中 `event.offset > processed_cursor` 且无活跃锁/queued 的会话，重新 `XADD` 唤醒任务即可恢复。生产开启 Redis AOF/RDB；裁剪 Stream 时避免越过未 ACK 消息（未 ACK 消息的 id 留在 PEL 但正文被裁掉会不利于重试）。
#### 同一会话第二条消息（会话唤醒 + drain loop）

推荐 Stream 条目表示“会话有活干”（session wakeup），而不是每条消息一个独立任务：

```
消息 2 到达：
  1. 写入 Mongo event（offset 递增）
  2. 设置 session pending / 未处理标记
  3. 若 session 已有 active/queued 标记：不再 XADD
     否则：XADD 一个 session wakeup 任务

Worker A（已持锁）处理完消息 1：
  → 从 Mongo 读取 offset > cursor 的未处理事件
  → 处理消息 2
  → 无 pending 后：原子检查 pending/清理 queued/释放锁/XACK
```

- 正常情况下消息 2 不产生第二个 Stream 任务，不需要 Worker B 抢锁等待/轮询；
- **释放竞态**：A 检查无 pending 到释放锁之间消息 2 到达时，用 Redis Lua 原子「检查 pending + 清 queued + 释放锁」；释放后再检查/重新 XADD；配低频 reconciler 扫描“有 pending 但无锁/无 queued”的 session 补投。
- **失败语义**：
  - Worker A 处理消息 1 失败：不能推进 `processed cursor`、不能把消息 2 标已处理、不能清 queued 后不留唤醒；需重试/记录 failed/保证 pending 有唤醒或保留未 ACK 任务；
  - 永久失败：按策略标记消息 1 failed/emit error 后推进游标再处理消息 2，或会话暂停+告警，但消息 2 留在 pending，不能静默丢；
  - pod 崩溃：锁 TTL 过期 + Stream pending `XAUTOCLAIM` + reconciler 从 Mongo cursor 恢复；消息 1 未标已处理会重试，消息 2 按 offset 顺序继续；
  - 重试可能重复回复：用 `turn_id/request_id` 幂等/去重。
- **事件 offset 原子性**：修复 Parlant `SessionDocumentStore` 的进程内锁/“最大 offset + 1”竞争；方案为 Mongo 原子 `$inc` 分派 offset + `(session_id, offset)` 唯一约束（现有索引非唯一，需先查重去重 + 幂等迁移），或等价分布式串行机制；幂等键建议落 `metadata.request_id` 的稀疏唯一索引。
- **边界与引擎快照**：Parlant `Engine.process()` 开始时加载 interaction 快照；若消息 2 在本轮 `_load_context` 前到达可能被一并看到。需要 worker 记录 `turn_boundary_offset`，加载交互历史截断到 `offset <= boundary`；**已确认默认逐条 FIFO**：boundary = 第一条待处理客户消息 offset（合并回复仅作为后续可选策略）。
- **FIFO 是行为变更**：当前 `dispatch_processing_task → BackgroundTaskService.restart` 会打断本进程当前轮；改为排队不打断会影响用户、仿真/坐席台体验，需显式记录为兼容性变更并保留开关灰度（Phase 2 回归）。
- **禁止双重处理**：Streams worker 成为唯一处理者；事件创建需 `trigger_processing=False`（或 patch `SessionModule` 禁用自动 dispatch），不能再让 Parlant 自动 `BackgroundTaskService.restart` 起一轮。
- 队列限制：单会话 pending 上限/拒绝（429）、全局 Stream 积压监控；前端可显示“排队中”，产品可选“发新消息是否打断旧回复”（打断需显式取消当前轮，不是默认行为）。
- **SSE/offset**：任意 runtime pod 都通过共享 Mongo 的 `PollingSessionListener`（约 250ms 轮询）读取同一事件流；server 代理经 Service DNS 连接任意 pod，上游断开时带 `min_offset` 重连健康 pod 并按 event offset/id 去重帧。**当前 Parlant SSE 只发 `data:`、无 `id:`，前端 `EventSource` 自动重连复用建连 URL 的旧 `min_offset`**，会重放旧事件（status/handoff 可能误置状态）。Phase 2 必须二选一或都做：前端 `onerror` 主动 `close()` + 用最新 `offsetRef.current` 重连（退避/清理）；或后端补 `id:` 字段并支持 `Last-Event-ID`。另：runtime `list_events` 用 `if min_offset` 判空，`0` 等价未传（当前无害，语义写清）；需评估每连接轮询 Mongo QPS 放大（连接数×pod）。

### 2.5 server 多副本

server 也可能多副本，需同步处理：

- **消息历史落库去 SSE 旁路 + 去 pending map**：当前只有 SSE 帧经过 `routers/sessions.py::_maybe_record_frame` 才 `record_agent_message`（仿真另有 polling 路径），`SessionService._pending_requests[session_id]` 为单值；队列化/多副本下会丢 Agent 消息、同会话两条消息覆盖 request_id、SSE 落其他 server 副本无 pending。改为由 worker 或独立 ledger consumer 在事件产生后统一持久化所有消息（customer/human/ai_agent），关联使用 turn/job 记录的 `request_id`（或事件 metadata），去掉 session 级 pending map；SSE 只负责实时展示；`session_messages` 继续 `(session_id,message_id)` 幂等 upsert，流式首条插入/完成更新；自动仿真复用同一 ledger 逻辑。
- **去除 server 跨 pod `list_loaded`/卸载/覆盖依赖**：`_ensure_published_instance`/`_ensure_draft_instance` 不再用 `runtime.list_loaded()` 判断（LB 下可能查的是别的 pod）；实例 ensure 放到实际接收请求的 runtime pod 本地：查本地 `AgentRegistry.get(instance_id)`，缺失则单飞锁 + 从 server 内部版本定义接口拉定义 + 本地 load（`list_loaded` 仅保留作单 pod 诊断/可选巡检）。`_release_draft_instance` 改为本地生命周期/显式控制面，不随机调 pod unload；变量覆盖改按确定性变量 id 直接写共享 Mongo `ContextVariableStore`（或提供不依赖实例加载的解析写入接口），不要求某 pod 已加载实例；`eval-status` 读共享状态，不做随机 pod 查询。
- `_draft_loaded`、`_draft_sessions` → Redis/DB，或从台账与 runtime 实例状态推导；`_agent_names` 可留本地缓存；
- 诊断/仿真 `_tasks`：改为 `owner_pod_id + lease_expires_at` 或 Redis Streams/队列；`recover_interrupted` **不能**在每个 server 启动时无条件把 active 任务置 failed，只能回收租约过期任务；stop 标记继续 DB 持久化；
- 发布/回滚通过 Redis 发布锁 + Mongo 原子版本/指针更新串行化；
- published 指针（Mongo）、缓存 manifest、turn/任务待处理关联全副本共享（Redis/Mongo）；pod 注册表为可选增强（主流程不依赖）
- SSE 连接绑定单个 server 副本，但前端带最新 `min_offset` 重连任意 server 副本可续；turn/request_id 关联与 ledger 必须在共享状态；
- 鉴权 `PermissionResolver` / 本地 TTL 缓存可保留为加速层；令牌版本点查/静默刷新按现有实现。

### 2.6 可选：Pod 感知、健康巡检与部署识别

> **首期主流程不启用服务端 pod 感知/RuntimePool**：server 直接通过 Service DNS / 负载均衡调用任意 runtime pod；Kubernetes readiness/liveness 负责流量摘除，SSE/Streams/按需加载均不要求定位 pod。以下内容作为可选运维/特殊控制面能力保留。
>
> **Service DNS/LB 语义**：ClusterIP 是 L4 按连接均衡，客户端使用 keep-alive/连接池时请求会粘在同一 pod；Headless Service 返回多个 A 记录，客户端通常只取第一个；本地验证用 L7 LB（Nginx 方式 B 已验证），生产需明确用 L7 Ingress/LB 或短连接策略；SSE 长连接分布按连接而非请求，需单独说明/验证。`list_loaded` 仅用于单 pod 诊断，不作为 server 跨 pod 决策。

- runtime 配置：`RUNTIME_POD_ID`、`RUNTIME_ADVERTISE_URL`（从 **server 视角**可达）、`HOST=0.0.0.0`、`PORT`、`SERVER_BASE_URL`（从 runtime 视角可达）、`REDIS_URL`、`INTERNAL_TOKEN`；
- 启动时向 server/Redis 注册 `{pod_id, advertise_url, hostname, loaded_versions, eval_status, started_at}`，周期心跳（TTL）；
- 健康接口拆分 liveness 与 readiness：`/internal/health` 返回 pod_id、依赖检查（Mongo/Qdrant/NLP）、loaded_versions、eval_summary、启动/排水状态；`/health` 保留轻量探活且不含敏感配置；
- server 周期巡检 + TTL 摘除异常 pod；注册表接口抽象（Redis 为主，可换 K8s 服务发现）；
- 部署位置不靠 localhost 推断：K8s 用 Downward API/headless service 注入 pod IP/name；Docker 需显式配置 advertise URL，不能使用集群 Service ClusterIP 做逐 pod 寻址。

#### 可选：Pod 寻址与 RuntimePool（定向调用时不能只靠 Service DNS）

- 主流程按 Service DNS/LB 即可；只有确实需要 server **定向调用某个 pod**（运维管理、强制 fan-out、草稿 owner fallback 等）时才需要 RuntimePool：普通 Kubernetes Service DNS（ClusterIP）只提供“随机/负载均衡到一个后端”，无法指定目标 pod；
- RuntimePool 必须持有**每个 pod 的可直连 endpoint**（从注册表读取 `advertise_url`）：
  - K8s 同集群：Downward API 注入 `POD_IP`/`POD_NAME`，runtime 注册 `http://$(POD_IP):8000`（或 headless service 的 per-pod DNS）；server 直连 pod IP:8000（NetworkPolicy 放行 server→runtime 8000）；
  - Docker/VM：注册各实例可达的 `host:port`（如本地 runtime `127.0.0.1:8000`、Docker 映射 `127.0.0.1:8001` 或容器网络内服务名）；
  - runtime→server 方向可用普通 Service DNS（注册/心跳任意 server 副本均可，状态在 Redis），仅 **server→runtime 定向路由**需要 per-pod 地址。
- `RuntimePool` 接口：`get(pod_id)` 定向调用、`all_healthy()` fanout/巡检、`choose(session/agent)` 路由；每个 pod 独立 `httpx.AsyncClient`（`trust_env=False`、超时、连接池），健康探测直接打 pod `/internal/health`，不走 Service。
- 保留单实例兼容：未启用注册表时继续使用 `RUNTIME_BASE_URL`；启用后优先注册表 endpoint，Service DNS 仅作回退/入口。

> **范围说明（2026-12-26 收敛）**：主流程（客户问答/SSE/Streams 消费/按需加载）**不需要 server 感知 runtime pod**，直接使用 Service DNS/负载均衡即可；上述 per-pod 寻址/RuntimePool 仅作为可选能力，留给管理员逐 pod 运维、发布强制 fan-out、或“草稿 owner 路由不共享缓存”等特殊场景。

#### 本地 + Docker 双 pod 验证

可选能力验证（若启用 pod 注册/定向路由），关键区分监听地址与 server 可达地址；无 pod 感知模式可直接用两个 runtime 实例 + 本地轮询 LB / Service DNS 验证：

- 本机 runtime：`RUNTIME_POD_ID=local-1`、`HOST=127.0.0.1`、`PORT=8000`、`RUNTIME_ADVERTISE_URL=http://127.0.0.1:8000`、`SERVER_BASE_URL=http://127.0.0.1:8081`、Redis/Mongo 指向本机；
- Docker runtime：映射 `-p 8001:8000`；容器内 `RUNTIME_POD_ID=docker-1`、`HOST=0.0.0.0`、`PORT=8000`、`RUNTIME_ADVERTISE_URL=http://127.0.0.1:8001`（server 在宿主机时）、`SERVER_BASE_URL=http://host.docker.internal:8081`、Redis/Mongo/Qdrant 用 `host.docker.internal`（Linux 按 host 网络/宿主机 IP）；
- 两实例同 `INTERNAL_TOKEN`、不同 `RUNTIME_POD_ID`；验证注册表出现两个 pod、发布/按需加载、跨 pod 请求、SSE 切换、kill 一个 pod 后摘除/恢复。

### 2.7 健康检查与可观测（多 pod）

- pod_id 注入日志与 `OTEL_RESOURCE_ATTRIBUTES`；trace 可区分 pod；
- 指标：pod 在线/加载版本、eval pending/blocked、session 锁等待/冲突、Stream 积压/pending/DLQ、事件 offset 冲突、按需加载耗时/失败、SSE failover、发布锁冲突、ledger lag、SSE 轮询/Mongo QPS、fencing 失败；
- **性能计时要补**：`queue_wait_ms / lease_wait_ms / on_demand_load_ms / eval_wait_ms`（结构化日志 + Langfuse metadata，带 trace_id）；排队后原端到端 p95 15s 预算不再自然成立，需按排队与处理分别计量/重新定义（工程规范 §8）。
- 告警：pod 健康/就绪异常（K8s 探针或可选心跳）、加载失败率、评估 blocked、Redis/Mongo 异常、队列积压、锁租约过期、ledger lag、fencing 失败。

### 2.8 闲置实例 LRU（本地卸载，不是删除定义；**Phase 3 实现**）

> **2026-12-26 决策：LRU 自动淘汰放在 Phase 3 实现**，不纳入 Phase 0~2 的多 pod 正确性/数据面范围。它属于资源管理优化，不是多 pod 正确性前置；Phase 0~2 保留按需加载、显式卸载/删除接口与实例数监控，Phase 3 再补容量/TTL/活跃租约策略。

**LRU 淘汰 = 从当前 pod 的 `AgentRegistry` / Parlant transient 运行存储卸载一个 `agent_instance_id`**，不是删除定义层版本、不是删除共享会话/客户/变量数据、不是删除评估缓存：

- 版本化实例下按 `(pod, agent_instance_id)` 维护 `last_used` / 活跃会话租约；
- 容量上限/TTL 驱逐真正空闲实例，保护正在处理会话/评估/发布中的实例；
- **按需加载保证正确性**；当前 published 可按配置保留最小热实例/后台预热（非发布成功条件），被驱逐实例下次请求按需重新加载并命中共享评估缓存；**Phase 0~2 虽不做自动 LRU，但 Phase 1 必须加实例数/内存硬上限（达到上限拒绝/告警），避免 OOM**；
- 必须与「真正卸载/删除 Agent」区分：LRU 卸载只能清理本 pod 的 transient 实体与本地 registry，**禁止删除共享 `ContextVariableStore` 变量/客户值**（依赖 §1.2 变量修复；删除 Agent/版本才走独立的全 pod 逻辑）；活动会话绑定的版本实例不得驱逐。

### 2.9 迁移、回退与渠道矩阵预留

- **先写规格门禁（评审 4.2）**：实现前新建 `docs/specs/runtime-multi-pod.md`，把 §6 测试清单转成 EARS 验收标准 `AC-MPOD-xx` 与测试映射；未覆盖 AC 不进入生产代码改动。
- **旧裸 `agent_id` 会话迁移/回退（评审 4.10）**：默认新会话版本化、旧裸会话不保证续聊；如需保留旧会话问答，必须显式改写 Mongo `session.agent_id` 或保留兼容加载路径；上线准备单 pod/旧调度兼容开关与灰度回退方案（可关闭 Streams worker/切回单实例、发布失败不切指针）。
- **存量变量值迁移（评审 4.10/4.4）**：变量改为确定性 id 后，旧随机 `variable_id` 下的客户值与 agent 默认值需映射迁移（不能直接删旧变量）；上线前备份 + 双读/校验 + 迁移脚本，避免单 pod 已知的加载删值问题丢数据。
- **渠道×版本矩阵预留（评审 4.3）**：把指针解析抽象为 `resolve_deployed_version(agent_id, source/channel)`（当前默认返回 Mongo published 指针）；后续 `plan/阶段5 §5.8` 接入 `agent_deployments(agent×channel→version)` 时不返工会话/实例解析链路。
- **回滚开关**：runtime 通过配置支持旧单进程自动 dispatch 与 Streams worker 两种调度模式（Phase 2 灰度）；每次发布保留旧版本定义/缓存并按指针条件回滚，评估/缓存问题可整体回退旧版本。

---

## 3. 目标架构总览

```
请求入口（web/API）
  → server（多副本，任意副本；通过 Service DNS/LB 调用任意 runtime pod）
      ├─ 解析 agent_id + published version → {agent_id}@{version}
      ├─ 转发事件请求到任意 runtime pod（写 Mongo + trigger_processing=False + XADD wakeup）
      ├─ 拉取定义/共享评估缓存（OSS/MinIO 发布的 + Redis 草稿的）
      └─ SSE 代理（经 Service DNS 连任意 pod；断开按 min_offset 重连）

runtime pod（任意副本，按需加载，不要求预持全部实例）
  ├─ Redis Streams consumer group：session wakeup -> session lease + drain loop（FIFO、pending cursor）
  ├─ AgentRegistry（按需版本实例；LRU 管理在 Phase 3）
  ├─ Engine 执行单轮（内存状态不跨 pod）
  ├─ 事件写 Mongo（offset 唯一单调）
  ├─ worker / ledger consumer 写 MySQL session_messages（不依赖 SSE）
  └─ SSE（任意 pod 从 Mongo 轮询流式返回；断线按 min_offset 重连）

Redis：session lease、pending/queued、cursor 加速（权威在 Mongo）、idempotency、counter、Streams、发布锁、通知、草稿/评估状态缓存
Mongo/MySQL：定义层、会话/事件/客户/变量、台账、消息历史、诊断/仿真持久状态
对象存储（OSS/MinIO）：已发布版本共享评估缓存快照（内容寻址 + 合并 + 校验）
可选（非主流程依赖）：pod 注册表/逐 pod 健康巡检/定向 RuntimePool
```

---

## 4. 实施顺序与验收

### Phase 0：正确性前置（必须先完成）

0. **规格与 AC 门禁（评审 4.2）**：新建 `docs/specs/runtime-multi-pod.md`，将 §6 测试清单转为 EARS `AC-MPOD-xx` + 测试映射；本阶段及 Phase 1~2 的代码改动必须引用 AC。
1. **确定性 id 与实例隔离**：变量定义/值按版本隔离、重载不删客户值；Guideline 确定性 id（修复 `applied_guideline_ids` 跨 pod/重载失配）；remote 工具按实例命名空间/实例级 ToolEntry（不再 `_REMOTE_TOOLS` 全局同名覆盖）；补多 pod 加载无损及两版本同 pod 工具隔离测试。
2. **会话串行、offset 与 cursor**：Redis session lease + Mongo 原子 offset + `(session_id, offset)` 唯一约束（现有非唯一索引，先查重去重 + 幂等迁移）+ `request_id` 幂等；处理游标/turn 状态事实源落 Mongo，Redis 仅加速；`turn_boundary_offset`；禁止自动双处理；设计 worker 并发度/背压与 FIFO 行为开关。
3. **版本化实例与按需加载**：`{agent_id}@{version}`、发布锁、runtime 按版本拉定义内部接口、目标 pod 本地 `AgentRegistry` ensure + single-flight；旧裸 `agent_id` 会话兼容/失效策略。
4. **评估与缓存**：`eval_status` 未知实例不误报 ready；共享 OSS manifest/合并/运行期 merge patch（collection proxy 用 `contextvars` 区分 instance/draft_fingerprint）；**草稿本地 L1 按 `draft_fingerprint` 隔离**；发布 `load(wait_eval=true)` 同步等待评估 + 超时预算（建议 ~120s，与 Nginx `proxy_read_timeout` 对齐）；记录 `_apply_single_evaluation` 只认 `node_properties`/未知 node 抛错限制；修复 `MinioClient` 无代理（现网 skills/artifacts 同受影响）。
5. **server 跨 pod 依赖清理**：server 不再用 `list_loaded()` 判断/卸载/覆盖；未实例时目标 pod 本地 ensure；变量覆盖按确定性变量 id 直写共享 Mongo `ContextVariableStore`；草稿卸载本地化/显式控制面；消息历史由 worker/ledger 落库，去 SSE 旁路与 pending map；`eval-status` 走共享状态。
6. **启动/健康/多副本基础**：生产禁用示例定义降级；`/internal/health` readiness/pod 信息；server 多副本去 `_pending_requests`（改由 ledger/turn 记录）、draft 状态共享；诊断/仿真任务 lease/Streams 化（启动只收过期租约）；发布锁/条件指针。

### Phase 1：版本化发布与按需加载

- 版本化发布：发布锁 + 经 Service DNS 路由任意 pod `load(wait_eval=true)` 同步等待评估 → 上传共享 OSS 缓存 → Mongo 条件指针切换；失败/blocked/超时返回原因、不切指针；回滚/删除语义；**不做发布作业化**，草稿→发布评估结果移植降为可选。
- 任意 pod 按需加载 `{agent_id}@{version}`（版本定义内部接口、single-flight、共享评估缓存）；草稿多 pod：Redis 短 TTL 草稿评估缓存（本地 L1 按 fingerprint）+ 共享 eval-status，任意 pod 可处理草稿模拟。
- 主流程 Service DNS/L7 LB；可选 pod 注册/心跳/定向 RuntimePool；**Phase 1 加实例数/内存硬上限 + 告警**（LRU 仍 Phase 3）。
- 补计时字段 `queue_wait_ms / lease_wait_ms / on_demand_load_ms / eval_wait_ms` 与端到端预算重定义；验收：2+ pod 任意请求可用；切版本/回滚只改指针；评估缓存跨 pod 复用；草稿同 fingerprint 不重复评估。

### Phase 2：数据面与 Streams 队列

- Redis Streams `session_jobs` + consumer group + `XREADGROUP BLOCK`；可配 worker 并发度/信号量/背压（不能单 worker 串行拖垮吞吐）；`XAUTOCLAIM`/`JUSTID`/DLQ/游标循环。
- session lease + pending/queued + **Mongo 权威 cursor/turn** + drain loop + 释放竞态 Lua/周期 reconciler；**fencing：Mongo `processing_epoch` 条件写**（旧持有者写失败即停）；FIFO 相对当前 `restart` 打断的行为变更开关/回归。
- 消息历史 ledger consumer（移出 SSE 旁路/内存 pending map，使用 turn `request_id`）；EventSource offset 修复（前端 `onerror` close + 最新 offset 重连，或后端 `id:`/`Last-Event-ID`）+ 代理按 offset 去重；评估 SSE 轮询 Mongo QPS 容量。
- Service DNS/LB 下 RuntimeClient 重试/超时/熔断、SSE 跨 pod `min_offset` 重连去重（无需 pod 定向路由）；可选 RuntimePool 仅运维/特殊控制面；
- 验收：同一会话消息 1 处理中消息 2 顺序处理不丢不重；pod 崩溃任务可接管；SSE 重连不重放旧 status/handoff；fencing 下同会话唯一处理者；`journey_node_counter` 跨 pod 连续；无 SSE 时历史落库完整。

### Phase 3：server 多副本、LRU、观测

- server 多副本完整回归（任意副本 SSE/request_id、发布并发、诊断/仿真不互杀）；
- LRU 容量/TTL/活跃租约/重加载（**Phase 3 实现**；Phase 0~2 仅手动卸载/监控 + Phase 1 硬上限，承担旧版本/草稿常驻内存风险）；
- 指标/日志/告警（pod_id、队列、锁、加载、评估、failover、新计时字段、ledger lag、fencing 失败、SSE polling）；
- 可选后台预热/降级策略与压测。

## 5. 已确认决策（2026-12-26）

| # | 决策 | 结论 |
|---|---|---|
| 1 | 消息处理语义 | 默认逐条 FIFO（`turn_boundary_offset` = 第一条待处理客户消息 offset）；合并回复作为后续可选；显式记录“当前 `restart` 会打断当前轮→排队不打断”为行为变更，保留开关灰度 |
| 2 | 发布与评估门禁 | 发布 = 发布锁 + 任意 pod `load(wait_eval=true)` 同步等待评估（不做作业化/异步发布）+ 上传缓存 + Mongo 条件指针更新；评估失败/blocked/超时阻断发布不切指针；超时建议 ~120s |
| 3 | 共享评估缓存存储与权限 | 对象存储（OSS/MinIO）由 **server 统一持有凭据**；runtime 经 server 内部接口读取/上传缓存与 manifest；不向 runtime 分发写密钥；`MinioClient` 补无代理 |
| 4 | 热实例与 LRU | 正确性按需加载；当前 published 可按配置预热/保留最小热实例，不作为发布条件；**LRU 自动淘汰放到 Phase 3**（Phase 0~2 手动卸载/监控 + Phase 1 实例数/内存硬上限与告警），不删定义/共享数据 |
| 5 | 新消息打断当前回复 | 默认 FIFO 排队不打断；如未来需要“打断并优先处理新消息”，走显式取消当前轮协议 |
| 6 | 旧裸 `agent_id` 会话 | 新会话全版本化；不迁移/不保证旧裸会话续聊；历史消息可查；旧会话重新问答按当前 published 版本加载评估或提示开新会话 |
| 7 | 回滚/切指针影响范围 | 只影响新会话；进行中会话保持原版本实例直到结束/回收 |
| 8 | 变量跨版本策略 | 全部按版本实例隔离；同名变量默认不继承（已接受“发布后客户状态清零”业务代价，可后续提供同名同类型显式复制）；卸载版本不影响其他版本变量；共享事实源是 Mongo `ContextVariableStore` |
| 9 | Redis 可用性 | 生产 AOF/RDB（或哨兵/集群）；锁/队列不可用时新处理请求 fail-closed（拒绝/只读），禁止无锁并发放行 |
| 10 | 评估缓存运行期生效 | runtime patch 将 OSS/manifest 条目按 hash 合并进内存 collection（锁内原子 flush）；collection proxy 用 `contextvars` 区分实例/草稿；本地 L1 草稿按 `draft_fingerprint` 隔离 |
| 11 | server 多副本后台任务 | 采用 **Redis Streams 队列 + DB 状态**（owner/lease/ack/重试/DLQ）；启动只回收租约过期任务，不无条件 failed |
| 12 | 确定性 id 与工具隔离 | 变量、Guideline 做实例作用域确定性 id；remote 工具按实例命名空间/实例级 ToolEntry，禁止全局同名覆盖 |
| 13 | 游标与消息历史 | 处理游标/turn 状态事实源在 Mongo（Redis 仅加速）；消息历史由 worker/ledger consumer 落库，SSE 仅实时展示，去掉 session 级 pending map |
| 14 | SSE 续传 | 前端 `onerror` close + 最新 offset 重连，或后端补 `id:`/`Last-Event-ID`；代理跨 pod 重连并按 offset 去重 |
| 15 | 会话 fencing | Redis 锁作为效率锁 + Mongo `processing_epoch` 条件写（Phase 2）；若暂缓须明确不能宣称严格唯一处理者 |

> 仍需在实现阶段细化的工程参数（非产品决策）：session 锁 TTL/续期间隔、Streams `min-idle`/重试上限/DLQ、LRU 容量与 TTL 阈值、评估缓存对象分片/manifest 大小、Redis key 前缀与监控指标阈值。

---

## 6. 当前测试缺口（新增要求）

现有单测没有多 pod 场景，实施前补：

- 多 runtime 实例（本机+Docker 或 fake 多实例）经 Service DNS/LB 任意 pod 可用；可选 pod 注册/心跳/TTL/摘除（若实现该增强）；
- 版本化实例：新会话指针切换、旧会话保持、按需加载 single-flight、回滚与删除保护；目标 pod 本地 ensure、变量覆盖不依赖实例已加载；
- 发布锁并发、`load(wait_eval=true)` 等待评估/failed/blocked/超时不切指针、共享 OSS 评估缓存跨 pod 命中与合并；草稿本地 L1 按 fingerprint 隔离、Redis 缓存跨 pod 复用、定义缺失/缓存缺失区分；
- 确定性 id：变量/Guideline 跨 pod 稳定、remote 工具两版本同 pod 隔离；
- session lease、Streams 消费组、worker 并发/背压、pending/XAUTOCLAIM(JUSTID)/DLQ、消息 1 失败/崩溃后消息 2 不丢；
- Mongo 权威 cursor/turn、`(session_id,offset)` 唯一索引迁移、同一会话跨 pod offset 单调唯一、并发请求不重复处理；
- fencing：旧 epoch 持有者写失败并停止；FIFO 行为变更开关回归；
- 消息历史在无 SSE 客户端/跨 server 副本时完整落库，request_id 按 turn 关联；自动仿真共用 ledger；
- SSE 跨 pod 重连不重放旧 status/handoff、offset 去重、server 多副本 request_id 关联；
- 共享变量多 pod 重载不丢客户覆盖、变量按版本隔离；
- LRU 不驱逐活跃会话、驱逐后重加载；Phase 1 实例硬上限；
- 队列积压/DLQ/重复投递/幂等测试；SSE Polling Mongo QPS 容量评估；
- 迁移/回退：旧变量值迁移校验、旧裸会话策略、单 pod/Streams 调度开关、回滚指针；渠道指针解析接口单测。

---

## 7. 设计一致性审核记录（2026-12-26）

- **主流程与 pod 感知**：已统一为“主流程经 Service DNS/LB 调用任意 runtime pod，不需要 pod 注册/RuntimePool”；pod 注册、逐 pod 寻址/健康巡检/RuntimePool 归入 §2.6 可选增强；架构图、Phase 1/2、测试要求同步修正。
- **草稿策略**：统一为 Redis 短 TTL 草稿评估缓存 + 任意 pod 按需加载；删除重复/过时的“固定 owner pod”优先描述，保留 owner fallback 作为退化方案；区分“草稿定义不存在（404/409，不评估）”与“定义存在但评估缓存缺失（抢锁评估并写 Redis）”。
- **发布与评估**：发布只切 published 指针，不要求全量 fan-out；发布前评估失败/blocked **阻断发布**（已确认，不再标注待确认）；评估缓存仅已发布版本写 OSS/MinIO。
- **事件链路**：明确任意 runtime pod 接收请求后按 `(session_id, request_id)` 幂等写 Mongo、`trigger_processing=False`、投递 session wakeup；XADD 失败由 reconciler 补投；SSE 任意 pod 读取共享事件流，server 按 `min_offset` 跨 pod 重连。
- **消息语义**：统一为默认逐条 FIFO（`turn_boundary_offset` = 第一条待处理客户消息 offset），合并回复仅作为后续可选；消息 2 由持锁 worker drain loop 处理，失败/崩溃/释放竞态有兜底。
- **尚未随本文档验证、实施时必须专项测试的代码风险**：
  1. Parlant `SessionDocumentStore` 的本地锁/offset 竞争需通过 runtime patch（或上游修复）验证锚点与并发；
  2. 关闭自动 `BackgroundTaskService.restart` 后，worker 调引擎的入口与取消/异常路径；
  3. 评估缓存 Redis/OSS 与 `_CachedEvaluator` 内存集合的合并、锁与原子 flush；
  4. server 多副本后台任务从“启动即 failed”改为 lease/Streams 后，旧任务恢复语义；
  5. Service DNS/LB 下 SSE 长连接及重试幂等（`request_id`/offset 去重）；
  6. Redis 不可用 fail-closed、Redis 持久化与 PEL 清理/Stream 裁剪边界。

---

## 8. 16 号评审意见处置（2026-12-26）

| 评审项 | 处置 | 对应章节 |
|---|---|---|
| 2.1 旅程 hash 结构签名/内容盲 | 部分成立：Guideline 内容 hash 正常；`{agent_id}@{version}` 的 `@version` 会进入 journey hash，发布新版本通常重新评估；**草稿 `@draft` 本地 L1 必须按 `draft_fingerprint` 隔离**（如需更彻底可把 action/description 纳入 hash 并升级缓存版本） | §1.2、§2.2、§2.3、§4 Phase 0 |
| 2.2 remote 工具全局同名覆盖 | 采纳并升为 Phase 0 阻塞：按实例命名空间/实例级 ToolEntry 隔离；补两版本同 pod 测试 | §1.2(9)、§2.2、§4 Phase 0 |
| 2.3 processed_cursor 放 Redis 矛盾 | 采纳：cursor/turn 事实源落 Mongo（session 字段或 `session_turns`），Redis 仅加速；reconciler 以 Mongo 为准 | §2.1、§2.4、§4 Phase 0 |
| 2.4 server `list_loaded`/unload/override 在 LB 下失效 | 采纳：server 移除跨 pod list_loaded 判断；目标 pod 本地 `AgentRegistry` ensure + single-flight + 拉版本定义；变量覆盖按确定性 id 写共享 Mongo store；草稿卸载本地化 | §2.5、§4 Phase 0 |
| 2.5 消息历史 SSE 旁路 + pending map | 采纳：worker/ledger consumer 独立落库全部消息，按 turn/request_id metadata 关联；SSE 仅实时展示；去掉 session 级 pending map | §2.5、§3、§4 Phase 0/2 |
| 2.6 EventSource offset 续传不成立 | 采纳：前端 `onerror` 主动 close+最新 offset 重连，或后端补 `id:`/`Last-Event-ID`；代理按 offset 去重；Phase 2 验收 | §2.4、§4 Phase 2 |
| 2.7 Redis 租约无 fencing | 采纳（Phase 2）：Redis 仅效率锁；Mongo `processing_epoch` 条件写 fencing；若暂缓须明确不能宣称严格唯一处理者 | §2.4、§4 Phase 2、§5(#15) |
| 3.1 发布作业化撤回 / `load(wait_eval)` | 采纳：不做发布作业化；`load(wait_eval=true)` 同步等待评估 + ~120s 超时预算 + 发布锁 + 条件指针更新；草稿结果移植降为可选 | §2.2、§2.3、§4 Phase 1 |
| 4.4 Guideline 确定性 id | 采纳：与变量同为实例作用域确定性 id，避免 `applied_guideline_ids` 跨 pod/重载失配 | §1.2、§2.2、§4 Phase 0 |
| 4.5 `_apply_single_evaluation` 限制 | 采纳文档化：只应用 `node_properties`、未知 node 抛错；草稿→发布复用转可选 | §2.3 |
| 4.6 collection proxy 需 contextvars | 采纳：不用 hash 猜 draft/published；`contextvars` 传 instance/fingerprint，覆盖所有评估调用点 | §2.3、§4 Phase 0 |
| 4.7 offset 唯一索引迁移 | 采纳：现有索引非唯一，先查重去重 + 幂等迁移；request_id 稀疏唯一索引 | §2.4、§4 Phase 0 |
| 4.8 SSE 轮询 QPS | 采纳评估项：连接数×pod 的 Mongo QPS 容量评估写入 Phase 2 验收 | §2.4、§4 Phase 2、§6 |
| 4.9 LRU 延后期间硬上限 | 采纳：Phase 1 增加实例数/内存硬上限 + 拒绝/告警，不等 Phase 3 | §2.8、§4 Phase 1 |
| 4.11 范围表述对齐 | 采纳：doc13/plan §5.7 同步为“版本指针+按需加载、注册表可选、不做默认全量 fan-out” | doc13、plan/阶段5 §5.7 |
| 3.2 worker 并发度 | 采纳：配置 `WORKER_CONCURRENCY`/信号量、per-session lease、不同会话并行、队列背压/公平性 | §2.4、§4 Phase 2 |
| 3.3 FIFO 相对现状打断 | 采纳：显式行为变更 + 开关灰度 + 用户/仿真/坐席台回归 | §2.4、§5 #1 |
| 3.4 变量按版本清零影响 | 已确认按版本隔离，记录为业务代价；后续可选同名同类型复制 | §2.2、§5 #8 |
| 3.5 Service DNS/LB 语义 | 采纳：明确 ClusterIP/keep-alive/headless 行为，使用 L7 LB 或短连接并验证 SSE | §2.6 |
| 3.6 XAUTOCLAIM 细节 | 采纳：`JUSTID` 不计数、按游标循环、裁剪/XDEL 兜底 | §2.4 |
| 3.7 Redis SPOF | 采纳：AOF/RDB/哨兵 + fail-closed；记录 Mongo 条件锁替代权衡 | §2.1、§5 #9 |
| 4.1 性能计时/预算 | 采纳：补 `queue_wait_ms/lease_wait_ms/on_demand_load_ms/eval_wait_ms` 并重定义端到端预算 | §2.7、§4 Phase 1、§6 |
| 4.2 EARS AC 缺编号 | 采纳：实现前新建 `docs/specs/runtime-multi-pod.md`，AC 映射门禁 | §2.9、§4 Phase 0、§6 |
| 4.3 渠道×版本矩阵预留 | 采纳：指针解析抽象为 `resolve_deployed_version(agent_id, channel)`，§5.8 接入不返工 | §2.9 |
| 4.10 迁移/回退剧本 | 采纳：旧裸会话兼容、存量变量值迁移、单 pod/Streams 调度开关与回滚 | §2.9、§4 Phase 0、§6 |
