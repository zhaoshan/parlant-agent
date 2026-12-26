"""共享评估缓存同步（Phase 2）：

- 已发布版本：经 server 内部端口读/写 MinIO 共享快照（内容寻址条目按 id 合并）；
- 草稿 `@draft`：Redis 短 TTL 缓存（key 含 agent_id + draft_fingerprint），不写 OSS；
- 本地 `evaluation_cache.json` 为 L1；草稿条目 id 带 `draft:{agent}:{fp}:` 前缀隔离。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from app.config import get_settings
from app.utils.log_format import log_warning

logger = logging.getLogger(__name__)

_PULL_LOCK = asyncio.Lock()
_LAST_PULL = 0.0
_PULL_MIN_INTERVAL = 2.0
_DRAFT_SAVE_TASKS: set[asyncio.Task[Any]] = set()
_DRAFT_SAVE_LOCK = asyncio.Lock()
_redis_client: Any = None


class EvalCacheSyncError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _evaluator_collections(server: Any) -> tuple[Any, Any]:
    evaluator = getattr(server, "_evaluator", None)
    if evaluator is None:
        raise EvalCacheSyncError(503, "runtime evaluate cache 未初始化")
    return evaluator._guideline_collection, evaluator._journey_collection


async def _merge_docs(collection: Any, docs: list[dict[str, Any]]) -> int:
    if not docs:
        return 0
    lock = collection._lock
    async with lock.writer_lock:
        existing = {str(d.get("id")) for d in collection.documents if isinstance(d, dict)}
        added = 0
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            doc_id = doc.get("id")
            if not doc_id or str(doc_id) in existing:
                continue
            collection.documents.append(doc)
            existing.add(str(doc_id))
            added += 1
    if added:
        await collection._database.flush()
    return added


async def apply_snapshot(server: Any, snapshot: dict[str, Any]) -> dict[str, int]:
    """把快照 entries 合并进本地 _CachedEvaluator collections（幂等，按 id 去重）。"""
    guidelines = snapshot.get("guidelines")
    journeys = snapshot.get("journeys")
    gl_col, jn_col = _evaluator_collections(server)
    g_added = await _merge_docs(
        gl_col, [d for d in guidelines if isinstance(d, dict)] if isinstance(guidelines, list) else []
    )
    j_added = await _merge_docs(
        jn_col, [d for d in journeys if isinstance(d, dict)] if isinstance(journeys, list) else []
    )
    return {"guidelines": g_added, "journeys": j_added}


def collect_published_snapshot(server: Any) -> dict[str, Any]:
    """导出本地评估缓存中非草稿条目（published content-addressed entries）。"""
    gl_col, jn_col = _evaluator_collections(server)
    guidelines = [
        d for d in list(gl_col.documents) if isinstance(d, dict) and not str(d.get("id", "")).startswith("draft:")
    ]
    journeys = [
        d for d in list(jn_col.documents) if isinstance(d, dict) and not str(d.get("id", "")).startswith("draft:")
    ]
    return {"guidelines": guidelines, "journeys": journeys}


def _server_headers() -> dict[str, str]:
    settings = get_settings()
    headers: dict[str, str] = {}
    if settings.internal_token:
        headers["X-Internal-Token"] = settings.internal_token
    return headers


async def pull_published_cache(server: Any, *, force: bool = False) -> dict[str, int]:
    """从 server 拉取共享发布评估缓存并合并入本地 L1（节流；失败降级返回 0）。"""
    global _LAST_PULL
    settings = get_settings()
    if not settings.eval_cache_sync_enabled:
        return {"guidelines": 0, "journeys": 0}
    if getattr(server, "_evaluator", None) is None:
        return {"guidelines": 0, "journeys": 0}
    async with _PULL_LOCK:
        now = time.monotonic()
        if not force and (now - _LAST_PULL) < _PULL_MIN_INTERVAL:
            return {"guidelines": 0, "journeys": 0}
        _LAST_PULL = now
        url = f"{settings.server_base_url}/api/internal/eval-cache"
        try:
            async with httpx.AsyncClient(
                timeout=settings.eval_cache_pull_timeout_seconds,
                trust_env=False,
                headers=_server_headers(),
            ) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                snapshot = resp.json()
        except Exception as exc:  # noqa: BLE001 - 共享缓存拉取失败不阻断加载
            log_warning(
                logger,
                "eval-cache",
                f"拉取共享评估缓存失败（降级使用本地缓存）：{type(exc).__name__}: {exc}",
            )
            return {"guidelines": 0, "journeys": 0}
        try:
            return await apply_snapshot(server, snapshot if isinstance(snapshot, dict) else {})
        except Exception as exc:  # noqa: BLE001 - 合并失败不影响已加载缓存
            log_warning(logger, "eval-cache", f"合并共享评估缓存失败：{type(exc).__name__}: {exc}")
            return {"guidelines": 0, "journeys": 0}


async def upload_published_cache(server: Any) -> dict[str, Any]:
    """把本地非草稿评估缓存上传 server 合并到 MinIO 共享快照（发布链路调用）。"""
    settings = get_settings()
    if not settings.eval_cache_sync_enabled:
        return {"skipped": True}
    snapshot = collect_published_snapshot(server)
    url = f"{settings.server_base_url}/api/internal/eval-cache/merge"
    try:
        async with httpx.AsyncClient(
            timeout=settings.eval_cache_pull_timeout_seconds,
            trust_env=False,
            headers=_server_headers(),
        ) as client:
            resp = await client.post(url, json=snapshot)
    except httpx.HTTPError as exc:
        raise EvalCacheSyncError(502, f"上传共享评估缓存失败：{type(exc).__name__}: {exc}") from exc
    if resp.status_code >= 400:
        raise EvalCacheSyncError(
            503 if resp.status_code >= 500 else resp.status_code,
            f"上传共享评估缓存失败：HTTP {resp.status_code} {resp.text[:200]}",
        )
    return resp.json()


# ------------------------------------------------------------ 草稿 Redis 短 TTL 缓存
def _draft_key(agent_id: str, fingerprint: str) -> str:
    return f"parlant:eval:draft:{agent_id}:{fingerprint}"


def _draft_prefix(agent_id: str, fingerprint: str) -> str:
    return f"draft:{agent_id}:{fingerprint}:"


async def _get_redis() -> Any:
    global _redis_client
    settings = get_settings()
    if not settings.redis_url:
        return None
    if _redis_client is None:
        import redis.asyncio as aioredis

        _redis_client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=5.0,
        )
    return _redis_client


async def load_draft_cache(server: Any, agent_id: str, fingerprint: str) -> dict[str, int]:
    if getattr(server, "_evaluator", None) is None:
        return {"guidelines": 0, "journeys": 0}
    try:
        client = await _get_redis()
        if client is None:
            return {"guidelines": 0, "journeys": 0}
        raw = await client.get(_draft_key(agent_id, fingerprint))
        if not raw:
            return {"guidelines": 0, "journeys": 0}
        snapshot = json.loads(raw)
        return await apply_snapshot(server, snapshot if isinstance(snapshot, dict) else {})
    except Exception as exc:  # noqa: BLE001 - Redis 不可用降级为本地评估
        log_warning(
            logger,
            "eval-cache",
            f"读取草稿 Redis 评估缓存失败 agent={agent_id}: {type(exc).__name__}: {exc}",
        )
        return {"guidelines": 0, "journeys": 0}


async def save_draft_cache(server: Any, agent_id: str, fingerprint: str) -> int:
    if getattr(server, "_evaluator", None) is None:
        return 0
    gl_col, jn_col = _evaluator_collections(server)
    prefix = _draft_prefix(agent_id, fingerprint)
    snapshot = {
        "guidelines": [d for d in gl_col.documents if isinstance(d, dict) and str(d.get("id", "")).startswith(prefix)],
        "journeys": [d for d in jn_col.documents if isinstance(d, dict) and str(d.get("id", "")).startswith(prefix)],
    }
    total = len(snapshot["guidelines"]) + len(snapshot["journeys"])
    if total == 0:
        return 0
    settings = get_settings()
    try:
        client = await _get_redis()
        if client is None:
            return 0
        await client.set(
            _draft_key(agent_id, fingerprint),
            json.dumps(snapshot, ensure_ascii=False, default=str),
            ex=settings.draft_eval_cache_ttl_seconds,
        )
        return total
    except Exception as exc:  # noqa: BLE001 - 写缓存失败不阻断评估
        log_warning(
            logger,
            "eval-cache",
            f"写入草稿 Redis 评估缓存失败 agent={agent_id}: {type(exc).__name__}: {exc}",
        )
        return 0


async def _save_after_tasks(
    server: Any, agent_id: str, fingerprint: str, tasks: list[asyncio.Task[Any]]
) -> None:
    try:
        await asyncio.gather(*tasks, return_exceptions=True)
        async with _DRAFT_SAVE_LOCK:
            await save_draft_cache(server, agent_id, fingerprint)
    except Exception as exc:  # noqa: BLE001 - 后台保存失败仅告警
        log_warning(logger, "eval-cache", f"草稿评估缓存后台保存失败：{type(exc).__name__}: {exc}")


def schedule_draft_save(
    server: Any, agent_id: str, fingerprint: str, tasks: list[asyncio.Task[Any]]
) -> None:
    """后台等待评估任务完成后写 Redis（有界任务集合，完成即回收）。"""
    task = asyncio.create_task(_save_after_tasks(server, agent_id, fingerprint, tasks))
    _DRAFT_SAVE_TASKS.add(task)
    task.add_done_callback(_DRAFT_SAVE_TASKS.discard)
