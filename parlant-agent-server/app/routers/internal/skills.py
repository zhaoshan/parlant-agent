"""面向 parlant-agent-runtime 的**内部端点**（技能调用，不面向前端）。

runtime 内置工具 `invoke_skill` 经此执行技能：技能文件在 MinIO（server 独占访问），
server 下载到临时目录 → 运行 `scripts/*.py` 子进程（超时 / 输出截断 / 环境变量注入）→
返回结果给 runtime 作为 ToolResult。鉴权同其它 internal 端点：X-Internal-Token。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.routers.internal.agents import require_internal_token
from app.services.skills import SkillError

router = APIRouter(prefix="/api/internal", tags=["internal"])


class SkillInvokeBody(BaseModel):
    skill: str
    input: str = ""


@router.post("/skills/invoke", dependencies=[Depends(require_internal_token)])
async def invoke_skill(body: SkillInvokeBody, request: Request) -> dict[str, Any]:
    """执行技能（按名）：{skill, input} → {status, skill, exit_code, output|error, truncated}。"""
    try:
        return await request.app.state.skill_service.invoke(body.skill, body.input)
    except SkillError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
