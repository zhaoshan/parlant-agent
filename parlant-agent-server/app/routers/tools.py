"""/api/tools/* —— 只读工具目录（web 工具编辑器数据源）。

- GET /api/tools/builtin：runtime 内置工具目录（描述 / 入参 Schema / 超时 / consequential），
  编辑「工具」时 builtin 来源的候选用——选中即带出定义，避免手写定义与 runtime
  @p.tool 实现漂移（runtime 代码是内置工具定义的唯一事实源）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.authz import AGENT_READ, AuthorizationContext, require

tools_router = APIRouter(prefix="/api/tools", tags=["tools"])


@tools_router.get("/builtin")
async def list_builtin_tools(
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> dict[str, Any]:
    """runtime 内置工具目录；runtime 不可达时降级为空目录（前端给出提示）。"""
    try:
        return await request.app.state.runtime_client.builtin_tools()
    except Exception:  # noqa: BLE001 - runtime 不可达降级，不阻断定义编辑
        return {"tools": [], "runtime_unreachable": True}