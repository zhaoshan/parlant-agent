# 自动仿真（客户模拟器 · 对练）规格

> 状态：2026-12-24 实施（阶段6）。范围：parlant-agent-server 后台仿真执行器 + parlant-agent-web `/auto-sim` 页面。
> 设计稿：`design/agentstudio/06-auto-simulation.html`；旧计划见 `plan/阶段6-自动仿真与对话测试.md`。

## 1. 目标

为同一个业务 Agent 配置**客户模拟器（Customer Persona Agent）**脚本：给定客户调性/画像、场景背景、
对话目标与结束条件，由独立 LLM 扮演客户，与业务 Agent 进行多轮自动对话（对练），逐轮生成客户消息、
等待业务 Agent 回复，直到客户模拟器判断结束或达到最大轮次。每次执行产出可回看的完整多轮历史，
每轮 Agent 回复可跳转 Langfuse 链路，并写入现有会话台账/消息历史（`source=auto_sim`）。

## 2. 核心概念

- **仿真脚本（sim_config）**：归属当前 Agent（接口路径按 `agent_id` 作用域，表单不填 AgentId）。
  字段：`name`、`description`、`persona`（客户调性/画像，必填）、`scenario`（背景）、
  `goals`（对话目标/策略）、`end_condition`（结束条件）、`opening_message`（可选首句）、
  `customer_name`、`customer_id`（可选固定客户 id；留空则每次 run 生成独立客户）、
  `variables`（按变量名做客户维度覆盖，同模拟对话弹窗语义）、`mode`（`published`/`draft`）、
  `max_turns`、`turn_timeout_seconds`。
  支持 CRUD、可多次执行；删除脚本不删除历史执行记录（run 保存脚本快照）。
- **执行记录（sim_run）**：一次仿真执行。状态机 `pending → running → completed | failed | stopped`；
  绑定 `session_id`/`customer_id`/`mode`，保存逐轮 `turns`、`end_reason`、`error`、`progress`。
- **客户模拟器 LLM**：独立配置 `SIM_LLM_*`（OpenAI 兼容 `/chat/completions`，与对话/评估/诊断模型解耦）。
  每轮输入脚本 + 历史对话 + 最新 Agent 回复，严格 JSON 输出：
  `{action: "ask"|"end", message: "...", reason: "...", end_reason: "..."}`。
- **会话复用**：建客户（幂等）→ 按脚本变量覆盖 → `SessionService.create_session(source=auto_sim, mode)` →
  每轮 `SessionService.post_event` 发送客户消息（记 `session_messages`，携带 `request_id`）→
  轮询 runtime 事件收集本轮全部 `ai_agent` 消息（一轮可能有多条/preamble），直到
  `status=ready` 且 `data.stage=completed`（本轮结束的权威信号）才汇总记录（落 `session_messages`、记录 `trace_id`）→ 模拟器决定下一轮。
  结束/失败/停止时关闭会话台账。
- **执行器**：`SimulationService` 后台 asyncio 任务；启动时 `recover_interrupted` 把遗留 active run 标
  `failed`（可重跑）；`stop` 写 `stop_requested` 并取消本进程任务（多副本下其他副本由 stop 标记在轮次边界收敛）。

## 3. 数据模型（MySQL，`ensure_schema` 幂等建表）

`sim_configs`：`id(simcfg_*)`、`agent_id`、`name`、`description`、`customer_name`、`customer_id`、
`persona`、`scenario`、`goals`、`end_condition`、`opening_message`、`variables(JSON)`、`mode`、
`max_turns`、`turn_timeout_seconds`、`created_by`、`created_at`、`updated_at`。

`sim_runs`：`id(simrun_*)`、`agent_id`、`config_id`、`config_snapshot(JSON)`、`status`、`stop_requested`、
`session_id`、`customer_id`、`mode`、`turn_count`、`max_turns`、`turns(JSON)`、`end_reason`、`error`、
`progress(JSON)`、`requested_by`、`started_at`、`finished_at`、`created_at`、`updated_at`。

## 4. API

均按 `agent_id` 作用域；读接口 `SESSION_READ`，写接口 `SESSION_SEND`（复用会话权限点，不改 IAM）。

- `GET /api/agents/{agent_id}/sim-configs?limit=&offset=` → `{configs, count}`
- `POST /api/agents/{agent_id}/sim-configs` → 脚本（201）
- `GET /api/agents/{agent_id}/sim-configs/{config_id}`
- `PUT /api/agents/{agent_id}/sim-configs/{config_id}`
- `DELETE /api/agents/{agent_id}/sim-configs/{config_id}` → `{deleted, config_id}`
- `POST /api/agents/{agent_id}/sim-configs/{config_id}/runs` → `{run}`（202，后台执行）
- `GET /api/agents/{agent_id}/sim-runs?config_id=&status=&limit=&offset=` → `{runs, count}`（不含 turns）
- `GET /api/agents/{agent_id}/sim-runs/{run_id}` → `{run, messages}`（detail 含 turns + 会话消息）
- `POST /api/agents/{agent_id}/sim-runs/{run_id}/stop` → `{run}`

校验：`name`/`persona` 必填；`max_turns` 1~30；`turn_timeout_seconds` 0~600（0=系统默认）；
`customer_id` 匹配 `^[A-Za-z0-9_.:@-]{1,64}$`；`mode ∈ {published,draft}`；`variables` 为 JSON 对象。
跨 Agent 访问 config/run 返回 404（不泄露存在性）。

