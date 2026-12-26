# 16. 多 pod 方案评审意见

> 评审对象：`docs/06-dev-process/14-runtime多pod-HA评估.md`（2026-12-26 版）、`docs/06-dev-process/15-多pod前置验证记录.md`
> 评审日期：2026-12-26
> 评审方式：逐条断言对照 runtime / server / `../parlant` 源码核对；外部行为核对 Redis `XAUTOCLAIM` 与 Kubernetes Service 文档
> **评审结论**：方案方向成立，可作为实施基线；文档 §1.2 的 8 项阻塞事实与文档 15 的数据**全部核实成立**。需修正 **7 处正确性缺口**（3 处文档前提写错、4 处方案未覆盖的现有机制），补 4 类完备性内容；**「发布作业化」建议撤回**（评估已降至十几秒，改为同步等待 + 超时预算）。

---

## 0. 总体结论

- **采纳**：Redis（协调/队列/租约）+ 版本指针 + 按需加载 + 会话级串行 + Redis Streams 唤醒；不做全量 fan-out、主流程不做 pod 感知（注册表/RuntimePool 保留为可选）。
- **前置不可省**：Phase 0 的确定性 id（变量 → 工具 → 指南）、会话串行与 offset 原子性、评估状态共享必须先落地；否则"多版本共存/任意 pod 接管"在正确性上不成立。
- **撤回/降级**：
  - 「发布作业化（异步 + job 表 + 租约接管）」→ 撤回，改为 load 接口同步等待评估 + 超时预算（详见 §3.1）；
  - 「发布时复用草稿评估结果」所需的跨实例 node id 重映射 → 降级为可选（省下的 4 分钟代价已不存在）。

---

## 1. 事实核对（§1.2 八项阻塞 + 文档 15 数据，全部成立）

| 文档断言 | 核对结果 | 证据 |
|---|---|---|
| 加载器先删共享变量、级联删客户值 | ✅ 成立，且**单 pod 今天就在丢值** | `runtime/app/core/loader.py:37` 无条件 `delete_entities` → `core/unloader.py:90` 按 agent tag 删变量 → `parlant/core/context_variables.py:565` `delete_variable` 末尾逐 key `delete_value` |
| 变量 id 随机 | ✅ `runtime/app/core/builder.py:118` `create_variable` 不传 id |
| 事件 offset 进程内锁 +「max+1」 | ✅ `parlant/core/sessions.py:1327`；锁为 `SessionDocumentStore._lock`（进程内 ReaderWriterLock） |
| `BackgroundTaskService.restart` 只取消本进程任务 | ✅ `parlant/core/background_tasks.py:83`，tag=`process-session({id})` |
| eval 状态进程内 + 未知实例 `ready=True` | ✅ `runtime/app/services/eval_status.py:31/62`（空字典即 `ready=True`） |
| 启动拉全量 published / 降级本地示例 / `/internal/agents` 无 version | ✅ `runtime/app/main.py:64-108`、`routers/engine_control.py:55` |
| `/health`、`/internal/health` 静态 ok | ✅ `routers/app_setup.py:24`、`routers/engine_control.py:144`（注：**server 的 `/health` 是聚合探活**，不是静态，文档别连坐） |
| counter / `_pending_requests` / `_draft_*` / 诊断仿真 `_tasks` 进程内 | ✅ `services/builtin_tools.py:39`、`server/services/sessions.py:45-49`、`server/app/main.py:203/216` 无条件 `fail_interrupted` |
| 发布只推单 runtime | ✅ `server/services/agents.py:205`；`LOAD_TIMEOUT=600`（`server/boundary/runtime_client.py:102`） |
| 评估只在后台跑、load 不等 | ✅ `runtime/app/core/evaluator.py` `evaluate_journeys_now` 逐旅程 `create_task`；单旅程 `timeout=1800`（`evaluator.py:104`） |
| 文档 15：166 KB / 51 指南 / 7 旅程 / 53 个带 `@` 的 node key | ✅ 实测完全一致 |
| 文档 15：`tool_service_port` 未暴露、`PARLANT_HOME` 默认 cwd | ✅ `sdk.py:4183` 有参数但 `main.py:146` 未传；`parlant/bin/server.py:259` |
| 文档 15：MinioClient 缺 `proxies={}` | ✅ `server/boundary/minio_client.py:35` Config 无 proxies。**补充：这是现网 bug**，技能上传与 trace artifact 用同一个 client，不只是"评估缓存上传前要修" |

