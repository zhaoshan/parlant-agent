"""会话运行态事实源（Mongo `parlant_sessions`）：

- `runtime_session_state`：processed_offset（已处理到的客户消息 offset）、
  processing_epoch（fencing 单调 epoch）、turn_state；
- `runtime_session_turns`：逐轮 turn 记录（boundary_offset/status/request_id/trace_id）；
- `event_counters`：事件 offset 原子分配器（跨 pod 单调唯一）；
- `events`：幂等迁移 `(session_id, offset)` 唯一索引（有重复则不建并告警）。

Redis 仅做锁/队列/唤醒；本模块是游标与 turn 状态的权威来源。
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

_EVENTS_DB = "parlant_sessions"


class FencingError(RuntimeError):
    """当前处理者 epoch 已过期（失去会话租约），必须停止写入。"""


def filter_events_for_boundary(events: list[Any], boundary: int | None) -> list[Any]:
    """FIFO 边界：隐藏 offset > boundary 的客户消息，保留更早事件与 agent/status/tool 事件。"""
    if boundary is None:
        return events
    out = []
    for e in events:
        kind = getattr(e, "kind", None)
        source = getattr(e, "source", None)
        offset = int(getattr(e, "offset", 0))
        kind_v = getattr(kind, "value", kind)
        source_v = getattr(source, "value", source)
        if (
            kind_v == "message"
            and source_v in ("customer", "customer_ui")
            and offset > boundary
        ):
            continue
        out.append(e)
    return out


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


_ACTIVE_EPOCH: contextvars.ContextVar[tuple[str, int] | None] = contextvars.ContextVar(
    "session_active_epoch", default=None
)
_TURN_BOUNDARY: contextvars.ContextVar[tuple[str, int] | None] = contextvars.ContextVar(
    "session_turn_boundary", default=None
)


@contextmanager
def processing_epoch_scope(session_id: str, epoch: int) -> Iterator[None]:
    token = _ACTIVE_EPOCH.set((session_id, epoch))
    try:
        yield
    finally:
        _ACTIVE_EPOCH.reset(token)


def active_epoch_for(session_id: str) -> int | None:
    cur = _ACTIVE_EPOCH.get()
    if cur is None or cur[0] != session_id:
        return None
    return cur[1]


@contextmanager
def turn_boundary_scope(session_id: str, boundary_offset: int) -> Iterator[None]:
    token = _TURN_BOUNDARY.set((session_id, boundary_offset))
    try:
        yield
    finally:
        _TURN_BOUNDARY.reset(token)


def current_boundary_for(session_id: str) -> int | None:
    cur = _TURN_BOUNDARY.get()
    if cur is None or cur[0] != session_id:
        return None
    return cur[1]


class SessionStateService:
    def __init__(self, mongo_uri: str) -> None:
        self._client: AsyncIOMotorClient[Any] = AsyncIOMotorClient(mongo_uri)
        self._db = self._client[_EVENTS_DB]
        self._state = self._db["runtime_session_state"]
        self._turns = self._db["runtime_session_turns"]
        self._counters = self._db["event_counters"]
        self._events = self._db["events"]
        self.enabled = True

    async def close(self) -> None:
        self._client.close()

    async def ensure_indexes(self) -> None:
        try:
            await self._state.create_index([("session_id", 1)], unique=True)
            await self._turns.create_index(
                [("session_id", 1), ("boundary_offset", 1)], unique=True
            )
            await self._turns.create_index([("session_id", 1), ("started_at", -1)])
            await self._ensure_event_unique_index()
        except Exception as exc:  # noqa: BLE001 - 索引失败仅告警，不阻断启动
            logger.warning("初始化 session runtime 索引失败：%s: %s", type(exc).__name__, exc)

    async def _ensure_event_unique_index(self) -> None:
        try:
            indexes = await self._events.index_information()
            for name, info in indexes.items():
                if info.get("key") == [("session_id", 1), ("offset", 1)] and info.get("unique"):
                    return
            dup = await self._events.aggregate(
                [
                    {"$group": {"_id": {"s": "$session_id", "o": "$offset"}, "n": {"$sum": 1}}},
                    {"$match": {"n": {"$gt": 1}}},
                    {"$limit": 1},
                ]
            ).to_list(length=1)
            if dup:
                logger.warning("events 存在重复 (session_id, offset)，跳过多建唯一索引（原子计数器仍保证新事件唯一）")
                return
            for name, info in indexes.items():
                if info.get("key") == [("session_id", 1), ("offset", 1)]:
                    await self._events.drop_index(name)
            await self._events.create_index(
                [("session_id", 1), ("offset", 1)], unique=True, name="uniq_session_offset"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("迁移 (session_id, offset) 唯一索引失败（保留原子分配器保证）：%s", exc)

    # ------------------------------------------------------------ 事件 offset / pending
    async def allocate_offset(self, session_id: str) -> int:
        """跨 pod 原子分配单调 offset（Mongo event_counters $inc）。"""
        doc = await self._counters.find_one_and_update(
            {"_id": session_id},
            {"$inc": {"next_offset": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if doc is not None:
            return int(doc["next_offset"]) - 1
        latest = await self._events.find_one(
            {"session_id": session_id, "deleted": {"$ne": True}}, sort=[("offset", -1)]
        )
        init_next = int(latest.get("offset", -1)) + 1 if latest else 0
        try:
            await self._counters.insert_one({"_id": session_id, "next_offset": init_next})
        except DuplicateKeyError:
            pass
        doc = await self._counters.find_one_and_update(
            {"_id": session_id},
            {"$inc": {"next_offset": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if doc is None:
            raise RuntimeError(f"分配 event offset 失败 session={session_id}")
        return int(doc["next_offset"]) - 1

    async def note_customer_event(self, session_id: str, offset: int) -> None:
        now = _utcnow()
        await self._state.update_one(
            {"session_id": session_id},
            {
                "$setOnInsert": {
                    "session_id": session_id,
                    "processed_offset": -1,
                    "processing_epoch": 0,
                    "turn_state": "idle",
                },
                "$max": {"latest_customer_offset": offset},
                "$set": {"updated_at": now},
            },
            upsert=True,
        )

    async def next_pending_customer(self, session_id: str) -> dict[str, Any] | None:
        state = await self._state.find_one({"session_id": session_id})
        processed = int(state.get("processed_offset", -1)) if state else -1
        doc = await self._events.find_one(
            {
                "session_id": session_id,
                "source": "customer",
                "kind": "message",
                "deleted": {"$ne": True},
                "offset": {"$gt": processed},
            },
            sort=[("offset", 1)],
        )
        if not doc:
            return None
        meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
        return {
            "id": str(doc.get("id") or ""),
            "offset": int(doc.get("offset", 0)),
            "request_id": str(meta.get("request_id") or ""),
        }

    async def list_pending_sessions(self, limit: int = 200) -> list[str]:
        cursor = self._state.find(
            {"$expr": {"$gt": ["$latest_customer_offset", "$processed_offset"]}},
            projection={"session_id": 1},
        ).limit(max(1, min(limit, 1000)))
        return [str(d["session_id"]) for d in await cursor.to_list(length=limit)]

    async def get_state(self, session_id: str) -> dict[str, Any] | None:
        return await self._state.find_one({"session_id": session_id})

    async def agent_message_event_ids(self, session_id: str) -> set[str]:
        cursor = self._events.find(
            {
                "session_id": session_id,
                "source": "ai_agent",
                "kind": "message",
                "deleted": {"$ne": True},
            },
            projection={"id": 1},
        )
        return {str(d.get("id")) for d in await cursor.to_list(length=1000)}

    async def agent_message_events(
        self, session_id: str, exclude_ids: set[str]
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {
            "session_id": session_id,
            "source": "ai_agent",
            "kind": "message",
            "deleted": {"$ne": True},
        }
        if exclude_ids:
            query["id"] = {"$nin": list(exclude_ids)}
        cursor = self._events.find(query).sort("offset", 1).limit(200)
        return [dict(d) for d in await cursor.to_list(length=200)]

    async def current_epoch(self, session_id: str) -> int:
        state = await self._state.find_one({"session_id": session_id})
        return int(state.get("processing_epoch", 0)) if state else 0

    async def assert_epoch(self, session_id: str, epoch: int) -> None:
        cur = await self.current_epoch(session_id)
        if cur != epoch:
            raise FencingError(f"session={session_id} epoch 已过期：{epoch} != {cur}")

    # ------------------------------------------------------------ turn / fencing
    async def begin_processing(
        self, session_id: str, boundary_offset: int, request_id: str, pod_id: str
    ) -> int:
        now = _utcnow()
        state = await self._state.find_one_and_update(
            {"session_id": session_id},
            {
                "$inc": {"processing_epoch": 1},
                "$set": {
                    "turn_state": "processing",
                    "current_request_id": request_id,
                    "boundary_offset": boundary_offset,
                    "owner_pod": pod_id,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "session_id": session_id,
                    "processed_offset": -1,
                    "latest_customer_offset": -1,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        epoch = int((state or {}).get("processing_epoch", 1))
        await self._turns.update_one(
            {"session_id": session_id, "boundary_offset": boundary_offset},
            {
                "$set": {
                    "session_id": session_id,
                    "boundary_offset": boundary_offset,
                    "request_id": request_id,
                    "epoch": epoch,
                    "status": "running",
                    "pod_id": pod_id,
                    "started_at": now,
                    "updated_at": now,
                },
                "$setOnInsert": {"turn_id": f"{session_id}:{boundary_offset}"},
            },
            upsert=True,
        )
        return epoch

    async def complete_turn(
        self,
        session_id: str,
        epoch: int,
        boundary_offset: int,
        *,
        trace_id: str = "",
    ) -> bool:
        now = _utcnow()
        res = await self._state.update_one(
            {"session_id": session_id, "processing_epoch": epoch},
            {
                "$max": {"processed_offset": boundary_offset},
                "$set": {
                    "turn_state": "idle",
                    "current_request_id": "",
                    "updated_at": now,
                },
            },
        )
        if res.matched_count == 0:
            return False
        await self._turns.update_one(
            {"session_id": session_id, "boundary_offset": boundary_offset},
            {
                "$set": {
                    "status": "completed",
                    "trace_id": trace_id,
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return True

    async def fail_turn(
        self,
        session_id: str,
        epoch: int,
        boundary_offset: int,
        error: str,
        *,
        advance: bool,
    ) -> bool:
        now = _utcnow()
        update: dict[str, Any] = {
            "$set": {
                "turn_state": "idle" if advance else "retry_pending",
                "current_request_id": "",
                "updated_at": now,
            }
        }
        if advance:
            update["$max"] = {"processed_offset": boundary_offset}
        res = await self._state.update_one(
            {"session_id": session_id, "processing_epoch": epoch}, update
        )
        if res.matched_count == 0:
            return False
        await self._turns.update_one(
            {"session_id": session_id, "boundary_offset": boundary_offset},
            {
                "$set": {
                    "status": "failed_skipped" if advance else "failed_retry",
                    "error": error[:1000],
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return True


_STATE_SERVICE: SessionStateService | None = None


def set_session_state_service(service: SessionStateService | None) -> None:
    global _STATE_SERVICE
    _STATE_SERVICE = service


def get_session_state_service() -> SessionStateService | None:
    return _STATE_SERVICE
