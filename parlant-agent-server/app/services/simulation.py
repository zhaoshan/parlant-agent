"""自动仿真服务（阶段6）：客户模拟器（对练）后台执行器。

流程（每个 run 一个 asyncio 后台任务）：
1. `start_run`：取脚本快照 → 建 `sim_runs(pending)` → 后台 `_run`。
2. `_run`：建/复用客户（固定 customer_id 或本次独立 id）→ 按脚本 `variables` 做客户级覆盖 →
   `SessionService.create_session(source=auto_sim, mode)` → 循环：
   - 首轮可用 `opening_message`，否则调用客户模拟器 LLM（严格 JSON：action=ask|end）；
   - `SessionService.post_event` 发送客户消息（落 session_messages、携带 request_id）；
   - 轮询 runtime 事件等待 `ai_agent` 消息完成（record_agent_message 落库，取 trace_id）；
   - 命中 `[[HUMAN_HANDOFF]]` 结束（end_reason=handoff）；达到 max_turns 或模拟器 end 结束；
   - 每轮更新 run.turns / turn_count / progress。
3. 结束/失败/停止统一 `_finish` 并关闭会话台账；服务启动 `recover_interrupted` 收敛遗留 active run。
4. `stop_run`：DB 写 stop_requested（跨副本轮次边界生效）+ 取消本进程任务（即时）。

客户模拟器 LLM 复用 OpenAI 兼容 `/chat/completions`（独立配置 SIM_LLM_*），支持构造注入 `llm_call`
用于离线测试。对被测 Agent 对话链路零侵入（仅走既有 server→runtime 会话代理能力）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx

from app.boundary import RuntimeClient
from app.config import Settings
from app.models.simulation import SimConfigBody
from app.repository.simulation_repository import (
    ACTIVE_RUN_STATUSES,
    SimConfigRepository,
    SimRunRepository,
)
from app.services.sessions import SessionService
from app.utils.log_format import log_error, log_info, log_warning

logger = logging.getLogger(__name__)

HANDOFF_MARKER = "[[HUMAN_HANDOFF]]"
_SIMULATOR_PROMPT = """你是一个「客户模拟器」（Customer Persona Agent），用于与业务客服 Agent 进行多轮对练。
你必须始终扮演下面定义的客户角色：保持客户调性与目标，不要跳出角色、不要替业务 Agent 回答、
不要解释你是 AI。根据客户调性/背景/目标/结束条件，结合已有对话与业务 Agent 最新回复，决定下一步：
- action="ask"：继续以客户身份发送一条自然、口语化的消息（message 必填，一轮只发一条）；
- action="end"：对话目标已达成或按结束条件应停止（message 可留空，end_reason 简短说明）。
是否结束必须保守判断：
- 只要业务 Agent 正在询问客户问题（如“是否继续”“想了解哪一款”“是否确认购买”“还需要什么”），
  或对话目标/结束条件尚未明确完成，且客户没有明确拒绝，就必须返回 action="ask" 直接接话回答问题，
  不能 action="end"。