## 5. 验收标准（EARS）

- **AC-SIM-01** WHEN 用户在当前 Agent 下创建/更新/删除仿真脚本，THE SYSTEM SHALL 校验必填与字段范围，
  持久化并按 `agent_id` 隔离；IF 跨 Agent 访问脚本，THEN THE SYSTEM SHALL 返回 404。
- **AC-SIM-02** WHEN 用户发起仿真执行，THE SYSTEM SHALL 创建 `sim_run`（pending）并后台启动；
  IF 未配置 SIM_LLM，THEN THE SYSTEM SHALL 返回 503 且不创建 run。
- **AC-SIM-03** WHEN 后台执行开始，THE SYSTEM SHALL 确保客户存在（固定 customer_id 或每次 run 生成独立 id），
  按脚本 `variables` 覆盖客户级变量，并以 `source=auto_sim`、指定 `mode` 建会话，返回 run 记录 `session_id`。
- **AC-SIM-04** WHEN 生成客户消息，THE SYSTEM SHALL 使用 `opening_message`（首轮若配置）或调用
  SIM_LLM 依据 `persona/scenario/goals/end_condition` + 历史对话 + 最新 Agent 回复输出严格 JSON；
  IF 模拟器输出非法 JSON/非法 action/ask 缺 message，THEN THE SYSTEM SHALL 重试一次（有界）后仍失败则 run=failed。
- **AC-SIM-05** WHEN 每轮客户消息发送后，THE SYSTEM SHALL 通过 `SessionService.post_event` 记录客户消息，
  轮询 runtime 事件收集本轮全部 `ai_agent` 消息（带 `request_id`），**等待 `status=ready` 且
  `data.stage=completed`（多轮回复全部完成）** 后才汇总消息文本与 `trace_id`，把该轮加入 run.turns；
  `ai_agent` 消息含 `[[HUMAN_HANDOFF]]` 时以 `end_reason=handoff` 结束。
- **AC-SIM-06** WHEN 达到 `max_turns` 或模拟器返回 `action=end`，THE SYSTEM SHALL 正常结束 run
  （`completed`，`end_reason=max_turns|customer_end`）并关闭会话台账。
- **AC-SIM-07** WHEN 用户请求停止执行（或服务重启恢复），THE SYSTEM SHALL 将 run 置为 `stopped`
  （停止标记/取消任务；重启遗留 active run 标 `failed` 并记录原因），并关闭已建会话。
- **AC-SIM-08** WHEN 单轮等待 Agent 回复超过 `turn_timeout_seconds`（或系统默认），THE SYSTEM SHALL 以
  `failed` 记录 `turn_timeout` 错误，保留已完成轮次供回看。
- **AC-SIM-09** WHEN 前端打开「自动仿真」页面，THE SYSTEM SHALL 展示当前 Agent 的脚本列表、执行记录、
  新建/编辑表单、运行/停止按钮，并以轮次对话展示客户消息、Agent 消息（含 trace 链接）与结束原因；
  空态/加载态/错误态可读，轮询活跃执行并在页面卸载时清理定时器。

## 6. AC → 测试映射

| AC | 测试 |
|---|---|
| AC-SIM-01 | `parlant-agent-server/tests/test_auto_simulation.py::test_config_crud_and_agent_scope__AC_SIM_01` |
| AC-SIM-02 | `test_start_run_requires_llm_and_creates_pending__AC_SIM_02` |
| AC-SIM-03 | `test_run_creates_customer_session_with_variables_and_mode__AC_SIM_03` |
| AC-SIM-04 | `test_simulator_json_validation_and_retry__AC_SIM_04` |
| AC-SIM-05 | `test_run_loop_records_turns_and_trace__AC_SIM_05` |
| AC-SIM-06 | `test_run_ends_on_max_turns_and_customer_end__AC_SIM_06` |
| AC-SIM-07 | `test_stop_and_recover_interrupted__AC_SIM_07` |
| AC-SIM-08 | `test_turn_timeout_failed_keeps_turns__AC_SIM_08` |
| AC-SIM-09 | `parlant-agent-web/src/pages/AutoSim.test.tsx` |

## 7. 配置（server `.env`）

```
SIM_LLM_MODEL_NAME=openai/<model>
SIM_LLM_BASE_URL=https://<endpoint>/v1
SIM_LLM_API_KEY=
SIM_LLM_TIMEOUT_SECONDS=60
SIM_LLM_MAX_TOKENS=1200
SIM_TURN_TIMEOUT_SECONDS=120
SIM_MAX_TURNS_LIMIT=30
SIM_EVENT_POLL_SECONDS=2
```

## 8. 边界与后续

- v1 不接自动诊断/评估打分；执行记录可跳观测页人工查看链路。
- 固定 `customer_id` 共享客户级变量覆盖，适合复现同一客户；需要隔离时留空。
- 人工转交（`[[HUMAN_HANDOFF]]`）视为本轮结束原因 `handoff`，不继续自动对练（等待人工不在自动仿真范围）。
- 多 pod：run/config 状态全在 MySQL；stop 标记跨副本在轮次边界生效；任务执行进程内取消仅本副本即时。
