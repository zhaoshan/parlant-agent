"""会话 Streams Worker（Phase 3）：会话租约 + Mongo 权威游标 + drain loop + fencing。

驱动方式：
- HTTP 事件写入（patched `SessionModule.dispatch_processing_task`）只投递 Redis Stream
  wakeup，不再本地 `BackgroundTaskService.restart`；
- 每 pod 启动 N 个 consumer（`session_worker_concurrency`）消费 `session_jobs`；
- 同一会话竞争 Redis 租约（SET NX PX + 续期 + token 校验释放），不同会话并行；
- 持锁 worker 按 Mongo `processed_offset` 找下一条待处理客户消息（逐条 FIFO，借助
  `turn_boundary_scope` 让引擎只看到 <= boundary 的客户消息），处理后条件推进游标；
- 失败重试计数（max deliveries），超过后跳过该条并写 DLQ，后续消息继续处理；
- 崩溃接管：XAUTOCLAIM 认领 idle pending；reconciler 扫描 Mongo pending 会话补投。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import time
import uuid
from typing import Any

import httpx
import structlog

from app.config import get_settings
from app.services.redis_client import get_redis
from app.services.session_state import (
    SessionStateService,
    get_session_state_service,
    processing_epoch_scope,
    turn_boundary_scope,
)
from app.utils.log_format import log_warning

logger = structlog.get_logger()

_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
else
  return 0
end
"""
_RENEW_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('pexpire', KEYS[1], ARGV[2])
else
  return 0
