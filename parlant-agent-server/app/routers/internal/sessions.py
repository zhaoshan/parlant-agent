"""面向 parlant-agent-runtime 的**内部端点**（会话相关，不面向前端）。

runtime 内置工具（transfer_to_human 等）经此回调 server：工具本身不持有用户 Bearer，
走服务间信任（X-Internal-Token，鉴权同 agents.py 的 require_internal_token；
server 顶层 AuthzMiddleware 已放行 `/api/internal/*`）。

当前端点：
- POST /api/internal/sessions/{id}/handoff：工具触发人工转交（切 manual + 台账镜像，
  幂等；与坐席台/转接卡片共用 SessionService.handoff，单一事实源）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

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
