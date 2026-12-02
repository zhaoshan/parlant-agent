"""WidgetDeploymentRepository——web widget 渠道部署实例（MongoDB `widget_deployments`）。

一个 Agent 可有多个部署实例（如"官网版"/"App 内嵌版"），各实例独立：
- `public_key`（pk_ 前缀，嵌入代码中公开——设计使然，同 Intercom publishable key）
- `secret`（HMAC 会话令牌密钥，**永不出接口**——widget_token = HMAC(secret, session_id)）
- `allowed_domains`（域名白名单，init 时按浏览器 Origin 头硬校验；空=不限制）
- `appearance`（气泡/面板外观：主色/标题/副标题/欢迎语/位置）

与 Agent 定义层（agent_definitions）解耦：不进版本 diff、无需发布即生效。
连接句柄由 `databases.MongoConnection` 注入；索引/操作均属本仓储职责。
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorCollection

from app.databases import MongoConnection

_COLLECTION = "widget_deployments"

# appearance 缺省值（新建/更新时补齐，前端可直接消费）
DEFAULT_APPEARANCE: dict[str, Any] = {
    "primary_color": "#4F46E5",
    "title": "在线客服",
    "subtitle": "通常几秒内回复",
    "welcome": "你好，请问有什么可以帮你？",
    "position": "right",  # right | left
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # 与其它仓储一致：UTC naive


def _to_dict(doc: dict[str, Any], *, with_secret: bool = False) -> dict[str, Any]:
    doc = {k: v for k, v in doc.items() if k != "_id"}
    if not with_secret:
        doc.pop("secret", None)
    return doc


class WidgetDeploymentRepository:
    def __init__(self, mongo: MongoConnection) -> None:
        self._col: AsyncIOMotorCollection = mongo.database[_COLLECTION]

    async def ensure_indexes(self) -> None:
        await self._col.create_index("public_key", unique=True)
        await self._col.create_index("agent_id")

    # ------------------------------------------------------------ 写
    async def create(
        self,
        *,
        agent_id: str,
        name: str,
        allowed_domains: list[str] | None = None,
        appearance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utcnow()
        doc = {
            "deployment_id": f"wd_{uuid.uuid4().hex[:12]}",
            "public_key": f"pk_{secrets.token_urlsafe(12)}",
            "secret": secrets.token_urlsafe(32),
            "agent_id": agent_id,
            "name": name,
            "allowed_domains": [d.strip().lower() for d in (allowed_domains or []) if d.strip()],
            "appearance": {**DEFAULT_APPEARANCE, **(appearance or {})},
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }
        await self._col.insert_one(doc)
        return _to_dict(doc)

    async def update(
        self,
        agent_id: str,
        deployment_id: str,
        *,
        name: str | None = None,
        allowed_domains: list[str] | None = None,
        appearance: dict[str, Any] | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any] | None:
        sets: dict[str, Any] = {"updated_at": _utcnow()}
        if name is not None:
            sets["name"] = name
        if allowed_domains is not None:
            sets["allowed_domains"] = [d.strip().lower() for d in allowed_domains if d.strip()]
        if enabled is not None:
            sets["enabled"] = enabled
        if appearance is not None:
            doc = await self.get(agent_id, deployment_id)
            if not doc:
                return None
            sets["appearance"] = {**DEFAULT_APPEARANCE, **(doc.get("appearance") or {}), **appearance}
        r = await self._col.update_one(
            {"agent_id": agent_id, "deployment_id": deployment_id}, {"$set": sets}
        )
        if r.matched_count == 0:
            return None
        return await self.get(agent_id, deployment_id)

    async def delete(self, agent_id: str, deployment_id: str) -> bool:
        r = await self._col.delete_one({"agent_id": agent_id, "deployment_id": deployment_id})
        return r.deleted_count > 0

    # ------------------------------------------------------------ 读
    async def list_by_agent(self, agent_id: str) -> list[dict[str, Any]]:
        docs = await self._col.find({"agent_id": agent_id}).sort("created_at", -1).to_list(100)
        return [_to_dict(d) for d in docs]

    async def get(self, agent_id: str, deployment_id: str) -> dict[str, Any] | None:
        doc = await self._col.find_one({"agent_id": agent_id, "deployment_id": deployment_id})
        return _to_dict(doc) if doc else None

    async def get_by_key(self, public_key: str) -> dict[str, Any] | None:
        """按 public_key 取部署实例（**含 secret**——仅供服务端签发/校验 widget_token）。"""
        doc = await self._col.find_one({"public_key": public_key})
        return _to_dict(doc, with_secret=True) if doc else None
