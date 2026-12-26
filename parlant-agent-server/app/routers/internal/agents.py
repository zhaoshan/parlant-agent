"""面向 parlant-agent-runtime 的**内部端点**（agent 相关，不面向前端）。

server↔runtime 内部通信专用子包：当前只有「拉取全部 published 定义」一个端点
（runtime 启动时调用）；未来 runtime→server 的其他内部能力在同一子包扩展。

端点 prefix 统一 `/api/internal`，与对外路由（`app/routers/` 顶层 agents/sessions/...）隔离。
鉴权：此处是**服务间信任**（doc09 §4.4），校验 `X-Internal-Token`（与 runtime 侧同值），
不面向前端用户；server 顶层 AuthzMiddleware 已放行 `/api/internal/*`（不混入用户鉴权）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.config import get_settings
from app.services.instance_ids import (
    DRAFT_VERSION,
    definition_fingerprint,
    instance_id_for,
    parse_instance_id,
)

router = APIRouter(prefix="/api/internal", tags=["internal"])


def require_internal_token(request: Request) -> None:
    """校验 runtime 调用方的 X-Internal-Token（服务间信任；未配置则拒绝以防裸奔）。"""
    settings = get_settings()
    expected = settings.internal_token
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="server 未配置 INTERNAL_TOKEN：内部端点在未配置鉴权下已禁用（doc09 §4.4）",
        )
    if request.headers.get("X-Internal-Token") != expected:
        raise HTTPException(status_code=401, detail="无效的 X-Internal-Token")


@router.get("/published-agents", dependencies=[Depends(require_internal_token)])
async def list_published_agents(request: Request) -> dict[str, Any]:
    """runtime 启动拉取：返回全部 published 定义的 agent_id/version/definition。"""
    docs = await request.app.state.agent_repository.list_published()
    return {
        "agents": [
            {
                "agent_id": d["agent_id"],
                "version": d["version"],
                "instance_id": instance_id_for(d["agent_id"], d["version"]),
                "definition": d["definition"],
            }
            for d in docs
        ]
    }


@router.get("/agent-instances/{instance_id}/definition", dependencies=[Depends(require_internal_token)])
async def get_instance_definition(instance_id: str, request: Request) -> dict[str, Any]:
    """runtime 按需加载/草稿试跑：按实例 id 返回版本定义（逻辑 agent.id 保留在定义内）。

    - `{agent_id}@{version}`：取该版本（archived 也可，旧会话续聊需要）；`@draft` 取草稿槽；
    - 裸 `{agent_id}`：旧会话兼容，解析当前 published 指针；
    - 不存在返回 404（不在这里触发任何加载/评估）。
    """
    repo = request.app.state.agent_repository
    logical_id, version = parse_instance_id(instance_id)
    doc: dict[str, Any] | None = None
    resolved_version = version
    if version == DRAFT_VERSION:
        doc = await repo.get(logical_id, DRAFT_VERSION)
        if doc is None:
            # 兼容历史遗留的 draft 状态版本
            for v in await repo.list_versions(logical_id):
                if v.get("status") == "draft":
                    doc = await repo.get(logical_id, v["version"])
                    resolved_version = v["version"]
                    break
    elif version is not None:
        doc = await repo.get(logical_id, version)
    else:
        doc = await repo.get_published(logical_id)
        resolved_version = doc.get("version") if doc else None
    if not doc:
        raise HTTPException(status_code=404, detail=f"实例定义不存在：{instance_id}")
    out: dict[str, Any] = {
        "instance_id": instance_id,
        "agent_id": logical_id,
        "version": resolved_version,
        "status": doc.get("status"),
        "definition": doc["definition"],
    }
    if version == DRAFT_VERSION:
        out["draft_fingerprint"] = definition_fingerprint(doc["definition"])
    return out
