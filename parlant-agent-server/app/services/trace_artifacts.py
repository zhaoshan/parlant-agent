"""TraceArtifactService——原始工具/检索结果归档（MinIO 存原文 + MySQL 存索引摘要）。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from app.boundary.minio_client import MinioClient
from app.repository.trace_artifact_repository import TraceArtifactRepository
from app.utils.log_format import log_warning

logger = logging.getLogger(__name__)

TRACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ARTIFACT_ID_RE = re.compile(r"^art_[a-f0-9]{12}$")
KINDS = ("tool", "retriever")
ERR_INVALID = "ARTIFACT_INVALID_REQUEST"
ERR_TOO_LARGE = "ARTIFACT_TOO_LARGE"
ERR_STORAGE = "ARTIFACT_STORAGE_UNAVAILABLE"
ERR_NOT_FOUND = "ARTIFACT_NOT_FOUND"


class TraceArtifactError(Exception):
    def __init__(self, status_code: int, detail: str, error_code: str) -> None:
        self.status_code = status_code
        self.detail = detail
        self.error_code = error_code
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def raw_ref_for(trace_id: str, artifact_id: str) -> str:
    return f"/api/traces/{trace_id}/artifacts/{artifact_id}"


def public_metadata(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "artifact_id": row["artifact_id"],
        "trace_id": row["trace_id"],
        "session_id": row.get("session_id"),
        "agent_id": row.get("agent_id"),
        "kind": row["kind"],
        "name": row.get("name", ""),
        "span_id": row.get("span_id"),
        "content_type": row.get("content_type", "application/json"),
        "size": row.get("size", 0),
        "sha256": row.get("sha256", ""),
        "raw_ref": raw_ref_for(row["trace_id"], row["artifact_id"]),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
    }


class TraceArtifactService:
    def __init__(
        self,
        repo: TraceArtifactRepository,
        storage: MinioClient,
        bucket: str,
        *,
        ttl_days: int = 30,
        max_bytes: int = 2 * 1024 * 1024,
    ) -> None:
        self._repo = repo
        self._storage = storage
        self._bucket = bucket
        self._ttl_days = max(1, int(ttl_days))
        self._max_bytes = max(1024, int(max_bytes))

    async def store(
        self,
        payload: Any,
        *,
        trace_id: str,
        kind: str,
        name: str,
        session_id: str | None = None,
        agent_id: str | None = None,
        span_id: str | None = None,
        content_type: str = "application/json",
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        trace_id = str(trace_id or "").strip()
        if not TRACE_ID_RE.match(trace_id):
            raise TraceArtifactError(422, f"trace_id 非法：{trace_id!r}", ERR_INVALID)
        if kind not in KINDS:
            raise TraceArtifactError(422, f"kind 非法：{kind!r}（只支持 tool/retriever）", ERR_INVALID)
        name = str(name or "").strip()[:128]
        if not name:
            raise TraceArtifactError(422, "name 不能为空", ERR_INVALID)
        try:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
        except Exception as exc:
            raise TraceArtifactError(422, f"payload 不是合法 JSON：{exc}", ERR_INVALID) from exc
        if len(raw) > self._max_bytes:
            raise TraceArtifactError(
                413, f"artifact payload 过大：{len(raw)} > {self._max_bytes} bytes", ERR_TOO_LARGE
            )
        if artifact_id is not None and artifact_id != "":
            if not ARTIFACT_ID_RE.match(str(artifact_id)):
                raise TraceArtifactError(422, f"artifact_id 非法：{artifact_id!r}", ERR_INVALID)
            existing = await self._repo.get(str(artifact_id))
            if existing is not None:
                raise TraceArtifactError(409, f"artifact 已存在：{artifact_id}", "ARTIFACT_CONFLICT")
            artifact_id = str(artifact_id)
        else:
            artifact_id = f"art_{uuid.uuid4().hex[:12]}"
        storage_key = f"trace-artifacts/{trace_id}/{artifact_id}.json"
        sha = hashlib.sha256(raw).hexdigest()
        try:
            await asyncio.to_thread(
                self._storage.put_bytes, self._bucket, storage_key, raw, content_type
            )
        except Exception as exc:
            log_warning(
                logger,
                "trace-artifacts",
                f"MinIO 上传失败 trace_id={trace_id} kind={kind} name={name}: {type(exc).__name__}: {exc}",
                trace_id=trace_id,
            )
            raise TraceArtifactError(503, f"artifact 存储不可用：{type(exc).__name__}", ERR_STORAGE) from exc
        now = _utcnow()
        row_data = {
            "artifact_id": artifact_id,
            "trace_id": trace_id,
            "session_id": session_id,
            "agent_id": agent_id,
            "kind": kind,
            "name": name,
            "span_id": span_id,
            "content_type": content_type,
            "size": len(raw),
            "sha256": sha,
            "storage_key": storage_key,
            "created_at": now,
            "expires_at": now + timedelta(days=self._ttl_days),
        }
        try:
            row = await self._repo.create(row_data)
        except Exception as exc:
            try:
                await asyncio.to_thread(self._storage.delete_object, self._bucket, storage_key)
            except Exception as clean_exc:  # noqa: BLE001 - 清理失败不掩盖原始错误
                log_warning(
                    logger,
                    "trace-artifacts",
                    f"元数据失败后清理对象失败 artifact_id={artifact_id}: {type(clean_exc).__name__}",
                    trace_id=trace_id,
                )
            raise TraceArtifactError(500, f"artifact 元数据写入失败：{type(exc).__name__}", "ARTIFACT_DB_ERROR") from exc
        return public_metadata(row)

    async def list(self, trace_id: str) -> list[dict[str, Any]]:
        if not TRACE_ID_RE.match(str(trace_id or "")):
            return []
        rows = await self._repo.list_by_trace(trace_id)
        return [public_metadata(r) for r in rows]

    async def get_content(self, trace_id: str, artifact_id: str) -> tuple[dict[str, Any], bytes]:
        row = await self._repo.get(artifact_id)
        if not row or row.get("trace_id") != trace_id:
            raise TraceArtifactError(404, "artifact 不存在", ERR_NOT_FOUND)
        try:
            raw = await asyncio.to_thread(
                self._storage.get_bytes, self._bucket, row.get("storage_key", "")
            )
        except Exception as exc:
            log_warning(
                logger,
                "trace-artifacts",
                f"MinIO 读取失败 trace_id={trace_id} artifact_id={artifact_id}: {type(exc).__name__}",
                trace_id=trace_id,
            )
            raise TraceArtifactError(503, "artifact 存储不可用", ERR_STORAGE) from exc
        return public_metadata(row), raw

    async def purge_expired(self, limit: int = 200) -> int:
        """清理过期 artifact（MinIO 对象 + MySQL 行）；异常不阻断启动。"""
        removed = 0
        try:
            rows = await self._repo.list_expired(limit=limit)
        except Exception as exc:  # noqa: BLE001
            log_warning(logger, "trace-artifacts", f"过期清理查询失败：{type(exc).__name__}: {exc}")
            return 0
        for row in rows:
            try:
                if row.get("storage_key"):
                    await asyncio.to_thread(
                        self._storage.delete_object, self._bucket, row["storage_key"]
                    )
                await self._repo.delete(row["artifact_id"])
                removed += 1
            except Exception as exc:  # noqa: BLE001
                log_warning(
                    logger,
                    "trace-artifacts",
                    f"过期清理失败 artifact_id={row.get('artifact_id')}: {type(exc).__name__}",
                    trace_id=row.get("trace_id", ""),
                )
        return removed
