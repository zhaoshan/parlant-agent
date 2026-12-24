"""PlatformSettingRepository——平台配置 MySQL 访问（乐观锁条件更新）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.databases import MySqlConnection
from app.models.chat_session import Base
from app.models.platform_setting import PlatformSetting


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _row_to_dict(row: PlatformSetting) -> dict[str, Any]:
    return {
        "key": row.key,
        "value": row.value or {},
        "version": int(row.version),
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
    }


class PlatformSettingRepository:
    def __init__(self, mysql: MySqlConnection) -> None:
        self._mysql = mysql

    async def ensure_schema(self) -> None:
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def get(self, key: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(select(PlatformSetting).where(PlatformSetting.key == key))
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def list_all(self) -> list[dict[str, Any]]:
        async with self._mysql.session_factory() as session:
            rows = (await session.execute(select(PlatformSetting))).scalars().all()
        return [_row_to_dict(r) for r in rows]

    async def create(self, key: str, value: dict[str, Any], updated_by: str | None) -> dict[str, Any]:
        now = _utcnow()
        row = PlatformSetting(
            key=key, value=value, version=1, updated_by=updated_by, updated_at=now
        )
        async with self._mysql.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _row_to_dict(row)

    async def update_atomic(
        self,
        key: str,
        value: dict[str, Any],
        expected_version: int,
        updated_by: str | None,
    ) -> dict[str, Any] | None:
        """仅当当前 version==expected_version 时更新并 version+1；失败返回 None。"""
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(PlatformSetting)
                .where(PlatformSetting.key == key, PlatformSetting.version == expected_version)
                .values(
                    value=value,
                    version=expected_version + 1,
                    updated_by=updated_by,
                    updated_at=_utcnow(),
                )
            )
            await session.commit()
        if getattr(r, "rowcount", 0) == 0:
            return None
        return await self.get(key)
