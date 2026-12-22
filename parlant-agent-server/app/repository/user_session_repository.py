"""UserSessionRepository——用户会话台账（MySQL `user_sessions`）。

定位：Parlant 会话是引擎级事件源（事实源在 runtime）；本表是 **BFF 用户维度的
可查询台账/索引**——web 端"按用户查会话列表/详情"走这里，事件流详情仍回 runtime。

v2（2026-09-23）扩展——**会话生命周期 + 来源渠道**：
- `source`：会话来源渠道（online 线上正式问答 / simulate 模拟对话 / auto_sim 仿真对话）
- `ended_at` / `ended_reason`：主动关闭（normal）或超时自动失效（timeout）的时间与原因
- **有效性在台账侧判定**（不依赖 runtime sessions.json）：status=active 且未结束 且
  最近活跃在超时窗口内 → valid；否则 invalid + reason（ended / timeout）。

v3（2026-09-23）——**会话所属 Agent 状态/版本**（草稿试跑）：
- `agent_instance_id`：会话实际绑定的 runtime 实例 id（线上=`agent_id`；草稿试跑=`{agent_id}@draft`）
- `agent_version`：线上=发布版本号；草稿="draft"
- `agent_status`：published / draft
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, text, update

from app.databases import MySqlConnection
from app.models.chat_session import Base, UserSession

# 会话来源渠道
SOURCE_ONLINE = "online"  # 线上客户正式问答渠道（可多部署渠道）
SOURCE_SIMULATE = "simulate"  # 模拟对话（web 工作台预览）
SOURCE_AUTO_SIM = "auto_sim"  # 自动仿真（阶段6）
SOURCE_WEB_WIDGET = "web_widget"  # web widget 渠道（阶段5 §5.8；deployment_id 关联部署实例）

# 结束原因
END_NORMAL = "normal"  # 客户/用户主动关闭
END_TIMEOUT = "timeout"  # 超过超时时间自动失效

# Agent 状态
AGENT_STATUS_PUBLISHED = "published"
AGENT_STATUS_DRAFT = "draft"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # MySQL DATETIME 存 naive UTC


def _row_to_dict(row: UserSession, timeout_seconds: int = 86400) -> dict[str, Any]:
    d = {
        "id": row.id,
        "user_id": row.user_id,
        "session_id": row.session_id,
        "agent_id": row.agent_id,
        "agent_instance_id": row.agent_instance_id,
        "agent_version": row.agent_version,
        "agent_status": row.agent_status,
        "title": row.title,
        "status": row.status,
        "source": row.source,
        "ended_at": row.ended_at,
        "ended_reason": row.ended_reason,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "last_message_at": row.last_message_at,
        "initial_variables": row.initial_variables,
        "mode": row.mode,
        "human_agent_id": row.human_agent_id,
        "handoff_at": row.handoff_at,
        "returned_at": row.returned_at,
        "deployment_id": row.deployment_id,
    }
    # 有效性判定（台账侧，不依赖 runtime）
    now = _utcnow()
    if row.status != "active" or row.ended_at is not None:
        d["valid"] = False
        d["invalid_reason"] = row.ended_reason or END_NORMAL
    else:
        last_active = row.last_message_at or row.created_at
        timed_out = (now - last_active) > timedelta(seconds=timeout_seconds)
        if timed_out:
            d["valid"] = False
            d["invalid_reason"] = END_TIMEOUT
        else:
            d["valid"] = True
            d["invalid_reason"] = None
    return d


class UserSessionRepository:
    def __init__(self, mysql: MySqlConnection, timeout_seconds: int = 86400) -> None:
        self._mysql = mysql
        self._timeout_seconds = timeout_seconds

    async def ensure_schema(self) -> None:
        async with self._mysql.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # 轻量迁移：老表补新列（source / ended_at / ended_reason / agent_*）
            # 注：agent_id 索引由 ORM index=True 经 create_all 创建，无需 ALTER。
            cols = {
                r[0]
                for r in (
                    await conn.execute(
                        text(
                            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user_sessions'"
                        )
                    )
                ).fetchall()
            }
            if "source" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN source VARCHAR(32) NOT NULL DEFAULT 'online'"))
            if "ended_at" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN ended_at DATETIME NULL"))
            if "ended_reason" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN ended_reason VARCHAR(32) NULL"))
            if "agent_instance_id" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN agent_instance_id VARCHAR(96) NULL"))
            if "agent_version" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN agent_version VARCHAR(64) NULL"))
            if "agent_status" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN agent_status VARCHAR(16) NULL"))
            if "initial_variables" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN initial_variables JSON NULL"))
            # 人工转交（M1）：mode 冗余镜像 + 认领坐席 + 转交时间
            if "mode" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN mode VARCHAR(16) NOT NULL DEFAULT 'auto'"))
            if "human_agent_id" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN human_agent_id VARCHAR(64) NULL"))
            if "handoff_at" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN handoff_at DATETIME NULL"))
            if "returned_at" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN returned_at DATETIME NULL"))
            if "deployment_id" not in cols:
                await conn.execute(text("ALTER TABLE user_sessions ADD COLUMN deployment_id VARCHAR(64) NULL"))

    # ------------------------------------------------------------ 写
    async def create(
        self,
        *,
        user_id: str,
        session_id: str,
        agent_id: str,
        title: str | None = None,
        source: str = SOURCE_ONLINE,
        agent_instance_id: str | None = None,
        agent_version: str | None = None,
        agent_status: str | None = None,
        initial_variables: dict[str, Any] | None = None,
        deployment_id: str | None = None,
    ) -> dict[str, Any]:
        now = _utcnow()
        row = UserSession(
            user_id=user_id,
            session_id=session_id,
            agent_id=agent_id,
            agent_instance_id=agent_instance_id or agent_id,
            agent_version=agent_version,
            agent_status=agent_status,
            title=title,
            status="active",
            source=source,
            initial_variables=initial_variables,
            deployment_id=deployment_id,
            created_at=now,
            updated_at=now,
        )
        async with self._mysql.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _row_to_dict(row, self._timeout_seconds)

    async def touch(
        self,
        session_id: str,
        *,
        status: str | None = None,
        title: str | None = None,
        last_message_at: datetime | None = None,
    ) -> None:
        values: dict[str, Any] = {"updated_at": _utcnow()}
        if status is not None:
            values["status"] = status
        if title is not None:
            values["title"] = title
        if last_message_at is not None:
            values["last_message_at"] = last_message_at.replace(tzinfo=None)
        async with self._mysql.session_factory() as session:
            await session.execute(
                update(UserSession).where(UserSession.session_id == session_id).values(**values)
            )
            await session.commit()

    async def close(self, session_id: str, reason: str = END_NORMAL) -> bool:
        """客户/用户主动关闭会话（正常结束）；超时失效由读取侧判定。"""
        now = _utcnow()
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(UserSession)
                .where(UserSession.session_id == session_id)
                .values(status="ended", ended_at=now, ended_reason=reason, updated_at=now)
            )
            await session.commit()
        return r.rowcount > 0

    async def set_handoff(
        self,
        session_id: str,
        *,
        mode: str,
        handoff_at: datetime | None = None,
        human_agent_id: str | None = None,
        clear_human: bool = False,
        new_episode: bool = True,
    ) -> bool:
        """人工转交台账镜像：一次"人工服务回合"的状态机（M2 修订）。

        - mode=manual + new_episode=True（auto→manual 新回合）：写 handoff_at，
          **重置** human_agent_id=NULL、returned_at=NULL（重新转交 = 新回合，
          上一回合的认领/交还让位；历史消息在 session_messages 里可溯）。
        - mode=manual + new_episode=False（已 manual 的幂等镜像）：只刷 mode，
          **不动**认领状态（避免重复转交把已认领的会话打回待接管）。
        - mode=auto（交还 AI）：写 returned_at，**保留** human_agent_id 作
          "谁处理过"的关联记录（坐席台"已结束"列表据此展示）；clear_human=True 才物理清除。
        """
        now = _utcnow()
        values: dict[str, Any] = {"mode": mode, "updated_at": now}
        if mode == "manual":
            if new_episode:
                values["handoff_at"] = handoff_at or now
                values["human_agent_id"] = human_agent_id  # 新回合默认重置为 NULL（待认领）
                values["returned_at"] = None
        else:  # 交还 AI
            values["returned_at"] = now
            if clear_human:
                values["human_agent_id"] = None
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(UserSession)
                .where(UserSession.session_id == session_id)
                .values(**values)
            )
            await session.commit()
        return r.rowcount > 0

    # ------------------------------------------------------------ 人工坐席（M2 认领/队列）
    async def claim_handoff(self, session_id: str, human_agent_id: str) -> bool:
        """原子认领（M2 竞争安全）：仅当未认领时写入 human_agent_id。

        UPDATE ... WHERE human_agent_id IS NULL——并发两个坐席抢单只有一个 rowcount=1，
        天然防抢单（DB 行锁串行化），无需分布式锁。
        """
        async with self._mysql.session_factory() as session:
            r = await session.execute(
                update(UserSession)
                .where(
                    UserSession.session_id == session_id,
                    UserSession.mode == "manual",
                    UserSession.human_agent_id.is_(None),
                )
                .values(human_agent_id=human_agent_id, updated_at=_utcnow())
            )
            await session.commit()
        return r.rowcount > 0

    async def list_handoff(
        self,
        *,
        scope: str,
        human_agent_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """坐席台队列（M2）：
        pending=待接管（manual 且未认领）、mine=我接入的（manual 且我认领）、
        closed=已完结的人工服务回合（**交还 AI**（returned_at 非空，含"谁处理的"记录）
        或**会话已结束**（status != active））——覆盖"交还后从队列消失无迹可查"的缺口。
        """
        stmt = select(UserSession).where(UserSession.handoff_at.isnot(None))
        if scope == "pending":
            stmt = stmt.where(
                UserSession.mode == "manual",
                UserSession.human_agent_id.is_(None),
                UserSession.status == "active",
            )
        elif scope == "mine":
            stmt = stmt.where(
                UserSession.mode == "manual",
                UserSession.human_agent_id == human_agent_id,
                UserSession.status == "active",
            )
        elif scope == "closed":
            stmt = stmt.where(
                or_(
                    UserSession.returned_at.isnot(None),
                    UserSession.status != "active",
                )
            )
        order_col = UserSession.returned_at if scope == "closed" else UserSession.handoff_at
        stmt = stmt.order_by(order_col.desc()).limit(limit)
        async with self._mysql.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_row_to_dict(r, self._timeout_seconds) for r in rows]

    # ------------------------------------------------------------ 读
    async def list(
        self,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        source: str | None = None,
        session_id_like: str | None = None,
        status_filter: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """通用查询：按用户 / Agent / 来源渠道 / sessionId 模糊 / 有效性状态过滤；全部条件可空。

        `status_filter`：active=进行中（status=active 且未结束且未超时）；ended=已结束
        （正常结束或超时失效）——与 `_row_to_dict` 的有效性判定保持一致。
        """
        stmt = select(UserSession)
        if user_id:
            stmt = stmt.where(UserSession.user_id == user_id)
        if agent_id:
            stmt = stmt.where(UserSession.agent_id == agent_id)
        if source:
            stmt = stmt.where(UserSession.source == source)
        if session_id_like:
            stmt = stmt.where(UserSession.session_id.like(f"%{session_id_like}%"))
        if status_filter:
            cutoff = _utcnow() - timedelta(seconds=self._timeout_seconds)
            # 最近活跃 = COALESCE(last_message_at, created_at)
            last_active = func.coalesce(UserSession.last_message_at, UserSession.created_at)
            if status_filter == "active":
                stmt = stmt.where(
                    and_(
                        UserSession.status == "active",
                        UserSession.ended_at.is_(None),
                        last_active >= cutoff,
                    )
                )
            elif status_filter == "ended":
                stmt = stmt.where(
                    or_(
                        UserSession.status != "active",
                        UserSession.ended_at.isnot(None),
                        last_active < cutoff,
                    )
                )
        stmt = stmt.order_by(UserSession.updated_at.desc()).offset(offset).limit(limit)
        async with self._mysql.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_row_to_dict(r, self._timeout_seconds) for r in rows]

    async def list_by_user(self, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return await self.list(user_id=user_id, limit=limit)

    async def stats_by_deployment(self, agent_id: str) -> dict[str, dict[str, Any]]:
        """按部署实例聚合会话数 / 最近活跃时间（渠道部署页实例统计用）。"""
        async with self._mysql.session_factory() as session:
            rows = (
                await session.execute(
                    select(
                        UserSession.deployment_id,
                        func.count(UserSession.id),
                        func.max(func.coalesce(UserSession.last_message_at, UserSession.created_at)),
                    )
                    .where(UserSession.agent_id == agent_id, UserSession.deployment_id.isnot(None))
                    .group_by(UserSession.deployment_id)
                )
            ).all()
        return {
            did: {"session_count": int(cnt or 0), "last_session_at": last}
            for did, cnt, last in rows
        }

    async def get(self, session_id: str) -> dict[str, Any] | None:
        async with self._mysql.session_factory() as session:
            row = (
                await session.execute(
                    select(UserSession).where(UserSession.session_id == session_id)
                )
            ).scalar_one_or_none()
        return _row_to_dict(row, self._timeout_seconds) if row else None

    async def delete(self, session_id: str) -> bool:
        async with self._mysql.session_factory() as session:
            res = await session.execute(
                delete(UserSession).where(UserSession.session_id == session_id)
            )
            await session.commit()
        return res.rowcount > 0
