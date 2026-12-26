"""自动仿真仓储（MySQL `sim_configs` / `sim_runs`）。

- `SimConfigRepository`：仿真脚本 CRUD（按 agent_id 作用域隔离）。
- `SimRunRepository`：执行记录状态/进度/逐轮结果；`request_stop` 写停止标记，
  `fail_interrupted` 在服务启动时收敛上次进程遗留的 pending/running 执行。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.databases import MySqlConnection
from app.models.chat_session import Base
from app.models.simulation import SimConfig, SimRun

ACTIVE_RUN_STATUSES = ("pending", "running")

_CONFIG_FIELDS = (
    "name",
    "description",
    "customer_name",
    "customer_id",
    "persona",
    "scenario",
    "goals",
    "end_condition",
    "opening_message",
    "variables",
    "mode",
    "max_turns",
    "turn_timeout_seconds",
)
_RUN_UPDATE_FIELDS = (
    "status",
    "stop_requested",
    "session_id",
    "customer_id",
    "mode",
    "turn_count",
    "max_turns",
    "turns",
    "end_reason",
    "error",
    "progress",
    "started_at",
    "finished_at",
)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _config_to_dict(row: SimConfig) -> dict[str, Any]:
    return {
        "id": row.id,
        "agent_id": row.agent_id,
        "name": row.name,
        "description": row.description,
        "customer_name": row.customer_name,
        "customer_id": row.customer_id,
        "persona": row.persona,
        "scenario": row.scenario,
        "goals": row.goals,
        "end_condition": row.end_condition,
        "opening_message": row.opening_message,
        "variables": row.variables or {},
        "mode": row.mode,
        "max_turns": int(row.max_turns),
        "turn_timeout_seconds": int(row.turn_timeout_seconds),
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _run_to_dict(row: SimRun) -> dict[str, Any]:
    snapshot = row.config_snapshot or {}
    return {
        "id": row.id,
        "agent_id": row.agent_id,
        "config_id": row.config_id,
        "config_name": snapshot.get("name"),
        "status": row.status,
        "stop_requested": bool(row.stop_requested),
        "session_id": row.session_id,
        "customer_id": row.customer_id,
        "mode": row.mode,
        "turn_count": int(row.turn_count or 0),
        "max_turns": int(row.max_turns or 0),
        "turns": row.turns or [],
        "end_reason": row.end_reason,
        "error": row.error,
        "progress": row.progress or {},
        "requested_by": row.requested_by,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class SimConfigRepository:
    def __init__(self, mysql: MySqlConnection) -> None:
        self._mysql = mysql

    async def ensure_schema(self) -> None:
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def create(self, agent_id: str, data: dict[str, Any]) -> dict[str, Any]:
        now = _utcnow()
        row = SimConfig(
            id=f"simcfg_{uuid.uuid4().hex[:12]}",
            agent_id=agent_id,
            name=data["name"],
            description=data.get("description"),
            customer_name=data.get("customer_name") or "仿真客户",
            customer_id=data.get("customer_id"),
            persona=data["persona"],
            scenario=data.get("scenario") or "",
            goals=data.get("goals") or "",
            end_condition=data.get("end_condition") or "",
            opening_message=data.get("opening_message"),
            variables=data.get("variables") or {},
            mode=data.get("mode") or "published",
            max_turns=int(data.get("max_turns") or 8),
            turn_timeout_seconds=int(data.get("turn_timeout_seconds") or 0),
            created_by=data.get("created_by"),
            created_at=now,
            updated_at=now,
        )
        async with self._mysql.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _config_to_dict(row)

    async def get(self, agent_id: str, config_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(
                    select(SimConfig).where(
                        SimConfig.agent_id == agent_id, SimConfig.id == config_id
                    )
                )
            ).scalar_one_or_none()
        return _config_to_dict(row) if row else None

    async def list_by_agent(
        self, agent_id: str, *, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        async with self._mysql.session_factory() as session:
            rows = (
                await session.execute(
                    select(SimConfig)
                    .where(SimConfig.agent_id == agent_id)
                    .order_by(SimConfig.updated_at.desc(), SimConfig.id.desc())
                    .limit(max(1, min(limit, 200)))
                    .offset(max(0, offset))
                )
            ).scalars().all()
        return [_config_to_dict(r) for r in rows]

    async def update(
        self, agent_id: str, config_id: str, data: dict[str, Any]
    ) -> dict[str, Any] | None:
        values: dict[str, Any] = {"updated_at": _utcnow()}
        for key in _CONFIG_FIELDS:
            if key in data:
                values[key] = data[key]
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SimConfig)
                .where(SimConfig.agent_id == agent_id, SimConfig.id == config_id)
                .values(**values)
            )
            await session.commit()
        if getattr(res, "rowcount", 0) == 0:
            return None
        return await self.get(agent_id, config_id)

    async def delete(self, agent_id: str, config_id: str) -> bool:
        from sqlalchemy import delete

        async with self._mysql.session_factory() as session:
            res = await session.execute(
                delete(SimConfig).where(
                    SimConfig.agent_id == agent_id, SimConfig.id == config_id
                )
            )
            await session.commit()
        return bool(getattr(res, "rowcount", 0) > 0)


class SimRunRepository:
    def __init__(self, mysql: MySqlConnection) -> None:
        self._mysql = mysql

    async def ensure_schema(self) -> None:
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def create(self, agent_id: str, data: dict[str, Any]) -> dict[str, Any]:
        now = _utcnow()
        row = SimRun(
            id=f"simrun_{uuid.uuid4().hex[:12]}",
            agent_id=agent_id,
            config_id=data["config_id"],
            config_snapshot=data.get("config_snapshot"),
            status=data.get("status") or "pending",
            stop_requested=False,
            session_id=data.get("session_id"),
            customer_id=data.get("customer_id"),
            mode=data.get("mode") or "published",
            turn_count=int(data.get("turn_count") or 0),
            max_turns=int(data.get("max_turns") or 0),
            turns=data.get("turns") or [],
            end_reason=data.get("end_reason"),
            error=data.get("error"),
            progress=data.get("progress") or {},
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
        return _run_to_dict(row)

    async def get(self, agent_id: str, run_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(
                    select(SimRun).where(SimRun.agent_id == agent_id, SimRun.id == run_id)
                )
            ).scalar_one_or_none()
        return _run_to_dict(row) if row else None

    async def list_by_agent(
        self,
        agent_id: str,
        *,
        config_id: str | None = None,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        stmt = select(SimRun).where(SimRun.agent_id == agent_id)
        if config_id:
            stmt = stmt.where(SimRun.config_id == config_id)
        if status_filter:
            stmt = stmt.where(SimRun.status == status_filter)
        stmt = (
            stmt.order_by(SimRun.created_at.desc(), SimRun.id.desc())
            .limit(max(1, min(limit, 200)))
            .offset(max(0, offset))
        )
        async with self._mysql.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_run_to_dict(r) for r in rows]

    async def update(self, run_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        values: dict[str, Any] = {"updated_at": _utcnow()}
        for key in _RUN_UPDATE_FIELDS:
            if key in data:
                values[key] = data[key]
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SimRun).where(SimRun.id == run_id).values(**values)
            )
            await session.commit()
        if getattr(res, "rowcount", 0) == 0:
            return None
        row = await self._get_by_id(run_id)
        return row

    async def _get_by_id(self, run_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(select(SimRun).where(SimRun.id == run_id))
            ).scalar_one_or_none()
        return _run_to_dict(row) if row else None

    async def request_stop(self, agent_id: str, run_id: str) -> dict[str, Any] | None:
        """原子写停止标记（仅 active run）；幂等：已停止/已结束返回当前行。"""
        async with self._mysql.session_factory() as session:
            await session.execute(
                update(SimRun)
                .where(
                    SimRun.agent_id == agent_id,
                    SimRun.id == run_id,
                    SimRun.status.in_(ACTIVE_RUN_STATUSES),
                )
                .values(stop_requested=True, updated_at=_utcnow())
            )
            await session.commit()
        return await self.get(agent_id, run_id)

    async def list_active_ids(self) -> list[str]:
        async with self._mysql.session_factory() as session:
            rows = (
                await session.execute(
                    select(SimRun.id).where(SimRun.status.in_(ACTIVE_RUN_STATUSES))
                )
            ).scalars().all()
        return [str(r) for r in rows]

    async def fail_interrupted_ids(self, ids: list[str]) -> int:
        if not ids:
            return 0
        now = _utcnow()
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SimRun)
                .where(SimRun.id.in_(ids), SimRun.status.in_(ACTIVE_RUN_STATUSES))
                .values(
                    status="failed",
                    end_reason="interrupted",
                    error="服务重启中断，可重新发起仿真",
                    finished_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        return int(getattr(res, "rowcount", 0) or 0)

    async def fail_interrupted(self) -> int:
        """服务启动时把上次进程遗留的 pending/running 执行标记为 failed（可重跑）。"""
        now = _utcnow()
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                update(SimRun)
                .where(SimRun.status.in_(ACTIVE_RUN_STATUSES))
                .values(
                    status="failed",
                    end_reason="interrupted",
                    error="服务重启中断，请重新发起仿真",
                    finished_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        return int(getattr(res, "rowcount", 0) or 0)
