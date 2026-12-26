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
        # 草稿实例 id (`{agent_id}@draft`) → 当前已加载草稿定义 fingerprint（变更即重载）
        self._draft_fingerprints: dict[str, str] = {}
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

    def draft_fingerprint(self, instance_id: str) -> str | None:
        return self._draft_fingerprints.get(instance_id)

    async def ensure(self, instance_id: str, *, wait_eval: bool = False) -> p.Agent:
        """单飞确保实例已在本 pod 加载：本地缺失则从 server 拉定义并按需加载。

        `[{agent_id}@{version} / @draft / 旧裸 id]` 均由 server 内部端点解析；同 pod 同
        实例并发请求共享一个 asyncio.Lock。
        草稿 `@draft` 每次 ensure 都会拉取最新定义指纹：与本地已加载 fingerprint 不同时
        自动重载并触发新 fingerprint 命名空间下的评估，避免同 pod 继续使用旧草稿。
        """
        if instance_id.endswith("@draft"):
            return await self._ensure_draft(instance_id, wait_eval=wait_eval)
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
            from app.services.eval_cache_sync import pull_published_cache

            await pull_published_cache(self._server)
            agent = await self.load(definition, wait_eval=wait_eval)
            logger.info(
                f"[on-demand] 实例已按需加载 instance={instance_id} "
                f"on_demand_load_ms={(time.monotonic() - started) * 1000:.1f}"
            )
            return agent

    async def _ensure_draft(self, instance_id: str, *, wait_eval: bool = False) -> p.Agent:
        lock = self._ensure_locks.setdefault(instance_id, asyncio.Lock())
        async with lock:
            existing = self._agents.get(instance_id)
            loaded_fp = self._draft_fingerprints.get(instance_id, "")
            try:
                fetched = await self._fetcher(instance_id)
            except Exception as exc:
                if existing is not None:
                    logger.warning(
                        f"[on-demand] 草稿定义拉取失败，沿用本地已加载实例 instance={instance_id} "
                        f"error={type(exc).__name__}: {exc}"
                    )
                    return existing
                raise
            new_fp = fetched.draft_fingerprint or ""
            if existing is not None and loaded_fp == new_fp:
                return existing
            started = time.monotonic()
            data = copy.deepcopy(fetched.definition)
            data.setdefault("agent", {})["id"] = instance_id
            from app.models import parse_definition

            definition = parse_definition(data)
            cache_namespace = ""
            logical = instance_id.split("@", 1)[0]
            if new_fp:
                from app.services.eval_cache_sync import load_draft_cache
                from app.services.instance_ids import draft_cache_namespace

                cache_namespace = draft_cache_namespace(logical, new_fp)
                await load_draft_cache(self._server, logical, new_fp)
            agent = await self.load(
                definition, wait_eval=wait_eval, cache_namespace=cache_namespace
            )
            self._draft_fingerprints[instance_id] = new_fp
            action = "草稿实例已重载（fingerprint 变化）" if existing is not None else "草稿实例已按需加载"
            logger.info(
                f"[on-demand] {action} instance={instance_id} fingerprint={new_fp[:12]} "
                f"on_demand_load_ms={(time.monotonic() - started) * 1000:.1f}"
            )
            return agent

    async def unload(self, agent_id: str) -> bool:
        """停用并卸载一个 agent。"""
        ok = await self._loader.unload(agent_id)
        self._agents.pop(agent_id, None)
        self._definitions.pop(agent_id, None)
        self._draft_fingerprints.pop(agent_id, None)
        return ok

    def get(self, agent_id: str) -> p.Agent | None:
        return self._agents.get(agent_id)

    def list(self) -> list[str]:
        return list(self._agents)

    def loaded_info(self) -> Sequence[dict[str, Any]]:
        """当前 pod 已加载实例摘要（internal/health 用；不含敏感数据）。"""
        out: list[dict[str, Any]] = []
        for aid, definition in self._definitions.items():
            item: dict[str, Any] = {
                "agent_id": aid,
                "version": getattr(definition.agent, "version", None),
                "loaded": True,
            }
            if aid in self._draft_fingerprints:
                item["draft_fingerprint"] = self._draft_fingerprints[aid]
            out.append(item)
        return sorted(out, key=lambda x: x["agent_id"])

    def definition(self, agent_id: str) -> AgentDefinition | None:
        """当前生效的定义（回滚/对账用）。"""
        return self._definitions.get(agent_id)

    async def reload(self, definition: AgentDefinition) -> p.Agent:
        """显式热更新（等价 load，语义化命名供 publish/rollback 调用）。"""
        return await self.load(definition)
