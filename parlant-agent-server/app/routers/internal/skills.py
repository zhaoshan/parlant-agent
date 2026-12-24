"""面向 parlant-agent-runtime 的**内部端点**（技能调用，不面向前端）。

runtime 内置工具 `invoke_skill` 经此执行技能：技能文件在 MinIO（server 独占访问），
server 下载到临时目录 → 运行 `scripts/*.py` 子进程（超时 / 输出截断 / 环境变量注入）→
返回结果给 runtime 作为 ToolResult。鉴权同其它 internal 端点：X-Internal-Token。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.routers.internal.agents import require_internal_token
from app.services.skills import ERR_INTERNAL, SkillError
from app.utils.log_format import log_warning

router = APIRouter(prefix="/api/internal", tags=["internal"])


class SkillInvokeBody(BaseModel):
    skill: str
    input: str = ""


@router.post("/skills/invoke", dependencies=[Depends(require_internal_token)])
async def invoke_skill(body: SkillInvokeBody, request: Request) -> Any:
    """执行技能（按名）：{skill, input} → {status, skill, exit_code, output|error, truncated}。"""
    try:
        return await request.app.state.skill_service.invoke(body.skill, body.input)
    except SkillError as exc:
        # 结构化 error_code（runtime invoke_skill 解析后回传 LLM）；detail 保持可读文案
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "error_code": exc.error_code},
        )
    except Exception as exc:  # noqa: BLE001 - 不让内部堆栈泄漏到 runtime/LLM
        log_warning(logging.getLogger(__name__), "skills", f"invoke 内部错误：{type(exc).__name__}: {exc}")
        return JSONResponse(
            status_code=500,
            content={"detail": "技能执行内部错误", "error_code": ERR_INTERNAL},
        )
