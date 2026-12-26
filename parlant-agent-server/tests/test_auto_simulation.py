"""自动仿真验收测试（docs/specs/auto-simulation.md AC-SIM-01..08）。"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.authz.permissions import SESSION_READ, SESSION_SEND
from app.config.settings import Settings
from app.models.simulation import SimConfigBody
from app.services.simulation import (
    SimulationError,
    SimulationService,
    build_config_snapshot,
    build_simulator_prompts,
    extract_agent_event,
    is_turn_complete_event,
    parse_simulator_response,
)


class FakeConfigRepo:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self._seq = 0

    async def create(self, agent_id: str, data: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        cid = f"simcfg_{self._seq}"
        row = {
            "id": cid,
            "agent_id": agent_id,
            "description": None,
            "customer_name": "仿真客户",
            "customer_id": None,
            "scenario": "",
            "goals": "",
            "end_condition": "",
            "opening_message": None,
            "variables": {},
            "mode": "published",
            "max_turns": 8,
            "turn_timeout_seconds": 0,
            "created_by": None,
            **copy.deepcopy(data),
        }
        self.rows[(agent_id, cid)] = row
        return copy.deepcopy(row)

    async def get(self, agent_id: str, config_id: str) -> dict[str, Any] | None:
        row = self.rows.get((agent_id, config_id))
        return copy.deepcopy(row) if row else None

    async def list_by_agent(
        self, agent_id: str, *, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        rows = [r for (a, _), r in self.rows.items() if a == agent_id]
        return copy.deepcopy(rows[offset : offset + limit])

    async def update(
        self, agent_id: str, config_id: str, data: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = self.rows.get((agent_id, config_id))
        if not row:
            return None
        row.update(copy.deepcopy(data))
        return copy.deepcopy(row)

    async def delete(self, agent_id: str, config_id: str) -> bool:
        return self.rows.pop((agent_id, config_id), None) is not None


class FakeRunRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self._seq = 0

    async def create(self, agent_id: str, data: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        rid = f"simrun_{self._seq}"
        row = {
            "id": rid,
            "agent_id": agent_id,
            "stop_requested": False,
            "session_id": None,
            "customer_id": None,
            "status": "pending",
            "turn_count": 0,
            "turns": [],
            "end_reason": None,
            "error": None,
            "progress": {},
            "started_at": None,
            "finished_at": None,
            **copy.deepcopy(data),
        }
        self.rows[rid] = row
        return copy.deepcopy(row)

    async def get(self, agent_id: str, run_id: str) -> dict[str, Any] | None:
        row = self.rows.get(run_id)
        if not row or row.get("agent_id") != agent_id:
            return None
        return copy.deepcopy(row)

    async def list_by_agent(
        self,
        agent_id: str,
        *,
        config_id: str | None = None,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        rows = [
            r
            for r in self.rows.values()
            if r.get("agent_id") == agent_id
            and (not config_id or r.get("config_id") == config_id)
            and (not status_filter or r.get("status") == status_filter)
        ]
        return copy.deepcopy(rows[offset : offset + limit])

    async def update(self, run_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        row = self.rows.get(run_id)
        if not row:
            return None
        row.update(copy.deepcopy(data))
        return copy.deepcopy(row)

    async def request_stop(self, agent_id: str, run_id: str) -> dict[str, Any] | None:
        row = self.rows.get(run_id)
        if not row or row.get("agent_id") != agent_id:
            return None
        if row.get("status") in ("pending", "running"):
            row["stop_requested"] = True
        return copy.deepcopy(row)

    async def fail_interrupted(self) -> int:
        n = 0
        for r in self.rows.values():
            if r.get("status") in ("pending", "running"):
                r["status"] = "failed"
                r["end_reason"] = "interrupted"
                r["error"] = "服务重启中断，请重新发起仿真"
                n += 1
        return n


class FakeRuntime:
    def __init__(self, world: World) -> None:
        self.world = world
        self.events: list[dict[str, Any]] = []

    async def list_events(
        self,
        session_id: str,
        *,
        min_offset: int = 0,
        wait_for_data: int = 0,
        source: str | None = None,
        kinds: str | None = None,
    ) -> list[dict[str, Any]]:
        matched = [
            copy.deepcopy(e)
            for e in self.events
            if int(e.get("offset", 0)) >= min_offset
            and (not source or e.get("source") == source)
            and (not kinds or e.get("kind") == kinds)
        ]
        if not matched:
            await asyncio.sleep(0.02)  # 模拟长轮询等待，给 stop/timeout 检查留出事件循环
        return matched

    async def get_event(
        self,
        session_id: str,
        event_id: str,
        *,
        wait_for_completion: bool = False,
        wait_for_data: int = 60,
    ) -> dict[str, Any]:
        for e in self.events:
            if e.get("id") == event_id:
                return copy.deepcopy(e)
        return {}


class World:
    def __init__(self) -> None:
        self.offset = 0
        self.replies: list[str | None] = []
        self.customers: list[dict[str, Any]] = []
        self.sessions: list[dict[str, Any]] = []
        self.posted: list[dict[str, Any]] = []
        self.recorded_agent: list[dict[str, Any]] = []
        self.closed: list[str] = []
        self.messages: list[dict[str, Any]] = []
        self.runtime = FakeRuntime(self)
        self._msg_seq = 0

    def next_offset(self) -> int:
        self.offset += 1
        return self.offset


class FakeSessions:
    def __init__(self, world: World) -> None:
        self.world = world

    async def create_customer(
        self,
        name: str,
        customer_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        rec = {"name": name, "customer_id": customer_id, "metadata": metadata, "tags": tags}
        self.world.customers.append(rec)
        return {"id": customer_id, "name": name}

    async def create_session(
        self,
        agent_id: str,
        customer_id: str,
        user_id: str | None = None,
        title: str | None = None,
        source: str = "online",
        mode: str = "published",
        variables: dict[str, Any] | None = None,
        deployment_id: str | None = None,
    ) -> dict[str, Any]:
        sid = f"sess_{len(self.world.sessions) + 1}"
        rec = {
            "agent_id": agent_id,
            "customer_id": customer_id,
            "user_id": user_id,
            "title": title,
            "source": source,
            "mode": mode,
            "variables": variables,
            "session_id": sid,
        }
        self.world.sessions.append(rec)
        return {"session": {"id": sid, "agent_id": agent_id, "customer_id": customer_id}}

    async def post_event(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.world._msg_seq += 1
        mid = f"msg_{self.world._msg_seq}"
        off = self.world.next_offset()
        self.world.posted.append({"session_id": session_id, "payload": copy.deepcopy(payload)})
        self.world.messages.append(
            {
                "message_id": mid,
                "role": "customer",
                "content": payload.get("message"),
                "request_id": (payload.get("metadata") or {}).get("request_id"),
                "event_offset": off,
            }
        )
        reply = self.world.replies.pop(0) if self.world.replies else None
        if reply is not None:
            messages = reply if isinstance(reply, list) else [reply]
            self.world._msg_seq += 1
            trace_id = f"trace-{self.world._msg_seq}"
            self._emit_status("acknowledged", {}, trace_id)
            self._emit_status("processing", {"stage": "Interpreting"}, trace_id)
            for text in messages:
                self._emit_status("typing", {}, trace_id)
                self.world._msg_seq += 1
                self.world.runtime.events.append(
                    {
                        "id": f"agent_{self.world._msg_seq}",
                        "kind": "message",
                        "source": "ai_agent",
                        "offset": self.world.next_offset(),
                        "trace_id": trace_id,
                        "data": {"message": text},
                    }
                )
                # 每条消息后引擎可能先发 ready（stage 为空），不代表本轮结束
                self._emit_status("ready", {}, trace_id)
            # 全部消息生成完成才发 ready + stage=completed
            self._emit_status("ready", {"stage": "completed"}, trace_id)
        return {"id": mid, "offset": off}

    def _emit_status(self, status: str, inner: dict[str, Any], trace_id: str) -> None:
        self.world._msg_seq += 1
        self.world.runtime.events.append(
            {
                "id": f"st_{self.world._msg_seq}",
                "kind": "status",
                "source": "ai_agent",
                "offset": self.world.next_offset(),
                "trace_id": trace_id,
                "data": {"status": status, "data": inner},
            }
        )

    async def record_agent_message(
        self, session_id: str, event: dict[str, Any], request_id: str | None = None
    ) -> dict[str, Any]:
        self.world.recorded_agent.append({"session_id": session_id, "event": copy.deepcopy(event)})
        self.world.messages.append(
            {
                "message_id": event.get("id"),
                "role": "agent",
                "content": (event.get("data") or {}).get("message"),
                "request_id": request_id,
                "trace_id": event.get("trace_id"),
                "event_offset": event.get("offset"),
            }
        )
        return {"message_id": event.get("id")}

    async def get_messages(self, session_id: str) -> dict[str, Any]:
        return {"session_id": session_id, "messages": copy.deepcopy(self.world.messages)}

    async def close_session(self, session_id: str, reason: str = "normal") -> dict[str, Any]:
        self.world.closed.append(session_id)
        return {"closed": True, "session_id": session_id}


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "mongo_uri": "mongodb://localhost:27017/parlant",
        "mysql_uri": "mysql+aiomysql://root:pw@127.0.0.1:3306/parlant",
        "sim_llm_model": "openai/sim-model",
        "sim_llm_base_url": "https://sim.example.test/v1",
        "sim_llm_api_key": "k",
        "sim_turn_timeout_seconds": 1,
        "sim_event_poll_seconds": 0.5,
    }
    base.update(overrides)
    return Settings(**base)


def _body(**overrides: Any) -> SimConfigBody:
    data: dict[str, Any] = {
        "name": "苛刻客户投诉场景",
        "persona": "苛刻、不愿意结清、倾向于投诉",
        "scenario": "客户收到提前结清提醒",
        "goals": "尽可能拒绝结清并威胁投诉",
        "max_turns": 2,
    }
    data.update(overrides)
    return SimConfigBody(**data)


def _build(
    *,
    settings: Settings | None = None,
    replies: list[Any] | None = None,
    llm_replies: list[Any] | None = None,
) -> tuple[SimulationService, World, FakeConfigRepo, FakeRunRepo, list[tuple[str, str]]]:
    world = World()
    world.replies = list(replies or [])
    cfg_repo = FakeConfigRepo()
    run_repo = FakeRunRepo()
    llm_calls: list[tuple[str, str]] = []
    scripted = list(llm_replies or [])

    async def _llm(system: str, user: str) -> str:
        llm_calls.append((system, user))
        if not scripted:
            return '{"action":"end","message":"","reason":"done","end_reason":"done"}'
        nxt = scripted.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return str(nxt)

    svc = SimulationService(
        cfg_repo,  # type: ignore[arg-type]
        run_repo,  # type: ignore[arg-type]
        FakeSessions(world),  # type: ignore[arg-type]
        world.runtime,  # type: ignore[arg-type]
        settings or _settings(),
        llm_call=_llm,
    )
    return svc, world, cfg_repo, run_repo, llm_calls


async def _wait_run_done(svc: SimulationService, agent_id: str, run_id: str, timeout: float = 5.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        row = await svc._runs.get(agent_id, run_id)  # type: ignore[attr-defined]
        if row and row["status"] not in ("pending", "running"):
            return row
        await asyncio.sleep(0.02)
    raise AssertionError("run 未在预期时间内结束")


@pytest.mark.asyncio
async def test_config_crud_and_agent_scope__AC_SIM_01(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.authz import deps as authz_deps
    from app.routers.simulations import configs_router, runs_router

    svc, _world, _cfg, _run, _calls = _build()
    app = FastAPI()
    app.include_router(configs_router)
    app.include_router(runs_router)
    app.state.simulation_service = svc
    current = {"ctx": SimpleNamespace(user_id="u1", permissions=frozenset({SESSION_READ}))}
    monkeypatch.setattr(authz_deps, "get_context", lambda request: current["ctx"])

    with TestClient(app) as client:
        body = _body().model_dump()
        # 无 SESSION_SEND → 403；无 SESSION_READ 的读请求也 403
        assert client.post("/api/agents/agent-a/sim-configs", json=body).status_code == 403
        current["ctx"] = SimpleNamespace(user_id="u1", permissions=frozenset())
        assert client.get("/api/agents/agent-a/sim-configs").status_code == 403
        current["ctx"] = SimpleNamespace(
            user_id="u1", permissions=frozenset({SESSION_READ, SESSION_SEND})
        )
        # 必填校验（persona 空白）→ 422
        bad = {**body, "persona": "   "}
        assert client.post("/api/agents/agent-a/sim-configs", json=bad).status_code == 422
        created = client.post("/api/agents/agent-a/sim-configs", json=body)
        assert created.status_code == 201
        cfg = created.json()
        cid = cfg["id"]
        assert cfg["agent_id"] == "agent-a" and cfg["persona"] == body["persona"]
        # 更新 + 列表
        upd = client.put(
            f"/api/agents/agent-a/sim-configs/{cid}", json={**body, "name": "改名脚本"}
        )
        assert upd.status_code == 200 and upd.json()["name"] == "改名脚本"
        listed = client.get("/api/agents/agent-a/sim-configs")
        assert listed.status_code == 200 and listed.json()["count"] == 1
        # 跨 Agent 访问 → 404；跨 Agent 列表为空
        assert client.get(f"/api/agents/agent-b/sim-configs/{cid}").status_code == 404
        assert client.put(f"/api/agents/agent-b/sim-configs/{cid}", json=body).status_code == 404
        assert client.get("/api/agents/agent-b/sim-configs").json()["count"] == 0
        # 执行记录接口同样按 Agent 隔离
        assert client.get("/api/agents/agent-b/sim-runs").json()["count"] == 0
        # 删除
        assert client.delete(f"/api/agents/agent-a/sim-configs/{cid}").status_code == 200
        assert client.get(f"/api/agents/agent-a/sim-configs/{cid}").status_code == 404


@pytest.mark.asyncio
async def test_start_run_requires_llm_and_creates_pending__AC_SIM_02() -> None:
    # 未配置 SIM_LLM → 503 且不创建 run
    world = World()
    cfg_repo = FakeConfigRepo()
    run_repo = FakeRunRepo()
    svc_no_llm = SimulationService(
        cfg_repo,  # type: ignore[arg-type]
        run_repo,  # type: ignore[arg-type]
        FakeSessions(world),  # type: ignore[arg-type]
        world.runtime,  # type: ignore[arg-type]
        _settings(sim_llm_model="", sim_llm_base_url=""),
    )
    cfg = await svc_no_llm.create_config("agent-a", _body(max_turns=1))
    assert not svc_no_llm.llm_configured()
    with pytest.raises(SimulationError) as exc:
        await svc_no_llm.start_run("agent-a", cfg["id"])
    assert exc.value.status_code == 503
    assert run_repo.rows == {}

    # 配置了 llm_call → 创建 run 并后台执行
    svc, _world2, _cfg_repo2, run_repo2, _calls = _build(
        replies=["您好，请问有什么可以帮您？"]
    )
    cfg2 = await svc.create_config(
        "agent-a", _body(max_turns=1, opening_message="你好，我想投诉")
    )
    run = await svc.start_run("agent-a", cfg2["id"], requested_by="u1")
    assert run["status"] == "pending" and run["config_id"] == cfg2["id"]
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "completed"
    assert final["end_reason"] == "max_turns"
    # 启动时恢复：遗留 active run 标记 failed
    run_repo2.rows[run["id"]]["status"] = "running"
    assert await svc.recover_interrupted() == 1
    assert run_repo2.rows[run["id"]]["status"] == "failed"



@pytest.mark.asyncio
async def test_start_run_snapshot_is_json_serializable__AC_SIM_02() -> None:
    # 仓储返回的 config 含 datetime（created_at/updated_at），快照不能直接落 JSON 列
    cfg = {
        "id": "simcfg_x",
        "name": "脚本",
        "persona": "苛刻客户",
        "variables": {"a": 1},
        "mode": "published",
        "max_turns": 5,
        "turn_timeout_seconds": 0,
        "created_at": datetime(2026, 12, 25, 2, 0, 0, tzinfo=UTC),
        "updated_at": datetime(2026, 12, 25, 2, 0, 0, tzinfo=UTC),
    }
    snap = build_config_snapshot(cfg, 3)
    assert snap["max_turns"] == 3 and snap["persona"] == "苛刻客户"
    assert "created_at" not in snap and "updated_at" not in snap
    assert json.loads(json.dumps(snap, ensure_ascii=False))["variables"] == {"a": 1}


@pytest.mark.asyncio
async def test_run_creates_customer_session_with_variables_and_mode__AC_SIM_03() -> None:
    svc, world, _cfg, _run, _calls = _build(replies=["收到"])
    cfg_fixed = await svc.create_config(
        "agent-a",
        _body(
            customer_name="王女士",
            customer_id="cust-fixed_01",
            variables={"isSensitive": True, "reason": "投诉"},
            mode="draft",
            max_turns=1,
            opening_message="你好",
        ),
    )
    run = await svc.start_run("agent-a", cfg_fixed["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "completed"
    assert world.customers[0]["customer_id"] == "cust-fixed_01"
    assert world.customers[0]["tags"] == ["auto_sim"]
    assert world.customers[0]["metadata"]["sim_run_id"] == run["id"]
    sess = world.sessions[0]
    assert sess["agent_id"] == "agent-a"
    assert sess["customer_id"] == "cust-fixed_01"
    assert sess["source"] == "auto_sim"
    assert sess["mode"] == "draft"
    assert sess["variables"] == {"isSensitive": True, "reason": "投诉"}
    assert final["session_id"] == sess["session_id"]
    assert final["customer_id"] == "cust-fixed_01"

    # 未设置 customer_id → 每次运行生成独立客户 id
    cfg_auto = await svc.create_config(
        "agent-a", _body(customer_id=None, max_turns=1, opening_message="你好")
    )
    run2 = await svc.start_run("agent-a", cfg_auto["id"])
    final2 = await _wait_run_done(svc, "agent-a", run2["id"])
    assert final2["customer_id"] and final2["customer_id"] != "cust-fixed_01"
    assert final2["customer_id"].startswith("sim_")
    assert final2["session_id"] != final["session_id"]


@pytest.mark.asyncio
async def test_simulator_json_validation_and_retry__AC_SIM_04() -> None:
    ok = parse_simulator_response('{"action":"ask","message":" 你好 ","reason":"开场"}')
    assert ok["action"] == "ask" and ok["message"] == "你好"
    ok_end = parse_simulator_response('```json\n{"action":"end","reason":"已解决","end_reason":"resolved"}\n```')
    assert ok_end["action"] == "end" and ok_end["end_reason"] == "resolved"
    for bad in ("not json", "{}", '{"action":"stop"}', '{"action":"ask","message":"  "}'):
        with pytest.raises(SimulationError) as exc:
            parse_simulator_response(bad)
        assert exc.value.status_code == 502

    # prompt 包含调性/场景/目标/结束条件与历史
    system, user = build_simulator_prompts(
        {
            "customer_name": "王女士",
            "persona": "苛刻",
            "scenario": "结清提醒",
            "goals": "拒绝结清",
            "end_condition": "客服答应人工回电",
        },
        [
            {
                "turn_index": 1,
                "customer_message": "我不结清",
                "agent_message": "您好",
            }
        ],
        2,
    )
    assert "客户模拟器" in system
    assert "不要在" not in system and "action=\"ask\"" in system
    assert "未决问题" in system and "不要结束" not in system
    assert "苛刻" in user and "拒绝结清" in user and "我不结清" in user
    assert "没有未决问题" in user

    # 首次非法输出 → 重试一次成功；连续两次非法 → run failed
    svc, _world, _cfg, _run, calls = _build(
        replies=["您好", "好的"],
        llm_replies=["not-json", '{"action":"end","message":"","reason":"ok","end_reason":"done"}'],
    )
    cfg = await svc.create_config(
        "agent-a", _body(max_turns=2, opening_message="我要投诉")
    )
    run = await svc.start_run("agent-a", cfg["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "completed" and final["end_reason"] == "customer_end"
    assert len(calls) == 2  # 第 1 次非法 + 第 2 次合法

    svc2, _w2, _c2, _r2, calls2 = _build(
        replies=["您好"], llm_replies=["bad-1", "bad-2"]
    )
    cfg2 = await svc2.create_config(
        "agent-a", _body(max_turns=2, opening_message="你好")
    )
    run2 = await svc2.start_run("agent-a", cfg2["id"])
    final2 = await _wait_run_done(svc2, "agent-a", run2["id"])
    assert final2["status"] == "failed"
    assert "客户模拟器" in (final2["error"] or "")
    assert len(calls2) == 2


@pytest.mark.asyncio
async def test_run_loop_records_turns_and_trace__AC_SIM_05() -> None:
    # extract_agent_event：chunks 末尾 None 才算完成
    text, complete = extract_agent_event({"data": {"chunks": ["你", "好", None]}})
    assert text == "你好" and complete is True
    text2, complete2 = extract_agent_event({"data": {"chunks": ["你"]}})
    assert text2 == "你" and complete2 is False

    svc, world, _cfg, _run, calls = _build(
        replies=["您好，请描述您的问题", "已为您登记投诉"],
        llm_replies=[
            '{"action":"ask","message":"我要投诉你们乱收费","reason":"继续施压"}',
            '{"action":"end","message":"","reason":"已得到答复","end_reason":"resolved"}',
        ],
    )
    cfg = await svc.create_config(
        "agent-a",
        _body(max_turns=5, persona="苛刻客户", opening_message="我要投诉"),
    )
    run = await svc.start_run("agent-a", cfg["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "completed" and final["end_reason"] == "customer_end"
    assert final["turn_count"] == 2 and len(final["turns"]) == 2
    assert len(calls) == 2
    # 第二轮 prompt 带有第一轮历史（客户 + Agent 回复）
    assert "您好，请描述您的问题" in calls[1][1]
    assert "我要投诉" in calls[1][1]
    first, second = final["turns"]
    assert first["customer_message"] == "我要投诉"
    assert first["agent_message"] == "您好，请描述您的问题"
    assert first["trace_id"] and first["trace_id"].startswith("trace-")
    assert second["customer_message"] == "我要投诉你们乱收费"
    assert second["agent_message"] == "已为您登记投诉"
    # 客户消息 request_id 写入 payload metadata，Agent 消息记录带 trace_id
    assert world.posted[0]["payload"]["metadata"]["request_id"] == first["request_id"]
    assert world.posted[1]["payload"]["metadata"]["request_id"] == second["request_id"]
    assert len(world.recorded_agent) == 2
    assert world.recorded_agent[0]["event"]["trace_id"] == first["trace_id"]
    # 结束关闭会话；详情接口含 messages
    assert world.closed == [final["session_id"]]
    detail = await svc.get_run("agent-a", run["id"])
    assert detail["run"]["id"] == run["id"]
    assert any(m["role"] == "agent" for m in detail["messages"])
    # 历史列表不暴露 turns 字段（轻量）
    listed = await svc.list_runs("agent-a")
    assert listed["count"] == 1 and "turns" not in listed["runs"][0]

    # 人工转接标记 → end_reason=handoff
    svc2, world2, _c, _r, _calls2 = _build(
        replies=["[[HUMAN_HANDOFF]] 已为您转接人工客服"],
        llm_replies=['{"action":"ask","message":"我还要投诉","reason":"继续"}'],
    )
    cfg2 = await svc2.create_config(
        "agent-a", _body(max_turns=5, opening_message="我要转人工")
    )
    run2 = await svc2.start_run("agent-a", cfg2["id"])
    final2 = await _wait_run_done(svc2, "agent-a", run2["id"])
    assert final2["status"] == "completed" and final2["end_reason"] == "handoff"
    assert final2["turn_count"] == 1
    assert world2.closed == [final2["session_id"]]


@pytest.mark.asyncio
async def test_run_waits_for_all_agent_messages_until_turn_completed__AC_SIM_05() -> None:
    # 业务 Agent 一轮可能先吐 preamble/多段消息，只有 ready+stage=completed 才算本轮结束
    assert is_turn_complete_event(
        {"kind": "status", "source": "ai_agent", "data": {"status": "ready", "data": {"stage": "completed"}}}
    )
    assert not is_turn_complete_event(
        {"kind": "status", "source": "ai_agent", "data": {"status": "ready", "data": {}}}
    )
    assert not is_turn_complete_event(
        {"kind": "message", "source": "ai_agent", "data": {"message": "hi"}}
    )

    svc, world, _cfg, _run, calls = _build(
        replies=[["您好", "请问您想买哪只基金？"]],
        llm_replies=['{"action":"end","message":"","reason":"已了解","end_reason":"done"}'],
    )
    cfg = await svc.create_config(
        "agent-a", _body(max_turns=3, opening_message="你好，我想买基金")
    )
    run = await svc.start_run("agent-a", cfg["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "completed"
    assert final["turn_count"] == 1
    turn = final["turns"][0]
    assert turn["agent_message"] == "您好\n\n请问您想买哪只基金？"
    assert turn["agent_message_count"] == 2 and len(turn["agent_message_ids"]) == 2
    assert turn["trace_id"] and turn["trace_id"].startswith("trace-")
    assert [r["event"]["data"]["message"] for r in world.recorded_agent] == [
        "您好",
        "请问您想买哪只基金？",
    ]
    # 客户模拟器只在全部回复完成后才被调用，且拿到的是完整汇总文本
    assert len(calls) == 1
    assert "您好" in calls[0][1] and "请问您想买哪只基金？" in calls[0][1]
    assert world.closed == [final["session_id"]]


@pytest.mark.asyncio
async def test_run_ends_on_max_turns_and_customer_end__AC_SIM_06() -> None:
    # max_turns：首轮 opening_message + 第二轮 llm ask，第二轮回复后结束
    svc, _world, _cfg, _run, calls = _build(
        replies=["r1", "r2"],
        llm_replies=['{"action":"ask","message":"再问一句","reason":"继续"}'],
    )
    cfg = await svc.create_config(
        "agent-a", _body(max_turns=2, opening_message="第一句")
    )
    run = await svc.start_run("agent-a", cfg["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "completed" and final["end_reason"] == "max_turns"
    assert final["turn_count"] == 2
    assert [t["customer_message"] for t in final["turns"]] == ["第一句", "再问一句"]
    assert len(calls) == 1  # 首轮用 opening_message，未调用模拟器

    # 模拟器首轮直接 end → customer_end，无客户消息发送
    svc2, world2, _c, _r, _calls2 = _build(
        llm_replies=['{"action":"end","message":"","reason":"目标已达成","end_reason":"done"}']
    )
    cfg2 = await svc2.create_config("agent-a", _body(max_turns=3, opening_message=None))
    run2 = await svc2.start_run("agent-a", cfg2["id"])
    final2 = await _wait_run_done(svc2, "agent-a", run2["id"])
    assert final2["status"] == "completed" and final2["end_reason"] == "customer_end"
    assert final2["turn_count"] == 0 and world2.posted == []
    assert world2.closed == [final2["session_id"]]


@pytest.mark.asyncio
async def test_stop_and_recover_interrupted__AC_SIM_07() -> None:
    svc, _world, _cfg, run_repo, _calls = _build(replies=[None, None])
    cfg = await svc.create_config(
        "agent-a", _body(max_turns=5, opening_message="你好")
    )
    run = await svc.start_run("agent-a", cfg["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"])
    assert final["status"] == "failed" and final["end_reason"] == "turn_timeout"

    # stop：运行中（等待 Agent 回复）调用 stop_run → stopped + 关闭会话；重复 stop 幂等
    svc2, world2, _c2, _r2, _calls2 = _build(replies=[None])
    cfg2 = await svc2.create_config(
        "agent-a", _body(max_turns=5, opening_message="你好")
    )
    run2 = await svc2.start_run("agent-a", cfg2["id"])
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3
    while loop.time() < deadline:
        row = await svc2._runs.get("agent-a", run2["id"])  # type: ignore[attr-defined]
        if row and row.get("session_id") and row["status"] == "running":
            break
        await asyncio.sleep(0.02)
    stopped = await svc2.stop_run("agent-a", run2["id"])
    assert stopped["status"] == "stopped" and stopped["end_reason"] == "stopped"
    assert world2.closed == [stopped["session_id"]]
    again = await svc2.stop_run("agent-a", run2["id"])
    assert again["status"] == "stopped"
    with pytest.raises(SimulationError) as exc:
        await svc2.stop_run("agent-b", run2["id"])
    assert exc.value.status_code == 404

    # recover_interrupted：遗留 pending/running 标 failed（end_reason=interrupted）
    run_repo.rows[run["id"]]["status"] = "running"
    assert await svc.recover_interrupted() == 1
    assert run_repo.rows[run["id"]]["status"] == "failed"
    assert run_repo.rows[run["id"]]["end_reason"] == "interrupted"


@pytest.mark.asyncio
async def test_turn_timeout_failed_keeps_turns__AC_SIM_08() -> None:
    svc, world, _cfg, _run, _calls = _build(replies=[None])
    cfg = await svc.create_config(
        "agent-a",
        _body(max_turns=3, opening_message="你好", turn_timeout_seconds=1),
    )
    run = await svc.start_run("agent-a", cfg["id"])
    final = await _wait_run_done(svc, "agent-a", run["id"], timeout=5)
    assert final["status"] == "failed"
    assert final["end_reason"] == "turn_timeout"
    assert "超时" in (final["error"] or "")
    assert final["turn_count"] == 1
    turn = final["turns"][0]
    assert turn["status"] == "timeout"
    assert turn["customer_message"] == "你好" and turn["agent_message"] == ""
    assert world.closed == [final["session_id"]]

    # 路由错误映射：跨 Agent 404 / 未找到 config 404
    with pytest.raises(SimulationError) as exc:
        await svc.get_run("agent-b", run["id"])
    assert exc.value.status_code == 404
