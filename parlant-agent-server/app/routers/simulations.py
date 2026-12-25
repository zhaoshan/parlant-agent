"""自动仿真 API（阶段6，docs/specs/auto-simulation.md）。

按 `agent_id` 作用域（脚本/执行记录均归属当前 Agent）：
- `/api/agents/{agent_id}/sim-configs`：仿真脚本 CRUD + 发起执行（POST /{id}/runs）
- `/api/agents/{agent_id}/sim-runs`：执行记录列表/详情/停止
读接口 SESSION_READ、写接口 SESSION_SEND（复用会话权限点）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.authz import SESSION_READ, SESSION_SEND, AuthorizationContext, require
from app.models.simulation import SimConfigBody
from app.services.simulation import SimulationError

configs_router = APIRouter(
    prefix="/api/agents/{agent_id}/sim-configs", tags=["auto-sim-configs"]
)
runs_router = APIRouter(prefix="/api/agents/{agent_id}/sim-runs", tags=["auto-sim-runs"])


def _svc(request: Request) -> Any:
    return request.app.state.simulation_service


@configs_router.get("")
async def list_configs(
    agent_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthorizationContext = Depends(require(SESSION_READ)),
) -> dict[str, Any]:
    return await _svc(request).list_configs(agent_id, limit=limit, offset=offset)


@configs_router.post("", status_code=201)
async def create_config(
    agent_id: str,
    body: SimConfigBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_SEND)),
) -> dict[str, Any]:
    return await _svc(request).create_config(agent_id, body, operator=ctx.user_id)


@configs_router.get("/{config_id}")
async def get_config(
    agent_id: str,
    config_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_READ)),
) -> dict[str, Any]:
    try:
        return await _svc(request).get_config(agent_id, config_id)
    except SimulationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@configs_router.put("/{config_id}")
async def update_config(
    agent_id: str,
    config_id: str,
    body: SimConfigBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_SEND)),
) -> dict[str, Any]:
    try:
        return await _svc(request).update_config(agent_id, config_id, body)
    except SimulationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@configs_router.delete("/{config_id}")
async def delete_config(
    agent_id: str,
    config_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_SEND)),
) -> dict[str, Any]:
    try:
        return await _svc(request).delete_config(agent_id, config_id)
    except SimulationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@configs_router.post("/{config_id}/runs", status_code=202)
async def start_run(
    agent_id: str,
    config_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_SEND)),
) -> dict[str, Any]:
    try:
        run = await _svc(request).start_run(agent_id, config_id, requested_by=ctx.user_id)
    except SimulationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"run": run}


@runs_router.get("")
async def list_runs(
    agent_id: str,
    request: Request,
    config_id: str | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthorizationContext = Depends(require(SESSION_READ)),
) -> dict[str, Any]:
    return await _svc(request).list_runs(
        agent_id,
        config_id=config_id,
        status_filter=status,
        limit=limit,
        offset=offset,
    )


@runs_router.get("/{run_id}")
async def get_run(
    agent_id: str,
    run_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_READ)),
) -> dict[str, Any]:
    try:
        return await _svc(request).get_run(agent_id, run_id)
    except SimulationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@runs_router.post("/{run_id}/stop")
async def stop_run(
    agent_id: str,
    run_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(SESSION_SEND)),
) -> dict[str, Any]:
    try:
        run = await _svc(request).stop_run(agent_id, run_id)
    except SimulationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"run": run}
