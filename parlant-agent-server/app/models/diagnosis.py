"""会话诊断 ORM 实体（MySQL `session_diagnoses`）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.chat_session import Base


class SessionDiagnosis(Base):
    """一次会话诊断任务（异步状态机：pending → running → completed / failed）。"""

    __tablename__ = "session_diagnoses"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # diag_<12hex>
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    agent_id: Mapped[str] = mapped_column(String(64), index=True)
    # 会话台账记录的 agent_version：draft 或正式版本号
    agent_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # draft | published（草稿问答 vs 正式版本问答）
    agent_status: Mapped[str] = mapped_column(String(16), default="published")
    # 诊断时所用 Agent 定义的 sha256（用于识别草稿是否已更新/版本是否变化）
    definition_hash: Mapped[str] = mapped_column(String(64), default="")
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_message_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    model: Mapped[str] = mapped_column(String(128), default="")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
