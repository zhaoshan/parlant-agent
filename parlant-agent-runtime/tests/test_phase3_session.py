"""Phase 3 会话数据面验收测试：原子 offset/幂等/fencing/Streams worker/FIFO 边界。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services.session_state import (
    active_epoch_for,
    filter_events_for_boundary,
    processing_epoch_scope,
)


def test_counter_redis_and_boundary_filter__AC_MPOD_22(monkeypatch: pytest.MonkeyPatch) -> None:
    events = [
        SimpleNamespace(offset=0, kind="message", source="customer", id="m1"),
        SimpleNamespace(offset=1, kind="message", source="customer", id="m2"),
        SimpleNamespace(offset=2, kind="status", source="ai_agent", id="s1"),
        SimpleNamespace(offset=3, kind="message", source="ai_agent", id="a1"),
    ]
    kept = filter_events_for_boundary(events, boundary=0)
    assert [e.id for e in kept] == ["m1", "s1", "a1"]  # m2 被 FIFO 边界隐藏
    assert [e.id for e in filter_events_for_boundary(events, None)] == ["m1", "m2", "s1", "a1"]

    # journey_node_counter 优先 Redis INCR
    import app.services.builtin_tools as bt

    class _FakeRedis:
        def __init__(self) -> None:
            self.n = 0

        async def incr(self, key: str) -> int:
            self.n += 1
            return 7 + self.n - 1

        async def expire(self, key: str, ttl: int) -> None:
            return None

    fake = _FakeRedis()

    async def _get_redis() -> Any:
        return fake

    import app.services.redis_client as rc

    monkeypatch.setattr(rc, "get_redis", _get_redis)
    monkeypatch.setattr(rc, "_client", fake)
    # 直接调用 helper（不需要构造 ToolContext）
    import asyncio

    monkeypatch.setenv("REDIS_URL", "redis://fake")  # get_settings 可能已缓存；直接 monkeypatch helper 更稳
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "redis_url", "redis://fake")
    bt._counters.clear()
    assert asyncio.run(bt._next_counter(("a1@1.0.0", "s1"))) >= 7
    assert bt._counters == {}


def test_processor_epoch_scope() -> None:
    assert active_epoch_for("s1") is None
    with processing_epoch_scope("s1", 3):
        assert active_epoch_for("s1") == 3
        assert active_epoch_for("s2") is None
    assert active_epoch_for("s1") is None


@pytest.mark.asyncio
async def test_event_idempotency_and_fencing_patch__AC_MPOD_19(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """安装 patch 后用 fake store 验证 create_event 幂等/fencing/原子 offset 调用。"""
    import app.patches.session_runtime as sr

    # 重新安装到当前进程（幂等）
    sr._PATCHED = False
    sr.install_session_runtime_patches()
    from parlant.core.sessions import EventKind, EventSource, SessionDocumentStore

    notes: list[tuple[str, int]] = []
    allocated = iter([10, 11])

    class _FakeState:
        epoch = 5

        async def assert_epoch(self, sid: str, epoch: int) -> None:
            if epoch != self.epoch:
                raise RuntimeError("fencing")

        async def allocate_offset(self, sid: str) -> int:
            return next(allocated)

        async def note_customer_event(self, sid: str, offset: int) -> None:
            notes.append((sid, offset))

    class _RawEvents:
        def __init__(self) -> None:
            self.docs: list[dict[str, Any]] = []
            self.existing: dict[str, Any] = {}

        async def find_one(self, query: dict[str, Any]) -> Any:
            if query.get("metadata.request_id"):
                return self.existing.get(query["metadata.request_id"])
            return None

    class _Collection:
        def __init__(self) -> None:
            self.raw = _RawEvents()
            self._collection = self.raw
            self.inserted: list[dict[str, Any]] = []

        async def find_one(self, filters: dict[str, Any]) -> Any:
            if filters.get("id"):
                return {"id": filters["id"]["$eq"]}
            return None

        async def insert_one(self, document: dict[str, Any]) -> Any:
            self.inserted.append(document)
            return SimpleNamespace(acknowledged=True)

    fake_self = SimpleNamespace()
    fake_self._event_collection = _Collection()
    fake_self._session_collection = _Collection()
    fake_self._serialize_event = lambda event, sid: {
        "id": event.id,
        "session_id": sid,
        "offset": event.offset,
        "source": event.source.value,
        "kind": event.kind.value,
        "metadata": dict(event.metadata),
    }
    fake_self._deserialize_event = lambda doc: SimpleNamespace(id=doc["id"], offset=doc["offset"])

    import app.services.session_state as ss

    monkeypatch.setattr(ss, "_STATE_SERVICE", _FakeState())

    # 正常写入：原子 offset 10 被记录为 customer pending
    ev = await SessionDocumentStore.create_event(
        fake_self,  # type: ignore[arg-type]
        "s1",  # type: ignore[arg-type]
        EventSource.CUSTOMER,
        EventKind.MESSAGE,
        "t1",
        {"message": "hi"},
        {"request_id": "req-1"},
    )
    assert ev.offset == 10
    assert notes == [("s1", 10)]

    # 幂等：同 session/request_id 返回既有事件，不再插入
    fake_self._event_collection.raw.existing["req-1"] = {
        "id": "ev-existing",
        "offset": 10,
        "source": "customer",
        "kind": "message",
        "session_id": "s1",
        "metadata": {"request_id": "req-1"},
    }
    ev2 = await SessionDocumentStore.create_event(
        fake_self,  # type: ignore[arg-type]
        "s1",  # type: ignore[arg-type]
        EventSource.CUSTOMER,
        EventKind.MESSAGE,
        "t2",
        {"message": "hi again"},
        {"request_id": "req-1"},
    )
    assert ev2.id == "ev-existing"

    # Fencing：处理上下文中 epoch=4 ≠ state.epoch=5 → create_event 拒绝
    with processing_epoch_scope("s1", 4), pytest.raises(RuntimeError):
        await SessionDocumentStore.create_event(
            fake_self,  # type: ignore[arg-type]
            "s1",  # type: ignore[arg-type]
            EventSource.CUSTOMER,
            EventKind.MESSAGE,
            "t3",
            {"message": "fenced"},
            {},
        )


@pytest.mark.asyncio
async def test_worker_drain_fifo_and_failure_dlq__AC_MPOD_20(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker drain：消息1失败重试→DLQ跳过→消息2继续；正常顺序推进游标。"""
    from app.services.session_worker import SessionWorker

    class _FakeState:
        def __init__(self, pending: list[dict[str, Any]]) -> None:
            self.pending = pending
            self.processed = -1
            self.epoch = 0
            self.completed: list[tuple[int, int]] = []
            self.failed: list[tuple[int, bool]] = []

        async def next_pending_customer(self, sid: str) -> dict[str, Any] | None:
            for p in self.pending:
                if p["offset"] > self.processed:
                    return p
            return None

        async def begin_processing(self, sid: str, boundary: int, req: str, pod: str) -> int:
            self.epoch += 1
            return self.epoch

        async def complete_turn(self, sid: str, epoch: int, boundary: int, **kw: Any) -> bool:
            self.completed.append((epoch, boundary))
            self.processed = max(self.processed, boundary)
            return True

        async def agent_message_event_ids(self, sid: str) -> set[str]:
            return set()

        async def agent_message_events(
            self, sid: str, exclude: set[str]
        ) -> list[dict[str, Any]]:
            return []

        async def fail_turn(self, sid: str, epoch: int, boundary: int, err: str, *, advance: bool) -> bool:
            self.failed.append((boundary, advance))
            if advance:
                self.processed = max(self.processed, boundary)
            return True

    class _FakeSessionModule:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.processed_boundaries: list[int] = []
            self._session_store = SimpleNamespace(
                read_session=self._read_session
            )

        async def _read_session(self, sid: str) -> Any:
            return SimpleNamespace(id=sid, mode="auto")

        async def _process_session(self, session: Any) -> None:
            from app.services.session_state import current_boundary_for

            b = current_boundary_for(str(session.id))
            self.processed_boundaries.append(int(b or 0))
            if self.fail and b == 0:
                raise RuntimeError("boom")

    class _FakeClient:
        def __init__(self) -> None:
            self.dlq: list[dict[str, Any]] = []
            self.counters: dict[str, int] = {}

        async def incr(self, key: str) -> int:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

        async def expire(self, key: str, ttl: int) -> None:
            return None

        async def delete(self, key: str) -> None:
            self.counters.pop(key, None)

        async def xadd(self, key: str, fields: dict[str, Any]) -> str:
            self.dlq.append({"key": key, **fields})
            return "1-0"

    # 正常两条顺序 FIFO
    state = _FakeState(
        [{"offset": 0, "request_id": "r1"}, {"offset": 5, "request_id": "r2"}]
    )
    sm = _FakeSessionModule()
    worker: Any = SessionWorker.__new__(SessionWorker)
    worker._state = state
    worker._client = _FakeClient()
    worker._stop = __import__("asyncio").Event()
    worker._settings = SimpleNamespace(session_stream_max_deliveries=2, session_stream_dlq_key="dlq")
    worker._pod_id = "pod-a"
    worker._server = SimpleNamespace(
        container={__import__("parlant.core.app_modules.sessions", fromlist=["SessionModule"]).SessionModule: sm}
    )
    clean, requeue = await worker._drain_session("s1")
    assert clean is True and requeue is False
    assert sm.processed_boundaries == [0, 5]
    assert state.completed == [(1, 0), (2, 5)]

    # 第一条失败：attempt1 未到上限 → 返回 requeue；再把 attempt 设为 max-1 后→ DLQ 跳过并继续消息2
    state2 = _FakeState(
        [{"offset": 0, "request_id": "r1"}, {"offset": 5, "request_id": "r2"}]
    )
    sm2 = _FakeSessionModule(fail=True)
    worker2: Any = SessionWorker.__new__(SessionWorker)
    worker2._state = state2
    worker2._client = _FakeClient()
    worker2._stop = __import__("asyncio").Event()
    worker2._settings = SimpleNamespace(session_stream_max_deliveries=2, session_stream_dlq_key="dlq")
    worker2._pod_id = "pod-a"
    worker2._server = SimpleNamespace(
        container={__import__("parlant.core.app_modules.sessions", fromlist=["SessionModule"]).SessionModule: sm2}
    )
    clean1, requeue1 = await worker2._drain_session("s1")
    assert requeue1 is True and clean1 is False
    assert state2.failed == [(0, False)]
    # 第二次失败达到上限：先 DLQ，再继续 message2
    worker2._client.counters["parlant:session:failures:s1:0"] = 1  # 下一次 incr => 2 == max
    clean2, _requeue2 = await worker2._drain_session("s1")
    assert clean2 is True
    assert state2.failed[-1] == (0, True)
    assert any(x["key"] == "dlq" and x["boundary_offset"] == "0" for x in worker2._client.dlq)