---

## 2. 正确性硬缺口（实施前必须修正文档/设计）

### 2.1 旅程评估缓存键是「结构签名」而非内容哈希

- **现状**：`runtime/app/patches/journey_hash_stable.py:24` 已把上游哈希换成 `journey.id + node ids + sorted(source:target:condition)`；patch 自身注释写明"节点 id 与条件不变、仅改 action/description 文案 → 键不变 → 命中缓存"。
- **影响**：
  - 决策 2「评估失败/blocked 阻断发布」：只改节点话术的发布**不触发评估**，门禁形同虚设，用的是旧分叉表；
  - §2.2 草稿 fingerprint：Redis 命名空间换了，但 doc 15 又建议本地 `evaluation_cache.json` 作为一级缓存 → 本地仍按旧结构签名命中 → 草稿改了文案却复用旧评估；
  - 正是 CLAUDE.md 记录的「评估内容静默残缺」同一类风险。
- **修正**：要么把节点/边内容纳入旅程哈希（改 patch + 更新 `patch_guard` 锚点），要么规定「fingerprint 与缓存键同源」，并明确**本地 L1 缓存也必须按 fingerprint/实例隔离**。

### 2.2 remote 工具是全局同名覆盖，多版本共存会串配置（**新增阻塞项**，§1.2 未列）

- **现状**：`runtime/app/services/http_tools.py:73` `_REMOTE_TOOLS[t.id] = entry`，注释明写"后加载者覆盖"。
- **影响**：today 靠「published/draft 轮流覆盖」勉强自洽；一旦 §2.2 让 `{id}@1.0.1` 与 `@1.0.2` 同 pod 共存且**按需加载随时发生**，为旧会话加载 v1.0.1 会把 v1.0.2 正在用的 URL / headers / variable_mappings 悄悄换掉。`_tool_configs` 已按 `(agent_id, 工具名)` 实例化，但 `_REMOTE_TOOLS` 是全局名。
- **修正**：进入 Phase 0，与变量同级：remote 工具按实例命名空间（如 `{tool_id}@{suffix}`）或 ToolEntry 按实例生成；补「两版本同 pod 工具互不干扰」测试。

### 2.3 `processed_cursor` 的事实源写在 Redis，与「Mongo 才是持久待办队列」矛盾

- **现状**：§2.1 key 表把「处理游标」归 Redis；§2.4 又说"Mongo 事件 + processed cursor 才是持久待办队列""Redis 重建后可从持久存储恢复协调状态"。Parlant 现成的 `session.consumption_offsets` 只被 API / 客户端使用（`grep` 全仓仅 `sessions.py`、`api/sessions.py`、`bin/client.py`），引擎不读，不能直接当引擎游标。
- **影响**：Redis 丢数据（无 AOF / 切换 / flush）后 Mongo 里没有任何「哪些事件已处理」的记录 → reconciler 只能全量重放，重复回复并重复推进旅程。
- **修正**：游标事实源落 Mongo（session 文档字段或 `session_turns` 表，带 turn 状态/失败标记），Redis 只做加速；reconciler 以 Mongo 为准。

### 2.4 server 侧「先 `list_loaded` 再决定加载/卸载/覆盖」在 LB 下语义失效

