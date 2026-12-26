"""发布评估缓存共享服务（Phase 2）：MinIO 内容寻址快照 + 原子合并。

对象：`{bucket}/eval-cache/snapshot.json`：
    {version, updated_at, checksum, guidelines:[{id,...}], journeys:[{id,...}]}
合并按条目 id 去重（内容寻址 hash），草稿 `draft:*` 条目永不入发布缓存；
写入失败抛 EvalCacheError(503)（发布链路据此阻断指针切换）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime
from typing import Any

from app.boundary.minio_client import MinioClient
from app.services.publish_lock import PublishLock, PublishLockError

SNAPSHOT_KEY = "eval-cache/snapshot.json"


class EvalCacheError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _checksum(guidelines: list[dict[str, Any]], journeys: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        {"guidelines": guidelines, "journeys": journeys},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class EvalCacheService:
    def __init__(
        self,
        storage: MinioClient,
        bucket: str,
        *,
        max_entries: int = 5000,
        snapshot_lock: PublishLock | None = None,
    ) -> None:
        self._storage = storage
        self._bucket = bucket
        self._max_entries = max(1, int(max_entries))
        self._lock_obj = snapshot_lock or PublishLock()
        self._local_lock = asyncio.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_at = 0.0
        self._cache_ttl = 300.0

    async def _read_unlocked(self) -> dict[str, Any]:
        try:
            raw = await asyncio.to_thread(self._storage.get_bytes, self._bucket, SNAPSHOT_KEY)
        except Exception as exc:
            code = ""
            response = getattr(exc, "response", None)
            if isinstance(response, dict):
                code = str(response.get("Error", {}).get("Code", ""))
            if code in ("NoSuchKey", "404", "NotFound") or "NoSuchKey" in str(exc):
                return {"guidelines": [], "journeys": [], "checksum": ""}
            raise EvalCacheError(503, f"读取共享评估缓存失败：{type(exc).__name__}") from exc
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise EvalCacheError(503, "共享评估缓存快照损坏（非 JSON）") from exc
        if not isinstance(data, dict):
            raise EvalCacheError(503, "共享评估缓存快照格式错误")
        return {
            "guidelines": [d for d in data.get("guidelines") or [] if isinstance(d, dict)],
            "journeys": [d for d in data.get("journeys") or [] if isinstance(d, dict)],
            "checksum": str(data.get("checksum") or ""),
            "updated_at": data.get("updated_at"),
        }

    async def get_snapshot(self) -> dict[str, Any]:
        async with self._local_lock:
            now = time.monotonic()
            if self._cached is not None and (now - self._cached_at) < self._cache_ttl:
                return self._cached
            snap = await self._read_unlocked()
            self._cached = snap
            self._cached_at = now
            return snap

    @staticmethod
    def _validate_entries(entries: Any, kind: str) -> list[dict[str, Any]]:
        if not isinstance(entries, list):
            raise EvalCacheError(422, f"{kind} 必须是数组")
        out: list[dict[str, Any]] = []
        for item in entries:
            if not isinstance(item, dict):
                raise EvalCacheError(422, f"{kind} 条目必须是对象")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id or len(item_id) > 256:
                raise EvalCacheError(422, f"{kind} 条目缺少合法 id")
            if item_id.startswith("draft:"):
                continue  # 草稿评估缓存不进入共享发布缓存
            out.append(item)
        return out

    async def _merge_locked(
        self, guidelines: list[dict[str, Any]], journeys: list[dict[str, Any]]
    ) -> dict[str, Any]:
        current = self._cached
        if current is None:
            current = await self._read_unlocked()
        merged_g = {str(d["id"]): d for d in current["guidelines"]}
        merged_j = {str(d["id"]): d for d in current["journeys"]}
        for d in guidelines:
            merged_g[str(d["id"])] = d
        for d in journeys:
            merged_j[str(d["id"])] = d
        if len(merged_g) + len(merged_j) > self._max_entries:
            raise EvalCacheError(413, f"共享评估缓存条目超过上限 {self._max_entries}")
        g_list = [merged_g[k] for k in sorted(merged_g)]
        j_list = [merged_j[k] for k in sorted(merged_j)]
        checksum = _checksum(g_list, j_list)
        doc = {
            "version": 1,
            "updated_at": datetime.now(UTC).isoformat(),
            "checksum": checksum,
            "guidelines": g_list,
            "journeys": j_list,
        }
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
        try:
            await asyncio.to_thread(
                self._storage.put_bytes, self._bucket, SNAPSHOT_KEY, raw, "application/json"
            )
        except Exception as exc:
            raise EvalCacheError(503, f"写入共享评估缓存失败：{type(exc).__name__}") from exc
        self._cached = {
            "guidelines": g_list,
            "journeys": j_list,
            "checksum": checksum,
            "updated_at": doc["updated_at"],
        }
        self._cached_at = time.monotonic()
        return {
            "guidelines": len(g_list),
            "journeys": len(j_list),
            "added_guidelines": len(guidelines),
            "added_journeys": len(journeys),
            "checksum": checksum,
        }

    async def merge(self, guidelines: Any, journeys: Any) -> dict[str, Any]:
        g = self._validate_entries(guidelines, "guidelines")
        j = self._validate_entries(journeys, "journeys")
        try:
            async with self._lock_obj.hold("__eval_cache_snapshot__"), self._local_lock:
                return await self._merge_locked(g, j)
        except PublishLockError as exc:
            raise EvalCacheError(exc.status_code, exc.detail) from exc
