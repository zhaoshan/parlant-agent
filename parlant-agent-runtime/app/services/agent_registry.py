"""阶段2.4：AgentRegistry——多 Agent 动态调度。

维护 agent_id -> 已加载 Parlant Agent 的映射，支持：
- 运行时加载：loader 转换后注册进 p.Server()，无需重启；
- 热更新：load 同 agent_id 先卸载旧实体再重建（见 AgentLoader.load 幂等语义）；
- 回滚：Registry 记住每个 agent 当前生效的定义版本，配合 DefinitionStore 取历史版本重载。

全局资源（内置工具/检索器/向量库连接）在模块级注册一次（app.services.builtin_tools），
各 agent 引用，不随 agent 增删重建。
"""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

import parlant.sdk as p
import structlog

if TYPE_CHECKING:
    from app.core import AgentLoader

from app.models import AgentDefinition
from app.services.instance_definitions import FetchedInstance, fetch_instance_definition

logger = structlog.get_logger()


class AgentRegistry:
    def __init__(
        self,
        server: p.Server,
        *,
        fetcher: Callable[[str], Awaitable[FetchedInstance]] | None = None,
        max_instances: int | None = None,
    ) -> None:
        # 延迟导入避免 app.core ↔ app.services 包级循环导入（app.core.__init__ →
        # loader → builder → app.services.builtin_tools → app.services.__init__）。
        from app.core import AgentLoader

        self._server = server
        self._loader: AgentLoader = AgentLoader(server)
        self._agents: dict[str, p.Agent] = {}
        self._definitions: dict[str, AgentDefinition] = {}
        self._fetcher = fetcher or fetch_instance_definition
        self._max_instances = max_instances
        self._ensure_locks: dict[str, asyncio.Lock] = {}

    def _instance_limit(self) -> int:
        if self._max_instances is not None:
            return self._max_instances
        from app.config import get_settings

        return int(get_settings().runtime_max_loaded_instances)

    def _check_capacity(self, instance_id: str) -> None:
        if instance_id in self._agents:
            return
        limit = self._instance_limit()
        if len(self._agents) >= limit:
            raise RuntimeError(
                f"已加载实例数达到上限 {limit}，拒绝加载 {instance_id}（请重启/等待 LRU）"
            )

    async def load(
        self,
        definition: AgentDefinition,
        *,
        wait_eval: bool = False,
        cache_namespace: str = "",
    ) -> p.Agent:
        """装配（或热更新）一个 agent 并注册；wait_eval=True 同步等待评估任务。"""
        self._check_capacity(definition.agent.id)
        agent = await self._loader.load(
            definition, wait_eval=wait_eval, cache_namespace=cache_namespace
        )
        self._agents[definition.agent.id] = agent
        self._definitions[definition.agent.id] = definition
        return agent

    def has(self, instance_id: str) -> bool:
        return instance_id in self._agents

    async def ensure(self, instance_id: str, *, wait_eval: bool = False) -> p.Agent:
        """单飞确保实例已在本 pod 加载：本地缺失则从 server 拉定义并按需加载。

        `[{agent_id}@{version} / @draft / 旧裸 id]` 均由 server 内部端点解析；同 pod 同
        实例并发请求共享一个 asyncio.Lock，只拉取/加载一次。
        """
        existing = self._agents.get(instance_id)
        if existing is not None:
            return existing
        lock = self._ensure_locks.setdefault(instance_id, asyncio.Lock())
        async with lock:
            existing = self._agents.get(instance_id)
            if existing is not None:
                return existing
            started = time.monotonic()
            fetched = await self._fetcher(instance_id)
            data = copy.deepcopy(fetched.definition)
            agent_data = data.setdefault("agent", {})
            agent_data["id"] = instance_id
            from app.models import parse_definition

            definition = parse_definition(data)
            cache_namespace = ""
            if fetched.draft_fingerprint:
                from app.services.instance_ids import draft_cache_namespace

                cache_namespace = draft_cache_namespace(
                    instance_id.split("@", 1)[0], fetched.draft_fingerprint
                )
            from app.services.eval_cache_sync import load_draft_cache, pull_published_cache

            if fetched.draft_fingerprint:
                logical = instance_id.split("@", 1)[0]
                await load_draft_cache(self._server, logical, fetched.draft_fingerprint)
            else:
                await pull_published_cache(self._server)
            agent = await self.load(
                definition, wait_eval=wait_eval, cache_namespace=cache_namespace
            )
            logger.info(
                f"[on-demand] 实例已按需加载 instance={instance_id} "
                f"on_demand_load_ms={(time.monotonic() - started) * 1000:.1f}"
            )
            return agent

    async def unload(self, agent_id: str) -> bool:
        """停用并卸载一个 agent。"""
        ok = await self._loader.unload(agent_id)
        self._agents.pop(agent_id, None)
        self._definitions.pop(agent_id, None)
        return ok

    def get(self, agent_id: str) -> p.Agent | None:
        return self._agents.get(agent_id)

    def list(self) -> list[str]:
        return list(self._agents)

    def loaded_info(self) -> Sequence[dict[str, Any]]:
        """当前 pod 已加载实例摘要（internal/health 用；不含敏感数据）。"""
        out: list[dict[str, Any]] = []
        for aid, definition in self._definitions.items():
            out.append(
                {
                    "agent_id": aid,
                    "version": getattr(definition.agent, "version", None),
                    "loaded": True,
                }
            )
        return sorted(out, key=lambda x: x["agent_id"])

    def definition(self, agent_id: str) -> AgentDefinition | None:
        """当前生效的定义（回滚/对账用）。"""
        return self._definitions.get(agent_id)

    async def reload(self, definition: AgentDefinition) -> p.Agent:
        """显式热更新（等价 load，语义化命名供 publish/rollback 调用）。"""
        return await self.load(definition)
