"""SessionDiagnosisRepository——会话诊断任务台账（MySQL `session_diagnoses`）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.databases import MySqlConnection
from app.models.chat_session import Base
from app.models.diagnosis import SessionDiagnosis

ACTIVE_STATUSES = ("pending", "running")


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _row_to_dict(row: SessionDiagnosis) -> dict[str, Any]:
    return {
        "id": row.id,
        "session_id": row.session_id,
        "agent_id": row.agent_id,
        "agent_version": row.agent_version,
        "agent_status": row.agent_status,
        "definition_hash": row.definition_hash,
        "turn_count": row.turn_count,
        "message_count": row.message_count,
        "last_message_offset": row.last_message_offset,
        "status": row.status,
        "progress": row.progress or {},
        "model": row.model,
        "result": row.result,
        "error": row.error,
        "requested_by": row.requested_by,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class SessionDiagnosisRepository:
    def __init__(self, mysql: MySqlConnection) -> None:
        self._mysql = mysql

    async def ensure_schema(self) -> None:
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def create(self, data: dict[str, Any]) -> dict[str, Any]:
        now = _utcnow()
        row = SessionDiagnosis(
            id=data.get("id") or f"diag_{uuid.uuid4().hex[:12]}",
            session_id=data["session_id"],
            agent_id=data["agent_id"],
            agent_version=data.get("agent_version"),
            agent_status=data.get("agent_status", "published"),
            definition_hash=data.get("definition_hash", ""),
            turn_count=int(data.get("turn_count") or 0),
            message_count=int(data.get("message_count") or 0),
            last_message_offset=data.get("last_message_offset"),
            status=data.get("status", "pending"),
            progress=data.get("progress") or {},
            model=data.get("model", ""),
            result=data.get("result"),
            error=data.get("error"),
            requested_by=data.get("requested_by"),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            created_at=now,
            updated_at=now,
        )
        async with self._mysql.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _row_to_dict(row)

    async def get(self, diagnosis_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(
                    select(SessionDiagnosis).where(SessionDiagnosis.id == diagnosis_id)
                )
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def latest_for_session(self, session_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(
                    select(SessionDiagnosis)
                    .where(SessionDiagnosis.session_id == session_id)
                    .order_by(SessionDiagnosis.created_at.desc(), SessionDiagnosis.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def find_active(self, session_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(
                    select(SessionDiagnosis)
                    .where(
                        SessionDiagnosis.session_id == session_id,
                        SessionDiagnosis.status.in_(ACTIVE_STATUSES),
                    )
                    .order_by(SessionDiagnosis.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def update(self, diagnosis_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        values: dict[str, Any] = {"updated_at": _utcnow()}
        for key in (
            "status", "progress", "result", "error", "model",
            "started_at", "finished_at", "turn_count", "message_count",
            "last_message_offset", "definition_hash", "agent_version", "agent_status",
        ):
            if key in data:
                values[key] = data[key]
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SessionDiagnosis)
                .where(SessionDiagnosis.id == diagnosis_id)
                .values(**values)
            )
            await session.commit()
        if getattr(res, "rowcount", 0) == 0:
            return None
        return await self.get(diagnosis_id)

    async def list_active_ids(self) -> list[str]:
        async with self._mysql.session_factory() as session:
            rows = (
                await session.execute(
                    select(SessionDiagnosis.id).where(
                        SessionDiagnosis.status.in_(ACTIVE_STATUSES)
                    )
                )
            ).scalars().all()
        return [str(r) for r in rows]

    async def fail_interrupted_ids(self, ids: list[str]) -> int:
        if not ids:
            return 0
        now = _utcnow()
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SessionDiagnosis)
                .where(
                    SessionDiagnosis.id.in_(ids),
                    SessionDiagnosis.status.in_(ACTIVE_STATUSES),
                )
                .values(
                    status="failed",
                    error="服务重启中断，请重新发起诊断",
                    finished_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        return int(getattr(res, "rowcount", 0) or 0)

    async def fail_interrupted(self) -> int:
        """服务启动时把上次进程遗留的 pending/running 任务标记为 failed（可重试）。"""
        now = _utcnow()
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SessionDiagnosis)
                .where(SessionDiagnosis.status.in_(ACTIVE_STATUSES))
                .values(
                    status="failed",
                    error="服务重启中断，请重新发起诊断",
                    finished_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        return int(getattr(res, "rowcount", 0) or 0)