- **现状**：`server/services/sessions.py:273`（`_ensure_published_instance`）、`:246`（`_ensure_draft_instance`）用 `runtime.list_loaded()` 判断实例在不在；`_release_draft_instance` 直接 `unload_agent`；`override_variables` 依赖 `rt.registry.get(agent_id)`，未加载即 404（`runtime/routers/engine_control.py:113`）。
- **影响**：经 Service 后这些调用可能落在**不同 pod**：判"已加载"是别的 pod、卸载卸错 pod、变量覆盖随机 404。
- **修正**：文档 §2.5 要把这三处一并列出并规定处置——探测/卸载 pod 本地化；变量覆盖改为按确定性变量 id 直写共享 store（不依赖实例已在某 pod 加载）。

### 2.5 消息历史落库仍是 SSE 旁路 + 进程内 pending map

- **现状**：只有 SSE 帧经过才 `record_agent_message`（`server/routers/sessions.py:323`）；request_id 关联用 `self._pending_requests.get(session_id)`（`server/services/sessions.py:666`，写入在 `:497`，request_id 已注入事件 metadata `:494`）。仿真另有轮询路径（`services/simulation.py:707`）。
- **影响**：队列化后 worker 可在**客户端未开 SSE / server 是另一副本**时完成回复 → 台账缺回复；FIFO 下同一会话连发两条时，pending map 单值会被后一条覆盖 → 回复归错 request_id。
- **修正**：落库搬进 worker（或独立 ledger 消费者消费事件流），相关性用事件 metadata 里已有的 `request_id`，不靠 session 级 map。

### 2.6 「前端 EventSource 按既有 offset 语义续传」不成立

- **现状**：parlant SSE 只发 `data:`，无 `id:`（`parlant/api/sessions.py:2016/2127`），浏览器 `Last-Event-ID` 恒空；`web/src/pages/Simulate.tsx:113` 的 `offsetRef` 只涨内存，**EventSource 自动重连用的是建连时那条 URL 的 min_offset**。
- **影响**：跨 pod 重连会重放旧事件；message 有 id 去重，但 status 事件重放会误置 `processing`、handoff 标记重放会误切人工态。且 runtime `list_events` 的 `min_offset` 判空用 `if min_offset`（`sessions.py:1395`），`min_offset=0` 等价未传（当前无害，但语义要写清）。
- **修正**：前端断线后主动 `close()` + 用新 offset 重开，或服务端补 `id:` 字段与 `Last-Event-ID` 支持；写入 Phase 2 验收（"不丢不重"要能测出来）。

### 2.7 单 Redis 租约无 fencing，不足以支撑「同一会话同一时刻只有一个处理者」

- **现状**：文档有 token + Lua 释放 + TTL，但无 fencing。
- **影响**：主从异步复制 + 故障切换、或进程长暂停导致 TTL 过期时，会出现两个持有者；`agent_states` 是 append 后整表覆盖（`parlant/core/engines/alpha/engine.py:2132`），无 fencing 即典型 lost update。
- **修正**：关键写路径（`agent_states` 追加、cursor 推进、turns 状态）加 Mongo 条件更新（`processing_epoch` 单调递增，只有 epoch 匹配才写），Redis 锁降级为"效率锁"。

---

## 3. 合理性与权衡（需补论证或调整决策）

### 3.1 发布：撤回「作业化」，改为同步 + `wait_eval`

**结论变化原因**：评估已换模型，实测十几秒内可全部完成（此前 ~8-14 分钟）。原建议的三条理由（锁 TTL 过期、中间层 60s 超时掐断长请求、pod 重启丢任务）随之失效，**不需要** job 表 / Redis Streams 发布任务 / lease 接管；用户判断正确——"评估完成才切指针，期间老版本照常服务"在语义上本来就成立。

**仍必须做的一个小改动**：把「等评估」放进 load 接口，而不是让发布方去轮询状态。

