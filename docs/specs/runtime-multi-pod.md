# runtime 多 pod / HA 规格（Phase 0 起始批次）

> 方案与设计依据：`docs/06-dev-process/14-runtime多pod-HA评估.md`。
> 本文件按 EARS 增量补充 Phase 0 验收标准；每条 AC 至少对应一个可执行测试。

## 范围（本批次）

1. MinIO/对象存储客户端无代理配置（评估缓存/技能/artifact 上传前置）；
2. 评估状态接口区分“未加载”与“已加载无旅程”；
3. ContextVariableStore 确定性变量 ID、幂等加载、保留客户值及旧变量兼容；
4. AgentLoader 重载不删除共享变量/客户值，仅清理已移除变量。

## 验收标准（EARS）

| AC 编号 | 验收标准 | 测试用例 |
|---|---|---|
| AC-MPOD-01 | WHERE 构造 `MinioClient`，THE SYSTEM SHALL 显式禁用系统代理（`proxies={}`），避免 macOS 系统代理劫持对象存储上传 | `parlant-agent-server/tests/test_minio_proxy.py::test_minio_client_disables_system_proxy__AC_MPOD_01` |
| AC-MPOD-02 | WHEN 查询未在 `eval_status` 登记的实例，THE SYSTEM SHALL 返回 `loaded=false`、`ready=false`；若实例已加载但无旅程（登记空 journeys），SHALL 返回 `loaded=true`、`ready=true`；存在 pending/failed 旅程时 SHALL `ready=false` | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_eval_status_unknown_vs_loaded__AC_MPOD_02` |
| AC-MPOD-03 | WHEN 同一变量名与同一 tag 集合（含实例 agent tag）被多次创建，THE SYSTEM SHALL 生成相同确定性 variable id，不重复插入变量定义，且更新元数据时保留已有客户值 | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_variable_deterministic_id_and_value_preserved__AC_MPOD_03` |
| AC-MPOD-04 | IF 存量变量使用旧随机 id 且 name/tag 与新定义一致，THEN THE SYSTEM SHALL 复用旧变量 id 与客户值（兼容迁移）；不同 tag 集合 SHALL 得到不同 id | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_legacy_variable_reused_and_tag_scoped__AC_MPOD_04` |
| AC-MPOD-05 | WHEN `AgentLoader.load` 重载实例，THE SYSTEM SHALL 以 `delete_variables=False` 清理 transient 实体，不删除共享 `ContextVariableStore` 变量/客户值；显式 unload/delete 时仍可删除变量 | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_loader_reload_keeps_shared_variables__AC_MPOD_05` |
| AC-MPOD-06 | WHERE 同一 remote 工具 id 被不同 agent 实例加载，THE SYSTEM SHALL 按实例命名空间隔离 ToolEntry/ToolId，后加载实例不得覆盖先加载实例的 URL/headers/variable_mappings | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_remote_tools_instance_isolated__AC_MPOD_06` |
| AC-MPOD-07 | WHEN `AgentLoader.load(..., wait_eval=True)` 被调用，THE SYSTEM SHALL 同步等待旅程/指南评估任务完成后再返回；`wait_eval=False` 保持后台评估不阻塞 | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_loader_wait_eval_awaits_tasks__AC_MPOD_07` |
| AC-MPOD-08 | WHEN server 发布/回滚调用 `load_agent(wait_eval=True)` 且返回 eval_status.ready=false（failed/blocked/pending），THE SYSTEM SHALL 抛 PublishError 且不写 published 状态、不清空草稿；ready=true 时正常落库 | `parlant-agent-server/tests/test_publish_wait_eval.py::test_publish_requires_ready_eval__AC_MPOD_08` |
| AC-MPOD-09 | WHERE 前端配置工具引用（关系/指南/旅程/变量），THE SYSTEM SHALL 统一使用 `ToolDef.id` 作为 canonical 引用并展示名称；runtime `resolve_tool` SHALL 按 id 解析（兼容旧 name 引用） | `parlant-agent-web/src/utils/toolRefs.test.ts::uses tool id as option value and shows name label__AC_MPOD_09`、`parlant-agent-runtime/tests/test_phase0_runtime.py::test_remote_tools_instance_isolated__AC_MPOD_06` |
| AC-MPOD-10 | WHEN 查询 runtime `/health` 或 `/internal/health`，THE SYSTEM SHALL 返回 pod_id、loaded_count（内部接口含 loaded 版本与 eval_summary）且不暴露 Mongo/Qdrant 连接串；WHEN 默认未显式允许示例降级且 server 不可达/无 published，THE SYSTEM SHALL 不加载示例定义；仅 fetch_failed 且显式 `RUNTIME_ALLOW_SAMPLE_FALLBACK=true` 才降级 | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_health_payload_and_sample_fallback_policy__AC_MPOD_10` |
| AC-MPOD-11 | WHEN 在全新 Python 进程中加载 runtime 入口（`import app.core; import app.main`），THE SYSTEM SHALL 不因 `app.core ↔ app.services` 循环导入而失败 | `parlant-agent-runtime/tests/test_phase0_runtime.py::test_runtime_entry_imports_without_cycle__AC_MPOD_11` |
| AC-MPOD-12 | WHEN 发布/回滚 Agent，THE SYSTEM SHALL 获取按 agent 的发布锁（同 agent 并发发布返回 409、Redis 不可用 503），以 `{agent_id}@{version}` 版本化实例调用 runtime `load(wait_eval=true)`，评估就绪后用 Mongo published 指针条件更新切换（冲突 409 不切指针/不删草稿）；成功后才清空 draft 槽 | `parlant-agent-server/tests/test_phase1_versioned.py::test_publish_versioned_pointer_and_lock__AC_MPOD_12` |
| AC-MPOD-13 | WHEN 任意 runtime pod 收到未加载实例的会话/处理请求，THE SYSTEM SHALL 在目标 pod 本地单飞按需拉取定义并加载（同实例并发只加载一次，实例数达上限拒绝）；server 不再用 `list_loaded` 判断加载/驱动发布/建会话，会话绑定版本化 `{agent_id}@{version}` 实例 | `parlant-agent-runtime/tests/test_phase1_runtime.py::test_registry_ensure_singleflight_and_capacity__AC_MPOD_13`、`parlant-agent-server/tests/test_phase1_versioned.py::test_session_uses_versioned_instance_without_list_loaded__AC_MPOD_13` |
| AC-MPOD-14 | WHEN 按客户维度覆盖变量，THE SYSTEM SHALL 在共享 Mongo `ContextVariableStore` 按 `agent:<instance_id>` tag 解析变量并 update_value（不要求实例已在某 pod 加载）；变量未创建且提供 ensure 时先按需加载再重试 | `parlant-agent-runtime/tests/test_phase1_runtime.py::test_variable_override_direct_shared_store__AC_MPOD_14` |
| AC-MPOD-15 | WHEN runtime 请求 server 内部实例定义端点：`{agent_id}@{version}` 返回该版本、`@draft` 返回草稿槽、裸 id 解析当前 published 指针、不存在返回 404；`/internal/published-agents` 返回 `instance_id` | `parlant-agent-server/tests/test_phase1_versioned.py::test_internal_instance_definition_endpoint__AC_MPOD_15` |
| AC-MPOD-16 | WHERE 已发布版本评估完成，THE SYSTEM SHALL 经 server 内部端点把内容寻址条目合并进 MinIO 共享快照（草稿 `draft:*` 条目不写入、checksum 校验、幂等合并）；任一新 pod 按需加载/启动时先拉取合并共享缓存，命中缓存不重复调用 LLM 评估 | `parlant-agent-server/tests/test_phase2_eval_cache.py::test_eval_cache_snapshot_merge_and_draft_filter__AC_MPOD_16`、`parlant-agent-runtime/tests/test_phase2_eval_cache.py::test_shared_cache_pull_and_upload__AC_MPOD_16` |
| AC-MPOD-17 | WHERE 草稿 `@draft` 加载，THE SYSTEM SHALL 用 `draft:{agent_id}:{fingerprint}` 前缀隔离本地评估缓存键并写入 Redis 短 TTL 缓存（不写 MinIO），同 fingerprint 跨 pod 可复用；草稿内容变化得到新 fingerprint/新缓存键 | `parlant-agent-runtime/tests/test_phase2_eval_cache.py::test_draft_cache_namespace_and_redis_roundtrip__AC_MPOD_17` |
| AC-MPOD-18 | WHEN 任意 pod 查询实例评估状态，THE SYSTEM SHALL 合并本地状态与 Redis 共享状态（非 pending 优先）；未加载实例不误报 ready；评估开始/完成/失败/blocked 时写入共享状态，卸载时删除 | `parlant-agent-runtime/tests/test_phase2_eval_cache.py::test_eval_status_shared_merge__AC_MPOD_18`、`parlant-agent-runtime/tests/test_phase0_runtime.py::test_eval_status_unknown_vs_loaded__AC_MPOD_02` |
| AC-MPOD-19 | WHEN 并发写会话事件，THE SYSTEM SHALL 用 Mongo 原子计数器分配唯一单调 offset 并迁移 `(session_id, offset)` 唯一索引（有重复则告警跳过）；同会话同 request_id 客户 message 重试 SHALL 返回既有事件不重复插入 | `parlant-agent-runtime/tests/test_phase3_session.py::test_event_idempotency_and_fencing_patch__AC_MPOD_19` |
| AC-MPOD-20 | WHEN 会话收到客户消息，THE SYSTEM SHALL 通过 Redis Streams 唤醒 worker，持会话租约（SET NX PX + 续期 + token 释放）按 Mongo `processed_offset` 逐条 FIFO 处理并 drain 后续消息；同会话串行、不同会话并行；失败按重试上限/DLQ 跳过且不丢后续消息 | `parlant-agent-runtime/tests/test_phase3_session.py::test_worker_drain_fifo_and_failure_dlq__AC_MPOD_20` |
| AC-MPOD-21 | IF 处理者 epoch 过期（fencing 失败），THEN THE SYSTEM SHALL 拒绝 session 写入与游标推进并停止处理；处理期间 Fencing/游标推进条件更新失败即停 | `parlant-agent-runtime/tests/test_phase3_session.py::test_worker_stops_on_fencing_failure__AC_MPOD_21`、`parlant-agent-runtime/tests/test_phase3_session.py::test_event_idempotency_and_fencing_patch__AC_MPOD_19` |
| AC-MPOD-22 | WHERE 同一会话跨 pod 触发 journey_node_counter，THE SYSTEM SHALL 通过 Redis INCR 连续计数（Redis 不可用降级内存并告警）；WHERE FIFO 开启，引擎在当前轮 SHALL 只看到 <= turn_boundary_offset 的客户消息 | `parlant-agent-runtime/tests/test_phase3_session.py::test_counter_redis_and_boundary_filter__AC_MPOD_22` |
| AC-MPOD-23 | WHEN SSE 连接断开（onerror），THE SYSTEM SHALL 主动关闭旧 EventSource 并用最新已消费 offset 重建连接（Simulate / Console / widget frame），避免原生自动重连复用旧 min_offset 重放旧 status/handoff | `parlant-agent-web/src/utils/sse.test.ts::reconnects with latest offset after error__AC_MPOD_23` |
| AC-MPOD-24 | WHEN runtime worker 完成一轮处理，THE SYSTEM SHALL 把本轮新增 ai_agent 消息（含 preamble/回复，关联该轮 request_id）经 server 内部 ledger 端点幂等落 session_messages，不依赖 SSE 连接/旁路；server 移除 session 级 `_pending_requests` | `parlant-agent-runtime/tests/test_phase3_session.py::test_worker_ledger_push__AC_MPOD_24`、`parlant-agent-server/tests/test_phase4_ledger_multireplica.py::test_ingest_ledger_idempotent__AC_MPOD_24` |
| AC-MPOD-25 | WHERE server 多副本启动恢复后台任务，THE SYSTEM SHALL 仅回收租约不存在/过期的诊断与仿真任务，租约仍由其它副本持有的任务不标记失败；任务执行期间周期续期、结束释放 | `parlant-agent-server/tests/test_phase4_ledger_multireplica.py::test_recover_only_expired_leases__AC_MPOD_25` |
| AC-MPOD-26 | WHERE 双 runtime 容器 + Nginx L7 LB + 共享 Redis/Mongo 部署，THE SYSTEM SHALL 发布仅加载目标 pod（不默认全量 fan-out）、另一 pod 收到请求时按需加载并命中共享评估缓存；同会话跨 pod 串行 FIFO、消息 ledger 完整落库；停止任一 runtime pod 后 Nginx 被动故障转移且恢复后可重新分发 | `parlant-agent-runtime/tests/test_phase1_runtime.py::test_registry_ensure_singleflight_and_capacity__AC_MPOD_13`、`parlant-agent-runtime/tests/test_phase2_eval_cache.py::test_shared_cache_pull_and_upload__AC_MPOD_16`、`parlant-agent-runtime/tests/test_phase3_session.py::test_worker_drain_fifo_and_failure_dlq__AC_MPOD_20`、`docs/06-dev-process/15-多pod前置验证记录.md`（双容器 E2E 实录） |
| AC-MPOD-27 | WHEN 同一 pod 已加载 `{agent_id}@draft` 后草稿定义变更（fingerprint 变化），THE SYSTEM SHALL 拉取最新定义并自动重载该草稿实例（沿用缓存名/变量隔离语义），且评估状态按 `draft_fingerprint` 隔离键读写，旧草稿 completed 不误放行新草稿门禁；fingerprint 未变则复用不重载 | `parlant-agent-runtime/tests/test_phase1_runtime.py::test_draft_fingerprint_change_reloads__AC_MPOD_27`、`parlant-agent-server/tests/test_phase1_versioned.py::test_draft_session_gate_uses_draft_fingerprint__AC_MPOD_27` |

## 边界/错误/兼容检查点

- 变量 store 远端/列表失败不能阻断加载（保持 best-effort，失败仅告警）；
- 确定性 ID 计算必须包含 name 与排序后的 tags，确保 draft/published 通过 `agent:<instance_id>` tag 隔离；
- 兼容旧随机 id 变量：只按 name + 精确 tag 集合匹配，避免跨 Agent/跨版本误复用。
