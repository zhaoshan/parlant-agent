"""内部端点：runtime 拉取平台配置（X-Internal-Token）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.routers.internal.agents import require_internal_token

router = APIRouter(prefix="/api/internal/settings", tags=["internal"])


@router.get("/evidence_fusion", dependencies=[Depends(require_internal_token)])
async def get_evidence_fusion_settings(request: Request) -> dict[str, Any]:
    svc = request.app.state.platform_settings_service
    row = await svc.get("evidence_fusion")
    if not row:
        return {"key": "evidence_fusion", "value": {}, "version": 0, "updated_at": None}
    return {
        "key": "evidence_fusion",
        "value": row.get("value") or {},
        "version": row.get("version", 0),
        "updated_at": row.get("updated_at"),
    }