- 现状 `/internal/agents/{id}/load`（`engine_control.py:76`）调 `registry.load`，`evaluator.evaluate_journeys_now` 是 `create_task` 后台跑，接口立刻返回——拿到 200 时评估尚未开始；
- 改法：load 加参数（如 `wait_eval=true`），在**同一 pod 内** `await` 各旅程评估任务，把逐旅程 `completed/failed/blocked` 放进响应；发布 = `load(wait_eval)` → 全 completed 才上传缓存 → 原子切指针，任一 failed/blocked 直接返回原因、不切指针；
- 不能改成"发布方经 Service DNS 轮询 `/eval-status`"：该接口读进程内 `_ENTRIES`（`eval_status.py:31`），LB 下会打到没有该实例的 pod 返回 `ready=True`，是错的；
- 按需加载路径**保持后台评估**（线上会话不该为评估多等十几秒），只有发布与模拟门禁走等待。

**保留的两项（与快慢无关，是多 pod 本身带来的）**：
1. 发布锁 `SET NX PX` 防并发发布（临界区十几秒，普通短 TTL 足够，加一句续期兜底即可，不必租约化）；
2. 指针切换用 Mongo 条件更新（"等于当前 published 才切"），防并发覆盖。

**超时预算**：接口 timeout 从 600s 调到 **~120s**（正常 15s 的 8 倍余量，同时低于 nginx 默认 `proxy_read_timeout` 60s 的既有约束需一并核对——若 Nginx 保持默认，应同时调大 `proxy_read_timeout`）；超过 60s 告警。留余量的理由：项目历史发生过上游限流把单次调用延迟放大十几倍（评估 ~8min → ~14min）。真踩到时应"超时失败、不切指针、可重试"。

**前提确认**：十几秒应是在**缓存未命中**路径（改了指南/旅程节点后首次评估）测得——缓存命中本就秒回。模型护栏 fail-closed（`evaluator.py:84`：缓存 miss 且模型不在验证名单 → `blocked`），换模型后需把新模型加入 `EVAL_PROVEN_MODEL_MARKERS`，否则发布门禁会在冷路径拦下新版（预期行为，不是 bug）。

**降级项**：doc13 P1 的「发布时复用草稿评估结果」——为省 4 分钟才值得做的跨实例 id 重映射（见 §4.5）在十几秒代价下不划算，降为可选。

### 3.2 worker 并发度未定义

文档是 `XREADGROUP GROUP runtime-workers <consumer> COUNT 1 BLOCK 5000` 的单 worker 循环；照字面实现是**每 pod 同时只处理一轮问答**（单轮 p95 15s → 4 轮/分钟），比现在单进程 asyncio 并发严重退化。必须写明每 pod worker 数/信号量、按会话公平性与背压策略。

### 3.3 FIFO 是行为变更，不是纯增强

今天第二条客户消息走 `dispatch_processing_task → restart`（`parlant/core/app_modules/sessions.py:427`）= **打断当前轮**；改为排队不打断是用户可感知变化，仿真/坐席台也依赖现语义。按工程规范 §6 应显式记为兼容性变更 + 开关（决策 5 只写了"默认 FIFO"，未标注改变现状）。

### 3.4 变量按版本不继承的业务影响

决策 8 技术上干净，但业务上「已测评 / 挽留计数 / 画像」等客户值在每次发布后清零，老客户被重复追问。建议至少给「同名同类型默认复制、schema 变更才隔离」的选项，或在文档写明这是已接受的业务代价。

### 3.5 "Service DNS / LB" 要写清哪一种

- ClusterIP 是 L4 **按连接**均衡：客户端一旦用连接池 + keep-alive，请求会粘在一个 pod 上；
- headless service 返回多 A 记录，客户端常取第一个 → 全打一个 pod；
- 现在 `RuntimeClient` 每次请求新建 client（`runtime_client.py:42`）反而"碰巧"均衡，一旦改连接池会退化。

建议文档钉死：ClusterIP（短连接）或 L7 LB（本地 Nginx 已按方式 B 验证），并写明 SSE 长连接的分布预期。

### 3.6 `XAUTOCLAIM` 两个细节

