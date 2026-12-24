"""内部端点：runtime 上架 tool/retriever 原始结果 artifact（X-Internal-Token）。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.routers.internal.agents import require_internal_token
from app.services.trace_artifacts import TraceArtifactError

router = APIRouter(prefix="/api/internal/artifacts", tags=["internal"])
logger = logging.getLogger(__name__)


class ArtifactCreateBody(BaseModel):
    trace_id: str = Field(max_length=64)
    kind: str = Field(max_length=16)
    name: str = Field(max_length=128)
    payload: Any = None
    session_id: str | None = Field(default=None, max_length=64)
    agent_id: str | None = Field(default=None, max_length=64)
    span_id: str | None = Field(default=None, max_length=64)
    content_type: str = Field(default="application/json", max_length=64)
    artifact_id: str | None = Field(default=None, max_length=64)


@router.post("", dependencies=[Depends(require_internal_token)])
async def create_artifact(body: ArtifactCreateBody, request: Request) -> Any:
    svc = request.app.state.trace_artifact_service
    try:
        return await svc.store(
            body.payload,
            trace_id=body.trace_id,
            kind=body.kind,
            name=body.name,
            session_id=body.session_id,
            agent_id=body.agent_id,
            span_id=body.span_id,
            content_type=body.content_type,
            artifact_id=body.artifact_id,
        )
    except TraceArtifactError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "error_code": exc.error_code},
        )
    except Exception as exc:  # noqa: BLE001 - 不让内部堆栈泄漏到 runtime
        logger.warning("[artifacts] 内部错误 trace_id=%s：%s: %s", body.trace_id, type(exc).__name__, exc)
        return JSONResponse(
            status_code=500,
            content={"detail": "artifact 内部错误", "error_code": "ARTIFACT_INTERNAL_ERROR"},
        )