@pytest.mark.asyncio
async def test_worker_stops_on_fencing_failure__AC_MPOD_21() -> None:
    from app.services.session_worker import SessionWorker

    class _FakeState:
        def __init__(self) -> None:
            self.epoch = 0

        async def next_pending_customer(self, sid: str) -> dict[str, Any] | None:
            return {"offset": 0, "request_id": "r1"}

        async def begin_processing(self, sid: str, boundary: int, req: str, pod: str) -> int:
            self.epoch += 1
            return self.epoch

        async def complete_turn(self, sid: str, epoch: int, boundary: int, **kw: Any) -> bool:
            return False  # fencing lost

        async def agent_message_event_ids(self, sid: str) -> set[str]:
            return set()

        async def agent_message_events(
            self, sid: str, exclude: set[str]
        ) -> list[dict[str, Any]]:
            return []

        async def fail_turn(self, *args: Any, **kwargs: Any) -> bool:
            return False

    class _FakeSessionModule:
        def __init__(self) -> None:
            self._session_store = SimpleNamespace(read_session=self._read)

        async def _read(self, sid: str) -> Any:
            return SimpleNamespace(id=sid, mode="auto")

        async def _process_session(self, session: Any) -> None:
            return None

    worker: Any = SessionWorker.__new__(SessionWorker)
    worker._state = _FakeState()
    worker._client = SimpleNamespace()
    worker._stop = __import__("asyncio").Event()
    worker._settings = SimpleNamespace(session_stream_max_deliveries=2, session_stream_dlq_key="dlq")
    worker._pod_id = "pod-a"
    worker._server = SimpleNamespace(
        container={__import__("parlant.core.app_modules.sessions", fromlist=["SessionModule"]).SessionModule: _FakeSessionModule()}
    )
    clean, requeue = await worker._drain_session("s1")
    assert clean is False and requeue is False