end
"""

_RELEASE_SCRIPT: Any = None
_RENEW_SCRIPT: Any = None
_WORKER: SessionWorker | None = None


async def enqueue_session_wakeup(session_id: str) -> None:
    """投递会话唤醒（Streams）。Redis 未配置/不可用抛异常 → API fail-closed。"""
    settings = get_settings()
    client = await get_redis()
    if client is None:
        raise RuntimeError("Redis 未配置，无法投递会话处理任务")
    await client.xadd(settings.session_stream_key, {"session_id": session_id})


class SessionWorker:
    def __init__(self, server: Any, state: SessionStateService) -> None:
        self._server = server
        self._state = state
        self._settings = get_settings()
        pod = self._settings.pod_id.strip() or os.getenv("HOSTNAME") or socket.gethostname() or "unknown"
        self._pod_id = pod
        self._consumer = f"{pod}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._client: Any = None

    def _lock_key(self, session_id: str) -> str:
        return f"parlant:lock:session:{session_id}"

    async def start(self) -> None:
        global _RELEASE_SCRIPT, _RENEW_SCRIPT
        client = await get_redis()
        if client is None:
            logger.info("[session-worker] Redis 未配置，worker 不启动")
            return
        self._client = client
        if _RELEASE_SCRIPT is None:
            _RELEASE_SCRIPT = client.register_script(_RELEASE_LUA)
            _RENEW_SCRIPT = client.register_script(_RENEW_LUA)
        try:
            await client.xgroup_create(
                self._settings.session_stream_key,
                self._settings.session_stream_group,
                id="0",
                mkstream=True,
            )
        except Exception as exc:  # noqa: BLE001 - BUSYGROUP 表示已存在
            if "BUSYGROUP" not in str(exc):
                logger.warning(f"[session-worker] 创建消费组失败：{type(exc).__name__}: {exc}")
        n = max(1, int(self._settings.session_worker_concurrency))
        for i in range(n):
            self._tasks.append(asyncio.create_task(self._consumer_loop(i)))
        self._tasks.append(asyncio.create_task(self._reconcile_loop()))
        logger.info(
            f"[session-worker] started consumer={self._consumer} concurrency={n} "
            f"stream={self._settings.session_stream_key} group={self._settings.session_stream_group}"
        )

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _consumer_loop(self, _idx: int) -> None:
        import redis.exceptions as redis_exc

        client = self._client
        settings = self._settings
        last_claim = 0.0
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                if now - last_claim >= settings.session_stream_claim_interval_seconds:
                    last_claim = now
                    await self._claim_pending()
                resp = await client.xreadgroup(
                    settings.session_stream_group,
                    self._consumer,
                    {settings.session_stream_key: ">"},
                    count=1,
                    block=settings.session_stream_block_ms,
                )
                if not resp:
                    continue
                for _stream, msgs in resp:
                    for msg_id, fields in msgs:
                        await self._handle_message(str(msg_id), fields)
            except asyncio.CancelledError:
                break
            except redis_exc.ResponseError as exc:
                log_warning(logger, "session-worker", f"Redis 响应错误（稍后重试）：{type(exc).__name__}: {exc}")
                await asyncio.sleep(1.0)
            except Exception as exc:  # noqa: BLE001 - worker 循环不退出
                log_warning(logger, "session-worker", f"consumer 循环异常（稍后重试）：{type(exc).__name__}: {exc}")
                await asyncio.sleep(1.0)

    async def _claim_pending(self) -> None:
        client = self._client
        settings = self._settings
        try:
            res = await client.xautoclaim(
                settings.session_stream_key,
                settings.session_stream_group,
                self._consumer,
                settings.session_stream_claim_min_idle_ms,
                start_id="0-0",
                count=5,
            )
        except Exception as exc:  # noqa: BLE001 - 旧版本/空 PEL 时忽略
            logger.debug(f"[session-worker] xautoclaim skipped: {exc}")
            return
        msgs = res[1] if isinstance(res, (list, tuple)) and len(res) > 1 else []
        for item in msgs or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                await self._handle_message(str(item[0]), item[1])

    async def _handle_message(self, msg_id: str, fields: Any) -> None:
        client = self._client
        settings = self._settings
        if isinstance(fields, dict):
            session_id = fields.get("session_id") or fields.get(b"session_id")
        else:
            session_id = None
        if not session_id:
            await client.xack(settings.session_stream_key, settings.session_stream_group, msg_id)
            return
        sid = str(session_id)
        lock_key = self._lock_key(sid)
        token = uuid.uuid4().hex
        acquired = False
        deadline = time.monotonic() + settings.session_lease_wait_timeout_seconds
        while not self._stop.is_set() and time.monotonic() < deadline:
            try:
                ok = await client.set(
                    lock_key, token, nx=True, px=settings.session_lease_ttl_ms
                )
            except Exception as exc:  # noqa: BLE001
                log_warning(logger, "session-worker", f"获取会话租约失败 session={sid}: {type(exc).__name__}")
                return
            if ok:
                acquired = True
                break
            await asyncio.sleep(0.2)
        if not acquired:
            # 另一 worker 持有租约；保留 unacked 让 XAUTOCLAIM/reconciler 后续接管
            logger.debug(f"[session-worker] 会话租约忙，保留 pending session={sid}")
            return

        renew_stop = asyncio.Event()

        async def _renew() -> None:
            while not renew_stop.is_set() and not self._stop.is_set():
                try:
                    await asyncio.wait_for(renew_stop.wait(), timeout=settings.session_lease_renew_ms / 1000)
                except TimeoutError:
                    pass
                if renew_stop.is_set() or self._stop.is_set():
                    break
                try:
                    if _RENEW_SCRIPT is not None:
                        await _RENEW_SCRIPT(keys=[lock_key], args=[token, str(settings.session_lease_ttl_ms)])
                except Exception as exc:  # noqa: BLE001
                    log_warning(logger, "session-worker", f"续期会话租约失败 session={sid}: {type(exc).__name__}")

        renew_task = asyncio.create_task(_renew())
        clean_drain = False
        requeue = False
        try:
            clean_drain, requeue = await self._drain_session(sid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 单条消息处理失败不影响 worker
            log_warning(logger, "session-worker", f"处理会话消息失败 session={sid}: {type(exc).__name__}: {exc}")
        finally:
            renew_stop.set()
            renew_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await renew_task
            released = False
            try:
                if _RELEASE_SCRIPT is not None:
                    released = bool(await _RELEASE_SCRIPT(keys=[lock_key], args=[token]))
            except Exception as exc:  # noqa: BLE001
                log_warning(logger, "session-worker", f"释放会话租约失败 session={sid}: {type(exc).__name__}")
            if released and requeue:
                try:
                    await client.xadd(settings.session_stream_key, {"session_id": sid})
                except Exception as exc:  # noqa: BLE001
                    log_warning(logger, "session-worker", f"失败重排 wakeup 失败 session={sid}: {type(exc).__name__}")
            if released and (clean_drain or requeue):
                try:
                    await client.xack(settings.session_stream_key, settings.session_stream_group, msg_id)
                except Exception as exc:  # noqa: BLE001
                    log_warning(logger, "session-worker", f"XACK 失败 session={sid}: {type(exc).__name__}")
            elif not released:
                log_warning(logger, "session-worker", f"会话租约释放校验失败（疑似 fencing/过期）session={sid}")

    async def _drain_session(self, sid: str) -> tuple[bool, bool]:
        """持锁处理该会话全部待处理客户消息；返回 (clean_drain, requeue_on_failure)。"""
        from parlant.core.app_modules.sessions import SessionModule

        client = self._client
        settings = self._settings
        session_module = self._server.container[SessionModule]
        while not self._stop.is_set():
            pending = await self._state.next_pending_customer(sid)
            if pending is None:
                return True, False
            boundary = int(pending["offset"])
            request_id = str(pending.get("request_id") or "")
            session = await session_module._session_store.read_session(sid)
            epoch = await self._state.begin_processing(sid, boundary, request_id, self._pod_id)
            if str(getattr(session, "mode", "auto")) == "manual":
                ok = await self._state.complete_turn(sid, epoch, boundary)
                if not ok:
                    log_warning(logger, "session-worker", f"fencing 失败（manual 跳过）session={sid} epoch={epoch}")
                    return False, False
                continue
            started = time.monotonic()
            before_agent_ids = await self._state.agent_message_event_ids(sid)
            try:
                with (
                    processing_epoch_scope(sid, epoch),
                    turn_boundary_scope(sid, boundary),
                ):
                    await session_module._process_session(session)
            except Exception as exc:  # noqa: BLE001 - 单轮失败按重试/DLQ 语义处理
                err = f"{type(exc).__name__}: {exc}"
                attempt = await self._incr_failure(sid, boundary)
                if attempt < int(settings.session_stream_max_deliveries):
                    ok = await self._state.fail_turn(
                        sid, epoch, boundary, err, advance=False
                    )
                    if not ok:
                        log_warning(logger, "session-worker", f"fencing 失败（失败重试）session={sid} epoch={epoch}")
                        return False, False
                    log_warning(
                        logger,
                        "session-worker",
                        f"turn 处理失败将重试 session={sid} offset={boundary} attempt={attempt} error={err[:200]}",
                    )
                    return False, True
                ok = await self._state.fail_turn(sid, epoch, boundary, err, advance=True)
                await self._clear_failure(sid, boundary)
                if not ok:
                    log_warning(logger, "session-worker", f"fencing 失败（DLQ）session={sid} epoch={epoch}")
                    return False, False
                logger.error(
                    f"[session-worker] turn 永久失败已跳过（进入 DLQ）session={sid} "
                    f"offset={boundary} error={err[:200]}"
                )
                with contextlib.suppress(Exception):
                    await client.xadd(
                        settings.session_stream_dlq_key,
                        {
                            "session_id": sid,
                            "boundary_offset": str(boundary),
                            "request_id": request_id,
                            "error": err[:500],
                        },
                    )
                continue
            else:
                ok = await self._state.complete_turn(
                    sid, epoch, boundary, trace_id=""
                )
                if not ok:
                    log_warning(logger, "session-worker", f"fencing 失败（完成推进）session={sid} epoch={epoch}")
                    return False, False
                await self._clear_failure(sid, boundary)
                await self._push_ledger(sid, request_id, before_agent_ids)
                logger.info(
                    f"[session-worker] turn completed session={sid} offset={boundary} "
                    f"processing_ms={(time.monotonic() - started) * 1000:.0f}"
                )
        return False, False

    async def _push_ledger(
        self, sid: str, request_id: str, before_agent_ids: set[str]
    ) -> None:
        """本轮新增 agent 消息推送 server internal ledger（不依赖 SSE/连接；失败重试后告警）。"""
        try:
            events = await self._state.agent_message_events(sid, before_agent_ids)
        except Exception as exc:  # noqa: BLE001 - ledger 源查询失败不影响处理主链路
            log_warning(logger, "session-worker", f"查询本轮 agent 消息失败 session={sid}: {type(exc).__name__}")
            return
        if not events:
            return
        messages: list[dict[str, Any]] = []
        for ev in events:
            raw_data = ev.get("data")
            data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            chunks = data.get("chunks")
            if isinstance(chunks, list):
                completed = bool(chunks) and chunks[-1] is None
                content = "".join(str(c) for c in chunks if c is not None)
                status = "completed" if completed else "streaming"
            else:
                content = str(data.get("message") or "")
                status = "completed"
            raw_participant = data.get("participant")
            participant: dict[str, Any] = (
                raw_participant if isinstance(raw_participant, dict) else {}
            )
            trace_id = ev.get("trace_id")
            if trace_id in (None, "", "<main>"):
                trace_id = None
            messages.append(
                {
                    "message_id": str(ev.get("id") or ""),
                    "request_id": request_id,
                    "role": "agent",
                    "content": content,
                    "status": status,
                    "event_offset": ev.get("offset"),
                    "trace_id": trace_id,
                    "agent_id": participant.get("id"),
                    "agent_name": participant.get("display_name"),
                    "sender_type": "ai",
                }
            )
        messages = [m for m in messages if m["message_id"]]
        if not messages:
            return
        settings = get_settings()
        url = f"{settings.server_base_url}/api/internal/sessions/{sid}/ledger"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if settings.internal_token:
            headers["X-Internal-Token"] = settings.internal_token
        for attempt in range(1, 4):
            try:
                async with httpx.AsyncClient(
                    timeout=8.0, trust_env=False, headers=headers
                ) as client:
                    resp = await client.post(url, content=json.dumps({"messages": messages}))
                    resp.raise_for_status()
                return
            except Exception as exc:  # noqa: BLE001 - 重试后告警不阻断会话
                if attempt >= 3:
                    log_warning(
                        logger,
                        "session-worker",
                        f"ledger 推送失败（重试耗尽）session={sid} count={len(messages)}: "
                        f"{type(exc).__name__}: {exc}",
                    )
                    return
                await asyncio.sleep(0.3 * attempt)

    async def _incr_failure(self, sid: str, boundary: int) -> int:
        try:
            key = f"parlant:session:failures:{sid}:{boundary}"
            n = int(await self._client.incr(key))
            await self._client.expire(key, 3600)
            return n
        except Exception:  # noqa: BLE001
            return 1

    async def _clear_failure(self, sid: str, boundary: int) -> None:
        with contextlib.suppress(Exception):
            await self._client.delete(f"parlant:session:failures:{sid}:{boundary}")

    async def _reconcile_loop(self) -> None:
        client = self._client
        settings = self._settings
        interval = max(1.0, settings.session_stream_reconcile_ms / 1000)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                break
            except TimeoutError:
                pass
            try:
                sids = await self._state.list_pending_sessions(limit=200)
            except Exception as exc:  # noqa: BLE001
                log_warning(logger, "session-worker", f"reconciler 查询 pending 失败：{type(exc).__name__}")
                continue
            for sid in sids:
                if self._stop.is_set():
                    break
                if await client.exists(self._lock_key(sid)):
                    continue
                marker = f"parlant:session:reconcile:{sid}"
                try:
                    if await client.set(marker, "1", nx=True, px=int(interval * 2000)):
                        await client.xadd(settings.session_stream_key, {"session_id": sid})
                except Exception as exc:  # noqa: BLE001
                    log_warning(logger, "session-worker", f"reconciler 补投失败 session={sid}: {type(exc).__name__}")


async def start_session_worker(server: Any) -> SessionWorker | None:
    global _WORKER
    settings = get_settings()
    if not settings.redis_url or not settings.runtime_streams_enabled:
        return None
    state = get_session_state_service()
    if state is None:
        logger.warning("[session-worker] session_state 未初始化，跳过启动")
        return None
    worker = SessionWorker(server, state)
    await worker.start()
    _WORKER = worker
    return worker


async def stop_session_worker() -> None:
    global _WORKER
    if _WORKER is not None:
        await _WORKER.stop()
        _WORKER = None
