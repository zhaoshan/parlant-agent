"""面向 parlant-agent-runtime 的**内部端点**（会话相关，不面向前端）。

runtime 内置工具（transfer_to_human 等）经此回调 server：工具本身不持有用户 Bearer，
走服务间信任（X-Internal-Token，鉴权同 agents.py 的 require_internal_token；
server 顶层 AuthzMiddleware 已放行 `/api/internal/*`）。

当前端点：
- POST /api/internal/sessions/{id}/handoff：工具触发人工转交（切 manual + 台账镜像，
  幂等；与坐席台/转接卡片共用 SessionService.handoff，单一事实源）。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.routers.internal.agents import require_internal_token

router = APIRouter(prefix="/api/internal", tags=["internal"])


class HandoffBody(BaseModel):
    reason: str | None = None  # 转交原因（坐席台展示；LLM 工具入参会传入）


@router.post("/sessions/{session_id}/handoff", dependencies=[Depends(require_internal_token)])
async def handoff(session_id: str, body: HandoffBody, request: Request) -> dict[str, Any]:
    """transfer_to_human 内置工具回调：触发人工转交（幂等）。"""
    return await request.app.state.session_service.handoff(
        session_id, reason=body.reason, actor="tool"
    )


class LedgerMessage(BaseModel):
    message_id: str = Field(min_length=1, max_length=64)
    request_id: str | None = Field(default=None, max_length=64)
    role: Literal["agent", "customer"] = "agent"
    content: str = Field(default="", max_length=200_000)
    status: str = Field(default="completed", max_length=32)
    event_offset: int | None = None
    trace_id: str | None = Field(default=None, max_length=64)
    agent_id: str | None = Field(default=None, max_length=128)
    agent_name: str | None = Field(default=None, max_length=256)
    sender_type: str = Field(default="ai", max_length=16)
    human_agent_id: str | None = Field(default=None, max_length=128)
    human_agent_name: str | None = Field(default=None, max_length=256)


class LedgerBody(BaseModel):
    messages: list[LedgerMessage] = Field(default_factory=list, max_length=100)


@router.post("/sessions/{session_id}/ledger", dependencies=[Depends(require_internal_token)])
async def ingest_ledger(session_id: str, body: LedgerBody, request: Request) -> dict[str, Any]:
    """runtime worker 推送本轮消息（agent 消息等）落 session_messages（幂等 upsert）。"""
    return await request.app.state.session_service.ingest_ledger(
        session_id, [m.model_dump() for m in body.messages]
    )
