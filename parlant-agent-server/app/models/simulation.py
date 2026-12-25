"""自动仿真（阶段6）：ORM 实体 + 请求 DTO。

- `SimConfig`：仿真脚本（客户模拟器调性/场景/目标/变量/轮次上限），按 `agent_id` 归属。
- `SimRun`：一次后台执行的记录（状态机 pending → running → completed | failed | stopped）。
- `SimConfigBody`：脚本创建/更新请求体（校验字段范围与 customer_id 格式）。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.chat_session import Base

_CUSTOMER_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,64}$")


class SimConfig(Base):
    __tablename__ = "sim_configs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # simcfg_<12hex>
    agent_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_name: Mapped[str] = mapped_column(String(128), default="仿真客户")
    # 固定客户 id（空=每次 run 生成独立客户，避免变量覆盖互相污染）
    customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    persona: Mapped[str] = mapped_column(Text)
    scenario: Mapped[str] = mapped_column(Text, default="")
    goals: Mapped[str] = mapped_column(Text, default="")
    end_condition: Mapped[str] = mapped_column(Text, default="")
    opening_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    variables: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    mode: Mapped[str] = mapped_column(String(16), default="published")
    max_turns: Mapped[int] = mapped_column(Integer, default=8)
    turn_timeout_seconds: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class SimRun(Base):
    __tablename__ = "sim_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # simrun_<12hex>
    agent_id: Mapped[str] = mapped_column(String(64), index=True)
    config_id: Mapped[str] = mapped_column(String(40), index=True)
    config_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mode: Mapped[str] = mapped_column(String(16), default="published")
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    max_turns: Mapped[int] = mapped_column(Integer, default=8)
    turns: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    requested_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class SimConfigBody(BaseModel):
    """仿真脚本创建/更新请求体。"""

    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=4000)
    customer_name: str = Field(default="仿真客户", min_length=1, max_length=128)
    customer_id: str | None = Field(default=None, max_length=64)
    persona: str = Field(min_length=1, max_length=4000, description="客户调性/画像")
    scenario: str = Field(default="", max_length=4000, description="场景背景")
    goals: str = Field(default="", max_length=4000, description="对话目标/策略")
    end_condition: str = Field(default="", max_length=2000, description="结束条件")
    opening_message: str | None = Field(default=None, max_length=4000)
    variables: dict[str, Any] = Field(default_factory=dict, description="变量名→覆盖值")
    mode: Literal["published", "draft"] = "published"
    max_turns: int = Field(default=8, ge=1, le=30)
    turn_timeout_seconds: int = Field(default=0, ge=0, le=600)

    @field_validator("name", "persona", "customer_name")
    @classmethod
    def _strip_required(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("不能为空白")
        return v

    @field_validator("customer_id")
    @classmethod
    def _validate_customer_id(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not _CUSTOMER_ID_RE.match(v):
            raise ValueError("customer_id 仅允许字母、数字、_ . : @ -，长度 1~64")
        return v

    @field_validator("opening_message")
    @classmethod
    def _blank_opening(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("variables")
    @classmethod
    def _validate_variables(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(v) > 100:
            raise ValueError("variables 最多 100 项")
        for key in v:
            if not isinstance(key, str) or not key.strip():
                raise ValueError("variable 名称不能为空")
        return v
