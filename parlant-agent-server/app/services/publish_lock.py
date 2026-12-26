"""发布互斥锁（Phase 1）：同一 Agent 同时只允许一个发布/回滚临界区。

- 配置 `REDIS_URL` 时使用 Redis `SET NX PX` + token 校验 Lua 释放（多 server 副本安全）；
- 未配置时退回进程内锁（仅单副本开发/测试；多副本必须配置 Redis）；
- Redis 已配置但不可用时 fail-closed 抛 503（不能无锁并发发布）。
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import AsyncIterator

from app.config import get_settings
from app.utils.log_format import log_warning

logger = logging.getLogger(__name__)

_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
else
  return 0
end
"""


class PublishLockError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class PublishLock:
    def __init__(self, redis_url: str = "", ttl_seconds: float = 180.0) -> None:
        self._redis_url = (redis_url or "").strip()
        self._ttl_ms = max(1000, int(ttl_seconds * 1000))
        self._redis: object | None = None
        self._release_script: object | None = None
        self._memory_held: set[str] = set()

    def _key(self, agent_id: str) -> str:
        return f"parlant:lock:publish:{agent_id}"

    async def _client(self) -> object:
        if self._redis is None:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(
                self._redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=5.0,
            )
            self._release_script = self._redis.register_script(_RELEASE_LUA)  # type: ignore[attr-defined]
        return self._redis

    @contextlib.asynccontextmanager
    async def hold(self, agent_id: str) -> AsyncIterator[None]:
        token = uuid.uuid4().hex
        if self._redis_url:
            try:
                client = await self._client()
                ok = await client.set(  # type: ignore[attr-defined]
                    self._key(agent_id), token, nx=True, px=self._ttl_ms
                )
            except Exception as exc:
                log_warning(
                    logger,
                    "publish-lock",
                    f"Redis 发布锁不可用 agent={agent_id}: {type(exc).__name__}: {exc}",
                )
                raise PublishLockError(503, "发布协调存储不可用，无法安全发布，请稍后重试") from exc
            if not ok:
                raise PublishLockError(409, f"Agent '{agent_id}' 正在发布中，请稍后重试")
        else:
            if agent_id in self._memory_held:
                raise PublishLockError(409, f"Agent '{agent_id}' 正在发布中，请稍后重试")
            self._memory_held.add(agent_id)
        try:
            yield
        finally:
            await self._release(agent_id, token)

    async def _release(self, agent_id: str, token: str) -> None:
        if self._redis_url:
            try:
                await self._client()
                script = self._release_script
                if script is not None:
                    await script(keys=[self._key(agent_id)], args=[token])  # type: ignore[operator]
            except Exception as exc:  # noqa: BLE001 - 释放失败靠 TTL 兜底
                log_warning(
                    logger,
                    "publish-lock",
                    f"Redis 发布锁释放失败 agent={agent_id}: {type(exc).__name__}: {exc}",
                )
        else:
            self._memory_held.discard(agent_id)

    async def close(self) -> None:
        if self._redis is not None:
            with contextlib.suppress(Exception):
                await self._redis.aclose()  # type: ignore[attr-defined]
            self._redis = None


def build_publish_lock() -> PublishLock:
    settings = get_settings()
    return PublishLock(settings.redis_url, ttl_seconds=settings.publish_lock_ttl_seconds)
