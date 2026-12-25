"""SkillRepository——技能市场元数据（MySQL `skills`）。

- 仅数据访问（无 MinIO/业务编排；编排在 app/services/skills.py）
- 列表支持关键词（name/description/category/tags 模糊）、分类、来源、状态筛选 + 分页
- ORM 实体见 app/models/skill.py（与 chat_session 共享 Base）
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import String, cast, delete, func, or_, select, text, update

from app.databases import MySqlConnection
from app.models.chat_session import Base
from app.models.skill import Skill

SKILL_COLUMNS = (
    "id", "name", "description", "version", "category", "tags", "source", "scope", "is_preset", "owner", "slug",
    "required_env_vars", "frontmatter", "evidence_fusion", "output_contract", "files", "file_count", "total_size", "storage_prefix",
    "status", "created_by", "updated_by", "created_at", "updated_at",
)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # MySQL DATETIME 存 naive UTC


def _row_to_dict(row: Skill) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "version": row.version,
        "category": row.category,
        "tags": row.tags or [],
        "source": row.source,
        "scope": getattr(row, "scope", None) or "agent",
        "is_preset": bool(row.is_preset),
        "owner": row.owner,
        "slug": row.slug,
        "required_env_vars": row.required_env_vars or [],
        "frontmatter": row.frontmatter or {},
        "evidence_fusion": bool(getattr(row, "evidence_fusion", False)),
        "output_contract": getattr(row, "output_contract", None),
        "files": row.files or [],
        "file_count": row.file_count,
        "total_size": row.total_size,
        "storage_prefix": row.storage_prefix,
        "status": row.status,
        "created_by": row.created_by,
        "updated_by": row.updated_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class SkillRepository:
    def __init__(self, mysql: MySqlConnection) -> None:
        self._mysql = mysql

    async def ensure_schema(self) -> None:
        # Skill 与 UserSession/SessionMessage 共享 Base → create_all 一并建表（幂等）
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # 轻量迁移：老表补 is_preset 列（2026-12-21 预置技能保护）
            cols = {
                r[0]
                for r in (
                    await conn.execute(
                        text(
                            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'skills'"
                        )
                    )
                ).fetchall()
            }
            if "is_preset" not in cols:
                await conn.execute(
                    text("ALTER TABLE skills ADD COLUMN is_preset TINYINT(1) NOT NULL DEFAULT 0")
                )
            if "scope" not in cols:
                await conn.execute(
                    text("ALTER TABLE skills ADD COLUMN scope VARCHAR(16) NOT NULL DEFAULT 'agent'")
                )
            if "output_contract" not in cols:
                await conn.execute(
                    text("ALTER TABLE skills ADD COLUMN output_contract JSON NULL")
                )
            if "evidence_fusion" not in cols:
                await conn.execute(
                    text(
                        "ALTER TABLE skills ADD COLUMN evidence_fusion TINYINT(1) NOT NULL DEFAULT 0"
                    )
                )
                # 存量数据迁移：当前仅 eastmoney_financial_search 默认参与证据融合
                await conn.execute(
                    text(
                        "UPDATE skills SET evidence_fusion = 1 "
                        "WHERE name = 'eastmoney_financial_search'"
                    )
                )

    # ------------------------------------------------------------ 写
    async def create(self, data: dict[str, Any]) -> dict[str, Any]:
        now = _utcnow()
        row = Skill(
            id=data["id"],
            name=data["name"],
            description=data.get("description", ""),
            version=data.get("version", "1.0.0"),
            category=data.get("category", ""),
            tags=data.get("tags") or [],
            source=data.get("source", "manual"),
            scope=data.get("scope", "agent"),
            is_preset=bool(data.get("is_preset", False)),
            owner=data.get("owner"),
            slug=data.get("slug"),
            required_env_vars=data.get("required_env_vars") or [],
            frontmatter=data.get("frontmatter") or {},
            evidence_fusion=bool(data.get("evidence_fusion", False)),
            output_contract=data.get("output_contract"),
            files=data.get("files") or [],
            file_count=data.get("file_count", 0),
            total_size=data.get("total_size", 0),
            storage_prefix=data.get("storage_prefix", ""),
            status=data.get("status", "active"),
            created_by=data.get("created_by"),
            updated_by=data.get("updated_by"),
            created_at=now,
            updated_at=now,
        )
        async with self._mysql.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _row_to_dict(row)

    async def replace(self, skill_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """覆盖已有技能的内容/元数据（zip 重新导入 / 覆盖更新用）。"""
        values: dict[str, Any] = {"updated_at": _utcnow()}
        for key in (
            "description", "version", "category", "tags", "source", "scope", "is_preset", "owner", "slug",
            "required_env_vars", "frontmatter", "evidence_fusion", "output_contract", "files", "file_count", "total_size",
            "storage_prefix", "status", "updated_by",
        ):
            if key in data:
                values[key] = data[key]
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(Skill).where(Skill.id == skill_id).values(**values)
            )
            await session.commit()
        if r.rowcount == 0:
            return None
        return await self.get(skill_id)

    async def set_output_contract(
        self, skill_id: str, output_contract: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """更新技能输出契约（None=清除契约）。"""
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(Skill)
                .where(Skill.id == skill_id)
                .values(output_contract=output_contract, updated_at=_utcnow())
            )
            await session.commit()
        if getattr(r, "rowcount", 0) == 0:
            return None
        return await self.get(skill_id)

    async def update(self, skill_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """更新可编辑元数据（description/category/tags/status）。"""
        values: dict[str, Any] = {"updated_at": _utcnow()}
        for key in ("description", "category", "tags", "status", "evidence_fusion", "updated_by"):
            if key in data:
                values[key] = data[key]
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(Skill).where(Skill.id == skill_id).values(**values)
            )
            await session.commit()
        if r.rowcount == 0:
            return None
        return await self.get(skill_id)

    async def delete(self, skill_id: str) -> bool:
        async with self._mysql.session_factory() as session:
            r = await session.execute(delete(Skill).where(Skill.id == skill_id))
            await session.commit()
        return r.rowcount > 0

    # ------------------------------------------------------------ 读
    async def get(self, skill_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(select(Skill).where(Skill.id == skill_id))
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def get_by_name(self, name: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(select(Skill).where(Skill.name == name))
            ).scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def list(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        source: str | None = None,
        scope: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        stmt = select(Skill)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(
                or_(
                    Skill.name.like(like),
                    Skill.description.like(like),
                    Skill.category.like(like),
                    cast(Skill.tags, String).like(like),
                )
            )
        if category:
            stmt = stmt.where(Skill.category == category)
        if source:
            stmt = stmt.where(Skill.source == source)
        if scope:
            stmt = stmt.where(Skill.scope == scope)
        if status:
            stmt = stmt.where(Skill.status == status)
        stmt = stmt.order_by(Skill.updated_at.desc(), Skill.name.asc()).offset(offset).limit(limit)
        async with self._mysql.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_row_to_dict(r) for r in rows]

    async def count(self) -> int:
        async with self._mysql.session_factory() as session:
            return int((await session.execute(select(func.count(Skill.id)))).scalar_one())