@pytest.mark.asyncio
async def test_worker_ledger_push__AC_MPOD_24(monkeypatch: pytest.MonkeyPatch) -> None:
    """worker 本轮新增 agent 消息（chunks/message）推送 server ledger，并携带 turn request_id。"""
    from app.services.session_worker import SessionWorker

    class _FakeState:
        async def agent_message_events(self, sid: str, exclude: set[str]) -> list[dict[str, Any]]:
            assert exclude == {"old-ev"}
            return [
                {
                    "id": "ev-new",
                    "offset": 12,
                    "trace_id": "trace-1",
                    "data": {
                        "chunks": ["E2E ", "正常", None],
                        "participant": {"id": "a1@1.0.0", "display_name": "Agent"},
                    },
                    "metadata": {},
                }
            ]

    captured: dict[str, Any] = {}

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["headers"] = kwargs.get("headers")

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, content: str) -> _FakeResp:
            captured["url"] = url
            captured["body"] = json.loads(content)
            return _FakeResp()

    import json

    import app.services.session_worker as sw

    monkeypatch.setattr(sw.httpx, "AsyncClient", _FakeAsyncClient)
    worker: Any = SessionWorker.__new__(SessionWorker)
    worker._state = _FakeState()
    await worker._push_ledger("s1", "req-turn-1", {"old-ev"})
    assert captured["url"].endswith("/api/internal/sessions/s1/ledger")
    msgs = captured["body"]["messages"]
    assert len(msgs) == 1
    assert msgs[0]["message_id"] == "ev-new"
    assert msgs[0]["request_id"] == "req-turn-1"
    assert msgs[0]["content"] == "E2E 正常"
    assert msgs[0]["status"] == "completed"
    assert msgs[0]["event_offset"] == 12
    assert msgs[0]["trace_id"] == "trace-1"
