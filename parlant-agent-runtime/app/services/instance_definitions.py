"""按需实例定义拉取：runtime → server 内部端点（Phase 1）。

任意 pod 收到 `{agent_id}@{version}` / `{agent_id}@draft` / 旧裸实例请求时，若本地
Registry 未加载，则通过此模块向 server 拉取定义并由 Registry 单飞加载。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from app.config import get_settings


class InstanceDefinitionError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class FetchedInstance:
    definition: dict[str, Any]
    version: str | None = None
    status: str | None = None
    draft_fingerprint: str | None = None


async def fetch_instance_definition(instance_id: str) -> FetchedInstance:
    """GET server `/api/internal/agent-instances/{instance_id}/definition`。"""
    settings = get_settings()
    headers: dict[str, str] = {}
    if settings.internal_token:
        headers["X-Internal-Token"] = settings.internal_token
    encoded = quote(instance_id, safe="@")
    url = f"{settings.server_base_url}/api/internal/agent-instances/{encoded}/definition"
    try:
        async with httpx.AsyncClient(
            timeout=settings.runtime_fetch_timeout_seconds,
            trust_env=False,
            headers=headers,
        ) as client:
            resp = await client.get(url)
    except httpx.HTTPError as exc:
        raise InstanceDefinitionError(502, f"拉取实例定义失败（server 不可达）：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 404:
        raise InstanceDefinitionError(404, f"实例定义不存在：{instance_id}")
    if resp.status_code >= 400:
        raise InstanceDefinitionError(resp.status_code, f"拉取实例定义失败：HTTP {resp.status_code}")
    data = resp.json()
    definition = data.get("definition") if isinstance(data, dict) else None
    if not isinstance(definition, dict):
        raise InstanceDefinitionError(502, f"实例定义响应格式错误：{instance_id}")
    return FetchedInstance(
        definition=definition,
        version=data.get("version"),
        status=data.get("status"),
        draft_fingerprint=data.get("draft_fingerprint"),
    )
