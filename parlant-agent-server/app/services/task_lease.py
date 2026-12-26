"""后台任务租约（server 多副本）：诊断/仿真等进程内 asyncio 任务以 Redis 租约标记 owner。

- 启动时 `recover_interrupted` 只回收租约已过期/不存在的 active 任务，不误杀其它副本正在跑的任务；
- 任务执行期间周期心跳续期；结束/取消释放（失败由 TTL 兜底）；
- 未配置 Redis 时返回 None（单副本旧语义）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import uuid
from typing import Any

logger = logging.getLogger(__name__)

_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
else
  return 0
end
"""


class TaskLeaseManager:
    def __init__(
        self,
        redis_url: str,
        *,
        ttl_seconds: float = 180.0,
        heartbeat_seconds: float = 30.0,
    ) -> None:
        self._redis_url = (redis_url or "").strip()
        self._ttl = max(10, int(ttl_seconds))
        self._heartbeat = max(2.0, float(heartbeat_seconds))
        host = os.getenv("HOSTNAME") or socket.gethostname() or "server"
        self.owner = f"{host}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._client: Any = None
        self._release_script: Any = None

    @property
    def enabled(self) -> bool:
        return bool(self._redis_url)

    def key(self, kind: str, task_id: str) -> str:
        return f"parlant:lease:{kind}:{task_id}"

    async def _get_client(self) -> Any:
        if self._client is None:
            import redis.asyncio as aioredis

            self._client = aioredis.from_url(
                self._redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=3.0,
            )
            self._release_script = self._client.register_script(_RELEASE_LUA)
        return self._client

    async def acquire(self, kind: str, task_id: str) -> bool:
        if not self.enabled:
            return True
        try:
            client = await self._get_client()
            await client.set(self.key(kind, task_id), self.owner, ex=self._ttl)
            return True
        except Exception as exc:  # noqa: BLE001 - Redis 不可用仅告警，不阻断任务
            logger.warning("[task-lease] acquire failed kind=%s id=%s: %s", kind, task_id, exc)
            return False

    async def renew(self, kind: str, task_id: str) -> bool:
        if not self.enabled:
            return True
        try:
            client = await self._get_client()
            key = self.key(kind, task_id)
            if (await client.get(key)) != self.owner:
                return False
            await client.expire(key, self._ttl)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[task-lease] renew failed kind=%s id=%s: %s", kind, task_id, exc)
            return False

    async def release(self, kind: str, task_id: str) -> None:
        if not self.enabled:
            return
        try:
            await self._get_client()
            if self._release_script is not None:
                await self._release_script(keys=[self.key(kind, task_id)], args=[self.owner])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[task-lease] release failed kind=%s id=%s: %s", kind, task_id, exc)

    async def is_leased(self, kind: str, task_id: str) -> bool:
        if not self.enabled:
            return False
        try:
            client = await self._get_client()
            return bool(await client.exists(self.key(kind, task_id)))
        except Exception as exc:  # noqa: BLE001 - 查询失败按未持有处理（启动回收）
            logger.warning("[task-lease] exists failed kind=%s id=%s: %s", kind, task_id, exc)
            return False

    async def heartbeat_loop(self, kind: str, task_id: str) -> None:
        while True:
            await asyncio.sleep(self._heartbeat)
            if not await self.renew(kind, task_id):
                return

    @contextlib.asynccontextmanager
    async def hold(self, kind: str, task_id: str) -> Any:
        await self.acquire(kind, task_id)
        hb = asyncio.create_task(self.heartbeat_loop(kind, task_id))
        try:
            yield
        finally:
            hb.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await hb
            await self.release(kind, task_id)

    async def close(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.aclose()
            self._client = None
