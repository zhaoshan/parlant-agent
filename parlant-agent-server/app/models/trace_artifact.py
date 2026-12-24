"""链路观测原始结果 artifact 元数据（MySQL `trace_artifacts`）。

完整 payload 存 MinIO（bucket `parlant-artifacts`，key `trace-artifacts/{trace_id}/{artifact_id}.json`）；
本表只存索引/摘要/过期时间，Langfuse span metadata 用 `raw_ref` 指向下载接口。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.chat_session import Base


class TraceArtifact(Base):
    __tablename__ = "trace_artifacts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(64), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # tool / retriever
    kind: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    span_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content_type: Mapped[str] = mapped_column(String(64), default="application/json")
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    storage_key: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
