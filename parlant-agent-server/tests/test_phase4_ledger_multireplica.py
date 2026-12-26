"""Phase 4 消息 ledger 落库 / server 多副本任务租约回收验收测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services.sessions import SessionService
from app.services.simulation import SimulationService


class _FakeSessionRepo:
    def __init__(self) -> None:
        self.rows = {"s1": {"session_id": "s1", "agent_id": "a1"}}

    async def get(self, sid: str) -> dict[str, Any] | None:
        return self.rows.get(sid)

    async def touch(self, *args: Any, **kwargs: Any) -> None:
        return None


class _FakeMsgRepo:
    def __init__(self) -> None:
        self.upserts: dict[tuple[str, str], dict[str, Any]] = {}

    async def upsert(self, **kw: Any) -> dict[str, Any]:
        key = (kw["session_id"], kw["message_id"])
        self.upserts[key] = {**self.upserts.get(key, {}), **kw}
        return self.upserts[key]


class _FakeAgentRepo:
    async def get_published(self, agent_id: str) -> dict[str, Any] | None:
        return {"definition": {"agent": {"name": "Agent A"}}}

    async def list_versions(self, agent_id: str) -> list[dict[str, Any]]:
        return []


@pytest.mark.asyncio
async def test_ingest_ledger_idempotent__AC_MPOD_24() -> None:
    msg_repo = _FakeMsgRepo()
    svc = SessionService(
        SimpleNamespace(),  # type: ignore[arg-type]
        _FakeSessionRepo(),  # type: ignore[arg-type]
        message_repo=msg_repo,  # type: ignore[arg-type]
        agent_repo=_FakeAgentRepo(),  # type: ignore[arg-type]
    )
    assert not hasattr(svc, "_pending_requests")  # 已移除 session 级 pending map
    msg = {
        "message_id": "ev-1",
        "request_id": "req-1",
        "role": "agent",
        "content": "hello",
        "status": "completed",
        "event_offset": 7,
        "trace_id": "t-1",
        "agent_id": "a1@1.0.0",
        "agent_name": "Agent A",
        "sender_type": "ai",
    }
    r1 = await svc.ingest_ledger("s1", [msg])
    r2 = await svc.ingest_ledger("s1", [msg])
    assert r1["recorded"] == 1 and r2["recorded"] == 1
    assert len(msg_repo.upserts) == 1  # 幂等 upsert（同 message_id）
    row = msg_repo.upserts[("s1", "ev-1")]
    assert row["request_id"] == "req-1"
    assert row["agent_id"] == "a1"  # 取台账逻辑 agent_id
    assert row["agent_name"] == "Agent A"
    assert row["event_offset"] == 7 and row["trace_id"] == "t-1"


class _FakeRunRepo:
    def __init__(self, active: list[str]) -> None:
        self.active = active
        self.failed_ids: list[str] | None = None

    async def list_active_ids(self) -> list[str]:
        return list(self.active)

    async def fail_interrupted_ids(self, ids: list[str]) -> int:
        self.failed_ids = list(ids)
        return len(ids)

    async def fail_interrupted(self) -> int:
        self.failed_ids = ["ALL"]
        return len(self.active)


class _FakeLease:
    enabled = True

    def __init__(self, live: set[str]) -> None:
        self.live = live

    async def is_leased(self, kind: str, task_id: str) -> bool:
        return task_id in self.live


@pytest.mark.asyncio
async def test_recover_only_expired_leases__AC_MPOD_25() -> None:
    repo = _FakeRunRepo(["r-live", "r-dead"])
    svc = SimulationService(
        SimpleNamespace(),  # type: ignore[arg-type]
        repo,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lease_manager=_FakeLease({"r-live"}),
    )
    n = await svc.recover_interrupted()
    assert n == 1
    assert repo.failed_ids == ["r-dead"]  # 仍被其它副本持有的 r-live 不回收
