"""runtime 共享 Redis 客户端（Streams/租约/计数器；惰性连接）。"""

from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)
_client: Any = None


async def get_redis() -> Any | None:
    global _client
    settings = get_settings()
    if not settings.redis_url:
        return None
    if _client is None:
        import redis.asyncio as aioredis

        _client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=10.0,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        try:
            await _client.aclose()
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭共享 Redis 客户端失败：%s", exc)
        _client = None
