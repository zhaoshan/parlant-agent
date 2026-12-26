"""内部端点：共享发布评估缓存读写（runtime ↔ server；server 独占 MinIO 凭据）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.routers.internal.agents import require_internal_token
from app.services.eval_cache import EvalCacheError

router = APIRouter(prefix="/api/internal/eval-cache", tags=["internal"])


class EvalCacheMergeBody(BaseModel):
    guidelines: list[dict[str, Any]] = []
    journeys: list[dict[str, Any]] = []


@router.get("", dependencies=[Depends(require_internal_token)])
async def get_eval_cache(request: Request) -> Any:
    svc = request.app.state.eval_cache_service
    try:
        return await svc.get_snapshot()
    except EvalCacheError as exc:
        return JSONResponse(
            status_code=exc.status_code, content={"detail": exc.detail}
        )


@router.post("/merge", dependencies=[Depends(require_internal_token)])
async def merge_eval_cache(body: EvalCacheMergeBody, request: Request) -> Any:
    svc = request.app.state.eval_cache_service
    try:
        return await svc.merge(body.guidelines, body.journeys)
    except EvalCacheError as exc:
        return JSONResponse(
            status_code=exc.status_code, content={"detail": exc.detail}
        )