- `JUSTID` 不递增 delivery_count —— 可用于"抢不到 session 锁的接管者不应算投递失败进 DLQ"（先 `JUSTID` 探测再 `XCLAIM`，或锁争用不计入重试上限）；
- 单次扫描上限是 `COUNT×10`（硬编码），PEL 大时要按返回游标循环；
- 7.0 起 `XAUTOCLAIM` 遇到已被裁剪/XDEL 的消息会顺手从 PEL 删除并返回其 id —— 文档对"裁剪导致 PEL 正文丢失"的担心成立，Mongo cursor 兜底是正确的补救。

### 3.7 Redis 作为新增强依赖 SPOF

fail-closed 合理。替代思路可留一句权衡：Mongo 已是硬依赖且是事实源，用条件更新做租约 + change stream 做唤醒可少一个组件（代价是延迟与实现量）。

---

## 4. 完备性缺口

1. **性能预算与计时字段全缺**（工程规范 §8 强制）：新增 `queue_wait_ms / lease_wait_ms / on_demand_load_ms / eval_wait_ms`，并重新定义端到端 p95——排队后 15s 预算不再自然成立。
2. **没有 EARS AC 编号**：§6 只是测试清单，门禁要求 `AC-<模块>-<序号>` + 测试映射；建议新建 `docs/specs/runtime-multi-pod.md`。
3. **§5.8 渠道×版本部署矩阵未纳入**：文档只有单个 published 指针，而 5.8 要 `agent_deployments(agent×channel→version)`。把"指针解析"做成可替换的一层，后续不返工。
4. **确定性 id 只做变量不够**：guideline id 也随机，`agent_states[-1].applied_guideline_ids`（`engine.py:2094`）跨 pod / 重载后失配 → 「已应用指南」记忆丢失、重复应用。`create_guideline(id=...)` 支持显式 id（`sdk.py:2728`），建议与变量一起做。
5. **`_apply_single_evaluation` 行为要写清**：只应用 `node_properties`、**完全忽略 `edge_properties`**；遇到未知 node 会 `read_node` 抛 `ItemNotFoundError`（`parlant/core/journeys.py:1354`）。因此"复用草稿评估给 published"必须做 node id 重映射 + 跳过缺失（也是 §3.1 中把它降级的原因之一）。
6. **collection proxy 无法从 hash 分辨 draft / published**：xxhash 不透明，指南哈希完全不含实例信息。doc15 的探针是"整体替换两个 collection"，不等于"按键路由"。实现需 `contextvars` 携带 instance/fingerprint（`create_task` 会继承上下文，可行），并覆盖 SDK 内部所有评估调用点。
7. **Mongo 侧迁移细节**：`(session_id, offset)` 索引现在**非唯一**（`CollectionIndex.unique` 默认 False，`sessions.py:941`），加唯一约束要先查重去重 + 幂等迁移；幂等键建议落 `metadata.request_id` 的稀疏唯一索引。
8. **SSE 轮询放大**：`PollingSessionListener` 每 250ms 一次 `list_events` + 一次 session 校验（`sessions.py:1522`），连接数 × pod 数线性放大 Mongo QPS，文档未给容量口径。
9. **LRU 推迟到 Phase 3 期间缺硬上限**：文档承认内存增长风险，但只有"监控"。建议 Phase 1 就加实例数上限 + 拒绝/告警兜底，避免 OOM。
10. **迁移与回退剧本缺失**：旧裸会话若续聊需改写 Mongo `session.agent_id`；Phase 0 变量修复对存量客户值的迁移；单 pod 兼容开关与灰度回退路径。
11. **范围不一致要同步**：`plan/阶段5 §5.7` 与 `doc13 P0` 仍写"发布 fan-out 到所有 pod + server 维护 pod 注册表"，doc14 已改为指针 + 按需加载、注册表可选；另外 §2.1 / §2.5 残留的 `desired_version/ack` 在无 fan-out 方案里没有消费者，属旧设计残留，建议删或说明用途。

