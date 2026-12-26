"""会话数据面 patch（Phase 3）：原子 offset、request_id 幂等、fencing、FIFO 边界、Streams 唤醒。

锚点：
- `SessionModule.dispatch_processing_task`：Streams 模式下改为投递 Redis Stream 唤醒（不再本地
  `BackgroundTaskService.restart` 打断当前轮）；关闭开关时走原逻辑（灰度）。
- `SessionDocumentStore.create_event`：Mongo 原子 offset 分配 + `(session_id, request_id)` 幂等 +
  `processing_epoch` fencing + 记录客户消息 pending 提示。
- `SessionDocumentStore.update_session`：fencing（旧 epoch 持有者写 `agent_states` 等失败）。
- `EntityQueries.find_events`：按 `turn_boundary_offset` 隐藏后续客户消息（逐条 FIFO）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from parlant.core.common import ItemNotFoundError, UniqueId, generate_id
from parlant.core.sessions import Event, EventId, EventKind, EventSource

logger = logging.getLogger(__name__)

_PATCHED = False


def install_session_runtime_patches() -> None:
    global _PATCHED
    if _PATCHED:
        return
    from parlant.core.app_modules.sessions import SessionModule
    from parlant.core.entity_cq import EntityQueries
    from parlant.core.sessions import SessionDocumentStore

    from app.patches.patch_guard import assert_anchor

    assert_anchor(SessionModule, "dispatch_processing_task", patch="session-runtime")
    assert_anchor(SessionDocumentStore, "create_event", patch="session-runtime")
    assert_anchor(SessionDocumentStore, "update_session", patch="session-runtime")
    assert_anchor(EntityQueries, "find_events", patch="session-runtime")

    orig_dispatch = SessionModule.dispatch_processing_task
    orig_create_event = SessionDocumentStore.create_event
    orig_update_session = SessionDocumentStore.update_session
    orig_find_events = EntityQueries.find_events

    async def _dispatch(self: Any, session: Any) -> str:
        from app.config import get_settings

        settings = get_settings()
        if (
            settings.runtime_streams_enabled
            and settings.runtime_fifo_enabled
            and settings.redis_url
        ):
            from app.services.session_worker import enqueue_session_wakeup

            await enqueue_session_wakeup(str(session.id))
            return str(self._tracer.trace_id)
        return await orig_dispatch(self, session)

    async def _create_event(
        self: Any,
        session_id: Any,
        source: EventSource,
        kind: EventKind,
        trace_id: str,
        data: Any,
        metadata: Mapping[str, Any] = {},
        creation_utc: datetime | None = None,
    ) -> Event:
        from app.services.session_state import active_epoch_for, get_session_state_service

        state = get_session_state_service()
        raw = getattr(self._event_collection, "_collection", None)
        if state is None or raw is None:
            return await orig_create_event(
                self, session_id, source, kind, trace_id, data, metadata, creation_utc
            )
        sid = str(session_id)
        epoch = active_epoch_for(sid)
        if epoch is not None:
            await state.assert_epoch(sid, epoch)

        # request_id 幂等：同会话同客户 message 重复 POST 返回既有事件（避免双写/双回复）
        if isinstance(metadata, Mapping):
            rid = metadata.get("request_id")
            if rid and source == EventSource.CUSTOMER and kind == EventKind.MESSAGE:
                existing = await raw.find_one(
                    {
                        "session_id": sid,
                        "source": source.value,
                        "kind": kind.value,
                        "metadata.request_id": rid,
                        "deleted": {"$ne": True},
                    }
                )
                if existing is not None:
                    return self._deserialize_event(existing)

        if not await self._session_collection.find_one(filters={"id": {"$eq": session_id}}):
            raise ItemNotFoundError(item_id=UniqueId(sid), message="Session not found")

        creation_utc = creation_utc or datetime.now(UTC)
        event_id = EventId(generate_id())
        last_exc: Exception | None = None
        for _ in range(5):
            offset = await state.allocate_offset(sid)
            event = Event(
                id=event_id,
                source=source,
                kind=kind,
                offset=offset,
                creation_utc=creation_utc,
                trace_id=trace_id,
                data=data,
                metadata=metadata,
                deleted=False,
            )
            try:
                await self._event_collection.insert_one(
                    document=self._serialize_event(event, session_id)
                )
            except Exception as exc:
                if "duplicate" not in type(exc).__name__.lower() and "E11000" not in str(exc):
                    raise
                last_exc = exc
                continue
            if source == EventSource.CUSTOMER and kind == EventKind.MESSAGE:
                await state.note_customer_event(sid, offset)
            return event
        raise RuntimeError(f"create_event offset 冲突重试耗尽 session={sid}: {last_exc}")

    async def _update_session(self: Any, session_id: Any, params: Any) -> Any:
        from app.services.session_state import active_epoch_for, get_session_state_service

        state = get_session_state_service()
        sid = str(session_id)
        epoch = active_epoch_for(sid)
        if state is not None and epoch is not None:
            await state.assert_epoch(sid, epoch)
        return await orig_update_session(self, session_id, params)

    async def _find_events(self: Any, session_id: Any) -> Any:
        from app.services.session_state import (
            current_boundary_for,
            filter_events_for_boundary,
        )

        events = list(await orig_find_events(self, session_id))
        boundary = current_boundary_for(str(session_id))
        return filter_events_for_boundary(events, boundary)

    SessionModule.dispatch_processing_task = _dispatch  # type: ignore[method-assign]
    SessionDocumentStore.create_event = _create_event  # type: ignore[method-assign]
    SessionDocumentStore.update_session = _update_session  # type: ignore[method-assign]
    EntityQueries.find_events = _find_events  # type: ignore[method-assign]
    _PATCHED = True
    logger.info("已安装 session runtime patch（Streams 唤醒/原子 offset/fencing/FIFO 边界）")