- 只有明确满足结束条件、且没有需要客户回应的未决问题时，才返回 action="end"。
严格只输出一个 JSON 对象，不要 markdown 代码块、不要额外文字：
{"action":"ask|end","message":"客户下一句话","reason":"简短理由","end_reason":"结束时填写"}"""


class SimulationError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class _StopRequested(Exception):
    """内部：轮询期间检测到 stop_requested。"""


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _trunc(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "…"


def parse_simulator_response(content: str) -> dict[str, Any]:
    """解析客户模拟器严格 JSON 输出并校验字段（非法即 SimulationError 502）。"""
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    parsed: Any = None
    try:
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001 - 尝试从文本中提取首个 JSON 对象
        start = text.find("{")
        if start >= 0:
            try:
                parsed, _ = json.JSONDecoder().raw_decode(text[start:])
            except Exception:  # noqa: BLE001
                parsed = None
    if not isinstance(parsed, dict):
        raise SimulationError(502, "客户模拟器返回内容不是合法 JSON 对象")
    action = str(parsed.get("action") or "").strip().lower()
    if action not in ("ask", "end"):
        raise SimulationError(502, "客户模拟器返回非法 action（需为 ask 或 end）")
    message = str(parsed.get("message") or "").strip()
    if action == "ask" and not message:
        raise SimulationError(502, "客户模拟器 action=ask 但 message 为空")
    payload = {
        "action": action,
        "message": message[:4000] if action == "ask" else "",
        "reason": str(parsed.get("reason") or "").strip()[:500],
        "end_reason": str(parsed.get("end_reason") or "").strip()[:200],
    }
    return payload


def build_simulator_prompts(
    config: dict[str, Any],
    turns: list[dict[str, Any]],
    turn_index: int,
) -> tuple[str, str]:
    """构造客户模拟器 system/user prompt（历史截断：最近 12 轮、单条 1500 字）。"""
    history = [
        {
            "turn": t.get("turn_index"),
            "customer": _trunc(t.get("customer_message") or "", 1500),
            "agent": _trunc(t.get("agent_message") or "", 1500),
        }
        for t in turns[-12:]
    ]
    payload = {
        "customer": {
            "name": config.get("customer_name") or "客户",
            "persona": _trunc(config.get("persona") or "", 4000),
            "scenario": _trunc(config.get("scenario") or "", 4000),
            "goals": _trunc(config.get("goals") or "", 4000),
            "end_condition": _trunc(config.get("end_condition") or "", 2000),
        },
        "turn_index": turn_index,
        "history": history,
        "last_agent_reply": _trunc(turns[-1].get("agent_message") or "", 3000) if turns else "",
        "instruction": (
            f"现在请生成第 {turn_index} 轮客户消息（历史为空时给出客户的第一句话）。"
            "如果业务 Agent 刚提出问题或等待您确认，请直接回答它并返回 action=ask；"
            "只有明确满足结束条件且没有未决问题时，才返回 action=end。"
        ),
    }
    return _SIMULATOR_PROMPT, json.dumps(payload, ensure_ascii=False)


def build_config_snapshot(cfg: dict[str, Any], max_turns: int) -> dict[str, Any]:
    """构造可 JSON 序列化的脚本快照（仅执行所需字段，排除仓储时间戳）。"""
    return {
        "id": cfg.get("id"),
        "name": cfg.get("name"),
        "description": cfg.get("description"),
        "customer_name": cfg.get("customer_name"),
        "customer_id": cfg.get("customer_id"),
        "persona": cfg.get("persona") or "",
        "scenario": cfg.get("scenario") or "",
        "goals": cfg.get("goals") or "",
        "end_condition": cfg.get("end_condition") or "",
        "opening_message": cfg.get("opening_message"),
        "variables": cfg.get("variables") or {},
        "mode": cfg.get("mode") or "published",
        "max_turns": max_turns,
        "turn_timeout_seconds": int(cfg.get("turn_timeout_seconds") or 0),
    }


def is_turn_complete_event(event: dict[str, Any]) -> bool:
    """业务 Agent 本轮全部回复完成的权威信号：status=ready 且 data.stage=completed。

    Parlant 一轮可能产生多条 ai_agent 消息（含 preamble / 多段回复），每条消息后可能先发
    `ready`（stage 为空），只有引擎消息生成全部结束时才发 `ready + stage=completed`。
    """
    if event.get("kind") != "status" or event.get("source") != "ai_agent":
        return False
    data = event.get("data") or {}
    if data.get("status") != "ready":
        return False
    inner = data.get("data")
    return isinstance(inner, dict) and inner.get("stage") == "completed"


def extract_agent_event(event: dict[str, Any]) -> tuple[str, bool]:
    """从 runtime ai_agent 消息事件提取文本与是否完成（chunks 末尾 None 即完成）。"""
    data = event.get("data") or {}
    chunks = data.get("chunks")
    if isinstance(chunks, list):
        text = "".join(c for c in chunks if isinstance(c, str))
        return text, bool(chunks) and chunks[-1] is None
    return str(data.get("message") or ""), True


class SimulationService:
    def __init__(
        self,
        config_repo: SimConfigRepository,
        run_repo: SimRunRepository,
        sessions: SessionService,
        runtime: RuntimeClient,
        settings: Settings,
        *,
        llm_call: Callable[[str, str], Awaitable[str]] | None = None,
        lease_manager: Any | None = None,
    ) -> None:
        self._configs = config_repo
        self._runs = run_repo
        self._sessions = sessions
        self._runtime = runtime
        self._settings = settings
        self._llm_call = llm_call
        self._lease = lease_manager
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    # ------------------------------------------------------------ 脚本 CRUD
    async def list_configs(
        self, agent_id: str, *, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        rows = await self._configs.list_by_agent(agent_id, limit=limit, offset=offset)
        return {"configs": rows, "count": len(rows)}

    async def get_config(self, agent_id: str, config_id: str) -> dict[str, Any]:
        row = await self._configs.get(agent_id, config_id)
        if not row:
            raise SimulationError(404, f"仿真脚本不存在：{config_id}")
        return row

    async def create_config(
        self, agent_id: str, body: SimConfigBody, *, operator: str | None = None
    ) -> dict[str, Any]:
        data = body.model_dump()
        data["created_by"] = operator
        return await self._configs.create(agent_id, data)

    async def update_config(
        self, agent_id: str, config_id: str, body: SimConfigBody
    ) -> dict[str, Any]:
        row = await self._configs.update(agent_id, config_id, body.model_dump())
        if not row:
            raise SimulationError(404, f"仿真脚本不存在：{config_id}")
        return row

    async def delete_config(self, agent_id: str, config_id: str) -> dict[str, Any]:
        deleted = await self._configs.delete(agent_id, config_id)
        if not deleted:
            raise SimulationError(404, f"仿真脚本不存在：{config_id}")
        return {"deleted": True, "config_id": config_id}

    # ------------------------------------------------------------ 执行记录查询
    async def list_runs(
        self,
        agent_id: str,
        *,
        config_id: str | None = None,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        rows = await self._runs.list_by_agent(
            agent_id,
            config_id=config_id,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )
        items = [
            {k: v for k, v in r.items() if k not in ("turns",)}
            for r in rows
        ]
        return {"runs": items, "count": len(items)}

    async def get_run(self, agent_id: str, run_id: str) -> dict[str, Any]:
        row = await self._runs.get(agent_id, run_id)
        if not row:
            raise SimulationError(404, f"仿真执行不存在：{run_id}")
        messages: list[dict[str, Any]] = []
        session_id = row.get("session_id")
        if session_id:
            try:
                messages = (await self._sessions.get_messages(str(session_id))).get("messages", [])
            except Exception as exc:  # noqa: BLE001 - 消息查询失败不影响 run 详情
                log_warning(logger, "auto-sim", f"读取会话消息失败 run={run_id} session={session_id}: {type(exc).__name__}")
        return {"run": row, "messages": messages}

    # ------------------------------------------------------------ 启停 / 恢复
    def llm_configured(self) -> bool:
        if self._llm_call is not None:
            return True
        return bool(
            (self._settings.sim_llm_model or "").strip()
            and (self._settings.sim_llm_base_url or "").strip()
        )

    async def start_run(
        self, agent_id: str, config_id: str, *, requested_by: str | None = None
    ) -> dict[str, Any]:
        cfg = await self.get_config(agent_id, config_id)
        if not self.llm_configured():
            raise SimulationError(
                503,
                "未配置客户模拟模型：请在 server .env 设置 SIM_LLM_MODEL_NAME / "
                "SIM_LLM_BASE_URL / SIM_LLM_API_KEY",
            )
        limit = int(self._settings.sim_max_turns_limit or 30)
        max_turns = max(1, min(int(cfg.get("max_turns") or 8), limit))
        snapshot = build_config_snapshot(cfg, max_turns)
        run = await self._runs.create(
            agent_id,
            {
                "config_id": config_id,
                "config_snapshot": snapshot,
                "status": "pending",
                "mode": cfg.get("mode") or "published",
                "max_turns": max_turns,
                "progress": {"stage": "queued", "turn": 0, "max_turns": max_turns},
                "requested_by": requested_by,
            },
        )
        task = asyncio.create_task(
            self._run(agent_id, run["id"], snapshot), name=f"auto-sim-{run['id']}"
        )
        self._tasks[run["id"]] = task
        task.add_done_callback(partial(self._on_task_done, run["id"]))
        log_info(logger, "auto-sim", f"启动仿真 run={run['id']} agent={agent_id} config={config_id} max_turns={max_turns}")
        return run

    def _on_task_done(self, run_id: str, _task: asyncio.Task[Any]) -> None:
        self._tasks.pop(run_id, None)

    async def stop_run(self, agent_id: str, run_id: str) -> dict[str, Any]:
        row = await self._runs.get(agent_id, run_id)
        if not row:
            raise SimulationError(404, f"仿真执行不存在：{run_id}")
        if row["status"] not in ACTIVE_RUN_STATUSES:
            return row
        await self._runs.request_stop(agent_id, run_id)
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
        await asyncio.sleep(0)
        current = await self._runs.get(agent_id, run_id)
        if current and current["status"] in ACTIVE_RUN_STATUSES:
            current = await self._runs.update(
                run_id,
                {
                    "status": "stopped",
                    "end_reason": "stopped",
                    "finished_at": _utcnow(),
                    "progress": {**(current.get("progress") or {}), "stage": "stopped"},
                },
            )
            await self._close_session_best_effort(current.get("session_id") if current else None)
        log_info(logger, "auto-sim", f"停止仿真 run={run_id} by={agent_id}")
        return current or row

    async def recover_interrupted(self) -> int:
        """仅回收租约已不存在的遗留执行（多副本下不误杀其它副本的活跃仿真）。"""
        if self._lease is None or not getattr(self._lease, "enabled", False):
            return await self._runs.fail_interrupted()
        active = await self._runs.list_active_ids()
        stale = [
            rid for rid in active if not await self._lease.is_leased("sim", rid)
        ]
        return await self._runs.fail_interrupted_ids(stale)

    # ------------------------------------------------------------ 后台执行
    async def _run(self, agent_id: str, run_id: str, cfg: dict[str, Any]) -> None:
        if self._lease is not None and getattr(self._lease, "enabled", False):
            async with self._lease.hold("sim", run_id):
                await self._run_impl(agent_id, run_id, cfg)
            return
        await self._run_impl(agent_id, run_id, cfg)

    async def _run_impl(self, agent_id: str, run_id: str, cfg: dict[str, Any]) -> None:
        session_id: str | None = None
        try:
            session_id = await self._run_inner(agent_id, run_id, cfg)
        except _StopRequested:
            await self._finish(agent_id, run_id, status="stopped", end_reason="stopped")
        except asyncio.CancelledError:
            try:
                await self._mark_stopped(agent_id, run_id)
            except Exception as exc:  # noqa: BLE001 - 取消失败不掩盖 CancelledError
                log_warning(logger, "auto-sim", f"取消后标记停止失败 run={run_id}: {type(exc).__name__}")
            raise
        except Exception as exc:  # noqa: BLE001 - 执行失败落 run.failed，不抛到事件循环
            log_error(logger, "auto-sim", f"仿真执行失败 run={run_id}: {type(exc).__name__}: {str(exc)[:300]}")
            await self._finish(
                agent_id,
                run_id,
                status="failed",
                end_reason="error",
                error=f"{type(exc).__name__}: {exc}"[:2000],
            )
        finally:
            if not session_id:
                try:
                    row = await self._runs.get(agent_id, run_id)
                    session_id = row.get("session_id") if row else None
                except Exception as exc:  # noqa: BLE001 - 回查会话 id 失败只记录
                    log_warning(logger, "auto-sim", f"回查仿真会话失败 run={run_id}: {type(exc).__name__}")
            if session_id:
                await self._close_session_best_effort(session_id)

    async def _run_inner(
        self, agent_id: str, run_id: str, cfg: dict[str, Any]
    ) -> str | None:
        max_turns = int(cfg.get("max_turns") or 8)
        await self._runs.update(
            run_id,
            {
                "status": "running",
                "started_at": _utcnow(),
                "progress": {"stage": "creating_session", "turn": 0, "max_turns": max_turns},
            },
        )
        customer_id = cfg.get("customer_id") or f"sim_{run_id}"
        customer_name = str(cfg.get("customer_name") or "仿真客户")
        await self._sessions.create_customer(
            customer_name,
            customer_id=customer_id,
            metadata={"source": "auto_sim", "sim_config_id": cfg.get("id"), "sim_run_id": run_id},
            tags=["auto_sim"],
        )
        variables = cfg.get("variables") or None
        created = await self._sessions.create_session(
            agent_id,
            customer_id,
            user_id=customer_id,
            title=f"仿真 · {cfg.get('name') or cfg.get('id')}",
            source="auto_sim",
            mode=str(cfg.get("mode") or "published"),
            variables=variables if isinstance(variables, dict) else None,
        )
        session = created.get("session") if isinstance(created, dict) else None
        session_id = str((session or {}).get("id") or "")
        if not session_id:
            raise RuntimeError("创建仿真会话失败：未返回 session id")
        await self._runs.update(
            run_id,
            {
                "session_id": session_id,
                "customer_id": customer_id,
                "progress": {"stage": "session_ready", "turn": 0, "max_turns": max_turns},
            },
        )
        await self._check_stop(agent_id, run_id)

        turns: list[dict[str, Any]] = []
        last_offset = 0
        turn_timeout = int(cfg.get("turn_timeout_seconds") or 0) or int(
            self._settings.sim_turn_timeout_seconds or 120
        )
        turn_index = 0
        while True:
            await self._check_stop(agent_id, run_id)
            if turn_index == 0 and cfg.get("opening_message"):
                decision: dict[str, Any] = {
                    "action": "ask",
                    "message": str(cfg["opening_message"]),
                    "reason": "opening_message",
                    "end_reason": "",
                }
            else:
                await self._runs.update(
                    run_id,
                    {
                        "progress": {
                            "stage": "generating_customer",
                            "turn": turn_index,
                            "max_turns": max_turns,
                        }
                    },
                )
                decision = await self._simulator_next(agent_id, run_id, cfg, turns, turn_index + 1)
                await self._check_stop(agent_id, run_id)
            if decision["action"] == "end":
                await self._finish(
                    agent_id,
                    run_id,
                    status="completed",
                    end_reason="customer_end",
                    progress_stage="completed",
                )
                return session_id

            customer_message = str(decision["message"])
            request_id = str(uuid.uuid4())
            turn_index += 1
            payload = {
                "kind": "message",
                "source": "customer",
                "message": customer_message,
                "metadata": {
                    "request_id": request_id,
                    "user_id": customer_id,
                    "user_name": customer_name,
                },
            }
            event = await self._sessions.post_event(session_id, payload)
            offset = event.get("offset") if isinstance(event, dict) else None
            if isinstance(offset, int):
                last_offset = max(last_offset, offset + 1)
            await self._runs.update(
                run_id,
                {
                    "progress": {
                        "stage": "waiting_agent",
                        "turn": turn_index,
                        "max_turns": max_turns,
                    }
                },
            )
            reply, last_offset = await self._wait_for_agent_reply(
                agent_id, run_id, session_id, last_offset, turn_timeout, request_id=request_id
            )
            if reply is None:
                turns.append(
                    {
                        "turn_index": turn_index,
                        "request_id": request_id,
                        "customer_message": customer_message,
                        "customer_reason": decision.get("reason") or "",
                        "agent_message": "",
                        "trace_id": None,
                        "status": "timeout",
                    }
                )
                await self._runs.update(run_id, {"turns": turns, "turn_count": len(turns)})
                await self._finish(
                    agent_id,
                    run_id,
                    status="failed",
                    end_reason="turn_timeout",
                    error=f"第 {turn_index} 轮等待 Agent 回复超时（{turn_timeout}s）",
                    progress_stage="failed",
                )
                return session_id

            agent_text = str(reply.get("text") or "")
            trace_id = reply.get("trace_id")
            if trace_id in (None, "", "<main>"):
                trace_id = None
            message_ids = reply.get("message_ids") or []
            turns.append(
                {
                    "turn_index": turn_index,
                    "request_id": request_id,
                    "customer_message": customer_message,
                    "customer_reason": decision.get("reason") or "",
                    "agent_message": agent_text,
                    "trace_id": trace_id,
                    "agent_message_id": message_ids[0] if message_ids else None,
                    "agent_message_ids": message_ids,
                    "agent_message_count": len(message_ids),
                    "status": "answered",
                }
            )
            await self._runs.update(
                run_id,
                {
                    "turns": turns,
                    "turn_count": len(turns),
                    "progress": {
                        "stage": "turn_completed",
                        "turn": len(turns),
                        "max_turns": max_turns,
                    },
                },
            )
            log_info(
                logger,
                "auto-sim",
                f"完成一轮 run={run_id} turn={len(turns)} trace={trace_id or '-'}",
                trace_id=str(trace_id or ""),
            )
            if HANDOFF_MARKER in agent_text:
                await self._finish(
                    agent_id,
                    run_id,
                    status="completed",
                    end_reason="handoff",
                    progress_stage="completed",
                )
                return session_id
            if turn_index >= max_turns:
                await self._finish(
                    agent_id,
                    run_id,
                    status="completed",
                    end_reason="max_turns",
                    progress_stage="completed",
                )
                return session_id

    async def _simulator_next(
        self,
        agent_id: str,
        run_id: str,
        cfg: dict[str, Any],
        turns: list[dict[str, Any]],
        turn_index: int,
    ) -> dict[str, Any]:
        last_error: SimulationError | None = None
        for attempt in range(1, 3):
            await self._check_stop(agent_id, run_id)
            system_prompt, user_prompt = build_simulator_prompts(cfg, turns, turn_index)
            try:
                content = await self._call_llm(system_prompt, user_prompt)
                return parse_simulator_response(content)
            except SimulationError as exc:
                last_error = exc
                if exc.status_code == 503:
                    raise
                log_warning(
                    logger,
                    "auto-sim",
                    f"客户模拟器输出无效 run={run_id} attempt={attempt}: {exc.detail[:200]}",
                )
            except Exception as exc:  # noqa: BLE001 - LLM 网络/响应异常重试一次后失败
                last_error = SimulationError(502, f"客户模拟模型调用失败：{type(exc).__name__}: {exc}")
                log_warning(
                    logger,
                    "auto-sim",
                    f"客户模拟模型调用失败 run={run_id} attempt={attempt}: {type(exc).__name__}",
                )
        raise last_error or SimulationError(502, "客户模拟器生成失败")

    async def _wait_for_agent_reply(
        self,
        agent_id: str,
        run_id: str,
        session_id: str,
        start_offset: int,
        timeout: int,
        *,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, int]:
        """等待本轮业务 Agent 全部回复完成（ready + stage=completed）。

        一轮可能包含多条 ai_agent 消息（preamble/多段回复），只有最终 completed 状态出现后
        才汇总所有消息文本返回给客户模拟器；流式消息通过 get_event 等待完整内容。
        """
        last_offset = start_offset
        turn_trace_id: str | None = None
        collected: list[dict[str, Any]] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(1, timeout)
        poll = max(0.5, float(self._settings.sim_event_poll_seconds or 2.0))
        while True:
            await self._check_stop(agent_id, run_id)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None, last_offset
            wait_seconds = max(1, int(min(poll, remaining)))
            try:
                events = await self._runtime.list_events(
                    session_id,
                    min_offset=last_offset,
                    wait_for_data=wait_seconds,
                    source="ai_agent",
                )
            except Exception as exc:  # noqa: BLE001 - runtime 暂不可达时轮询至超时
                log_warning(
                    logger,
                    "auto-sim",
                    f"查询会话事件失败 run={run_id} session={session_id}: {type(exc).__name__}",
                )
                await asyncio.sleep(min(1.0, max(0.0, deadline - loop.time())))
                continue
            completed = False
            retry_needed = False
            for ev in events or []:
                if not isinstance(ev, dict):
                    continue
                if ev.get("source") != "ai_agent":
                    continue
                kind = ev.get("kind")
                raw_trace = ev.get("trace_id")
                trace = (
                    str(raw_trace)
                    if raw_trace not in (None, "", "<main>")
                    else None
                )
                data = ev.get("data") or {}
                if turn_trace_id is None and trace and (
                    kind == "message"
                    or (kind == "status" and data.get("status") == "acknowledged")
                ):
                    turn_trace_id = trace
                # 忽略其他 trace 的残留事件（如上一轮取消/就绪），避免误判
                if turn_trace_id is not None and trace is not None and trace != turn_trace_id:
                    off = ev.get("offset")
                    if isinstance(off, int):
                        last_offset = max(last_offset, off + 1)
                    continue
                if kind == "message":
                    _text, complete = extract_agent_event(ev)
                    if not complete:
                        event_id = str(ev.get("id") or "")
                        remaining = deadline - loop.time()
                        if not event_id or remaining <= 0:
                            return None, last_offset
                        try:
                            ev = await self._runtime.get_event(
                                session_id,
                                event_id,
                                wait_for_completion=True,
                                wait_for_data=max(1, int(remaining)),
                            )
                        except Exception as exc:  # noqa: BLE001 - 等待完成失败下轮重试
                            log_warning(
                                logger,
                                "auto-sim",
                                f"等待 Agent 消息完成失败 run={run_id}: {type(exc).__name__}",
                            )
                            retry_needed = True
                            break
                        _text, complete = extract_agent_event(ev)
                        if not complete:
                            retry_needed = True
                            break
                    agent_offset = ev.get("offset")
                    if isinstance(agent_offset, int):
                        last_offset = max(last_offset, agent_offset + 1)
                    try:
                        await self._sessions.record_agent_message(
                            session_id, ev, request_id=request_id
                        )
                    except Exception as exc:  # noqa: BLE001 - 消息落库失败不阻断仿真
                        log_warning(
                            logger,
                            "auto-sim",
                            f"记录 Agent 消息失败 run={run_id} session={session_id}: {type(exc).__name__}",
                        )
                    text, _ = extract_agent_event(ev)
                    msg_trace = ev.get("trace_id")
                    if msg_trace in (None, "", "<main>"):
                        msg_trace = turn_trace_id
                    collected.append(
                        {"id": ev.get("id"), "text": text, "trace_id": msg_trace}
                    )
                    if turn_trace_id is None and msg_trace:
                        turn_trace_id = str(msg_trace)
                elif kind == "status":
                    off = ev.get("offset")
                    if isinstance(off, int):
                        last_offset = max(last_offset, off + 1)
                    if is_turn_complete_event(ev) and (
                        turn_trace_id is None or trace is None or trace == turn_trace_id
                    ):
                        if trace and turn_trace_id is None:
                            turn_trace_id = trace
                        completed = True
                        break
                else:
                    off = ev.get("offset")
                    if isinstance(off, int):
                        last_offset = max(last_offset, off + 1)
            if completed:
                text = "\n\n".join(
                    str(m.get("text") or "") for m in collected if str(m.get("text") or "").strip()
                )
                message_ids = [str(m["id"]) for m in collected if m.get("id")]
                return (
                    {
                        "text": text,
                        "trace_id": turn_trace_id,
                        "message_ids": message_ids,
                        "message_count": len(collected),
                    },
                    last_offset,
                )
            if retry_needed:
                continue

    # ------------------------------------------------------------ 状态与停止
    async def _check_stop(self, agent_id: str, run_id: str) -> None:
        row = await self._runs.get(agent_id, run_id)
        if row and row.get("stop_requested"):
            raise _StopRequested()

    async def _finish(
        self,
        agent_id: str,
        run_id: str,
        *,
        status: str,
        end_reason: str | None = None,
        error: str | None = None,
        progress_stage: str | None = None,
    ) -> None:
        row = await self._runs.get(agent_id, run_id)
        if not row or row["status"] not in ACTIVE_RUN_STATUSES:
            return
        if status == "completed" and row.get("stop_requested"):
            status, end_reason, error = "stopped", "stopped", None
        progress = dict(row.get("progress") or {})
        progress["stage"] = progress_stage or status
        await self._runs.update(
            run_id,
            {
                "status": status,
                "end_reason": end_reason,
                "error": error,
                "finished_at": _utcnow(),
                "progress": progress,
            },
        )
        log_info(
            logger,
            "auto-sim",
            f"仿真结束 run={run_id} status={status} end_reason={end_reason or '-'}",
        )

    async def _mark_stopped(self, agent_id: str, run_id: str) -> None:
        row = await self._runs.get(agent_id, run_id)
        if not row or row["status"] not in ACTIVE_RUN_STATUSES:
            return
        progress = dict(row.get("progress") or {})
        progress["stage"] = "stopped"
        await self._runs.update(
            run_id,
            {
                "status": "stopped",
                "end_reason": "stopped",
                "finished_at": _utcnow(),
                "progress": progress,
            },
        )

    async def _close_session_best_effort(self, session_id: Any) -> None:
        if not session_id:
            return
        try:
            await self._sessions.close_session(str(session_id), reason="normal")
        except Exception as exc:  # noqa: BLE001 - 关闭会话失败不影响 run 结果
            log_warning(logger, "auto-sim", f"关闭仿真会话失败 session={session_id}: {type(exc).__name__}")

    # ------------------------------------------------------------ LLM 调用
    async def _call_llm(self, system_prompt: str, user_prompt: str) -> str:
        if self._llm_call is not None:
            return await self._llm_call(system_prompt, user_prompt)
        model = (self._settings.sim_llm_model or "").strip()
        base = (self._settings.sim_llm_base_url or "").strip().rstrip("/")
        api_key = (self._settings.sim_llm_api_key or "").strip()
        if not model or not base:
            raise SimulationError(
                503,
                "未配置客户模拟模型：请在 server .env 设置 SIM_LLM_MODEL_NAME / "
                "SIM_LLM_BASE_URL / SIM_LLM_API_KEY",
            )
        http_model = model.removeprefix("openai/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload: dict[str, Any] = {
            "model": http_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.7,
            "max_tokens": int(self._settings.sim_llm_max_tokens or 1200),
        }
        if "deepseek" in http_model.lower():
            base_l = base.lower()
            if "openrouter" in base_l:
                payload["reasoning"] = {"enabled": False}
            elif "api.deepseek.com" in base_l:
                payload["thinking"] = {"type": "disabled"}
        try:
            async with httpx.AsyncClient(
                timeout=float(self._settings.sim_llm_timeout_seconds or 60.0),
                trust_env=False,
            ) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise SimulationError(
                502, f"客户模拟模型请求失败：{type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code >= 400:
            raise SimulationError(
                502, f"客户模拟模型返回 HTTP {resp.status_code}：{resp.text[:300]}"
            )
        try:
            body = resp.json()
            return str(body["choices"][0]["message"]["content"] or "")
        except Exception as exc:
            raise SimulationError(
                502, f"客户模拟模型响应格式异常：{type(exc).__name__}: {exc}"
            ) from exc
