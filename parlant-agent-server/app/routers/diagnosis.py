"""/api/sessions/{session_id}/diagnosis —— 会话诊断（异步任务 + 查询）。

- POST   发起诊断（202；同会话已有 pending/running 时复用返回）
- GET    latest：最近一次诊断（含草稿/版本新鲜度、是否有新消息标记）
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.authz import SESSION_READ, AuthorizationContext, require
from app.services.diagnosis import DiagnosisError

router = APIRouter(prefix="/api/sessions/{session_id}/diagnosis", tags=["diagnosis"])


def _svc(request: Request) -> Any:
    return request.app.state.diagnosis_service


@router.post("", status_code=202)
async def start_diagnosis(
    session_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_READ)),
) -> dict[str, Any]:
    try:
        return await _svc(request).start(session_id, requested_by=ctx.user_id)
    except DiagnosisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/latest")
async def latest_diagnosis(
    session_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_READ)),
) -> dict[str, Any]:
    return {"diagnosis": await _svc(request).latest(session_id)}
