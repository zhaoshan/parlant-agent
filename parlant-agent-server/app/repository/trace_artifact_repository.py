"""TraceArtifactRepository——artifact 元数据（MySQL `trace_artifacts`）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select

from app.databases import MySqlConnection
from app.models.chat_session import Base
from app.models.trace_artifact import TraceArtifact


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _row_to_dict(row: TraceArtifact) -> dict[str, Any]:
    return {
        "artifact_id": row.id,
        "trace_id": row.trace_id,
        "session_id": row.session_id,
        "agent_id": row.agent_id,
        "kind": row.kind,
        "name": row.name,
        "span_id": row.span_id,
        "content_type": row.content_type,
        "size": row.size,
        "sha256": row.sha256,
        "storage_key": row.storage_key,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
    }


class TraceArtifactRepository:
    def __init__(self, mysql: MySqlConnection) -> None:
        self._mysql = mysql

    async def ensure_schema(self) -> None:
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def create(self, data: dict[str, Any]) -> dict[str, Any]:
        row = TraceArtifact(
            id=data["artifact_id"],
            trace_id=data["trace_id"],
            session_id=data.get("session_id"),
            agent_id=data.get("agent_id"),
            kind=data["kind"],
            name=data.get("name", ""),
            span_id=data.get("span_id"),
            content_type=data.get("content_type", "application/json"),
            size=int(data.get("size", 0)),
            sha256=data.get("sha256", ""),
            storage_key=data.get("storage_key", ""),
            created_at=data.get("created_at") or _utcnow(),
            expires_at=data.get("expires_at"),
        )
        async with self._mysql.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _row_to_dict(row)

    async def get(self, artifact_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(select(TraceArtifact).where(TraceArtifact.id == artifact_id))
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def list_by_trace(self, trace_id: str) -> list[dict[str, Any]]:
        async with self._mysql.session_factory() as session:
            rows = (
                await session.execute(
                    select(TraceArtifact)
                    .where(TraceArtifact.trace_id == trace_id)
                    .order_by(TraceArtifact.created_at.desc())
                )
            ).scalars().all()
        return [_row_to_dict(r) for r in rows]

    async def list_expired(self, now: datetime | None = None, limit: int = 200) -> list[dict[str, Any]]:
        cutoff = now or _utcnow()
        async with self._mysql.session_factory() as session:
            rows = (
                await session.execute(
                    select(TraceArtifact)
                    .where(TraceArtifact.expires_at.is_not(None), TraceArtifact.expires_at < cutoff)
                    .limit(limit)
                )
            ).scalars().all()
        return [_row_to_dict(r) for r in rows]

    async def delete(self, artifact_id: str) -> bool:
        async with self._mysql.session_factory() as session:
            r = await session.execute(delete(TraceArtifact).where(TraceArtifact.id == artifact_id))
            await session.commit()
        return getattr(r, "rowcount", 0) > 0