---

## 5. 对文档 14 / 15 的修改清单

| 位置 | 修改 |
|---|---|
| 14 §1.2 | 新增第 9 条：remote 工具全局同名覆盖（`http_tools.py:73`）→ 多版本共存串配置，Phase 0 与变量同级修复 |
| 14 §2.3 | 补"旅程评估哈希是结构签名、内容盲（`journey_hash_stable.py`）"的前提与修复方案；明确本地 L1 也要按 fingerprint 隔离 |
| 14 §2.1 / §2.4 | 处理游标事实源改到 Mongo（session 字段或 `session_turns`），Redis 只做加速 |
| 14 §2.4 | 补 worker 并发度/信号量/背压；补 fencing（Mongo `processing_epoch` 条件写）；标注 FIFO 相对今天是行为变更 |
| 14 §2.4（SSE） | 改写"前端按既有 offset 续传"：需前端主动重连 + 新 offset，或服务端补 `id:` / `Last-Event-ID` |
| 14 §2.5 | 补 `list_loaded` 探测、`_release_draft_instance` 卸载、`variables/override` 在 LB 下的失效与处置；补消息落库搬 worker（改掉 SSE 旁路 + pending map） |
| 14 §2.2 / §2.3（发布） | **删"发布作业化/异步发布"**；改为 `load(wait_eval=true)` 同步等评估 + timeout ~120s + 发布锁 + 指针条件更新；草稿评估复用降为可选 |
| 14 §2.6 | 钉死 "ClusterIP 短连接 或 L7 LB"，说明 headless DNS / keep-alive 粘滞陷阱 |
| 14 §2.7 / §8 | 新增 `queue_wait_ms / lease_wait_ms / on_demand_load_ms / eval_wait_ms` 与端到端预算重定义 |
| 14 §2.1 / §2.5 | 删/说明残留的 `desired_version/ack` |
| 14 §5 / §6 | 决策 8 补"发布重置客户变量状态"的业务影响与可选缓解；§6 与新建 `docs/specs/runtime-multi-pod.md` 的 AC 编号对齐；Phase 1 加"实例数硬上限 + 告警" |
| 14 新增 § | §5.8 渠道×版本指针预留；迁移/回退剧本（旧裸会话 `session.agent_id` 改写、存量变量值、单 pod 兼容开关） |
| 15 §1.2 | MinioClient 代理 bug 影响面扩为现网（skills / artifacts / eval cache），单独立项修复 + 测试 |
| 15 §2.1 / §2.3 | 补"collection proxy 需 contextvars 区分 draft/published"；补"`_apply_single_evaluation` 只认 `node_properties` 且未知名抛错" |
| doc13 P0 / plan §5.7 | 与 doc14 对齐范围表述（指针 + 按需加载，注册表可选；不写全量 fan-out 为默认） |

---

## 6. 仍待确认项

1. 「十几秒完成全部评估」的测量口径：是否缓存未命中路径（改节点文案 / 新增指南后首次评估）？若是缓存命中测得，超时预算需重新评估；
2. 换模型后是否已把新模型加入 `EVAL_PROVEN_MODEL_MARKERS`（否则冷路径发布被护栏 blocked）；
3. 决策 5（FIFO 不打断）是否确认接受"现状会被打断"这一行为变更，以及是否需要开关灰度；
4. 决策 8（变量按版本不继承）是否确认接受"发布后客户状态清零"。

---

## 参考来源

- Redis `XAUTOCLAIM` 文档：https://redis.io/docs/latest/commands/xautoclaim/
- Kubernetes Service：https://kubernetes.io/docs/concepts/services-networking/service/
- Load balancing and scaling long-lived connections in Kubernetes：https://learnkube.com/kubernetes-long-lived-connections
- Why Headless Services Do Not Load-Balance Requests：https://oneuptime.com/blog/post/2026-08-15-client-side-headless-service-balancing/view
