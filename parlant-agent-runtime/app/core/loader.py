"""AgentLoader 门面：编排 幂等预删 → 装配（builder）→ 评估调度（evaluator）。

公开 API 与拆分前一致（load/unload），AgentRegistry 等调用方零感知。装配细节见
builder.py，评估编排见 evaluator.py，级联删除见 unloader.py，小工具见 helpers.py。

幂等语义：load() 先检查 agent_id 是否已存在——存在则先卸载（删 agent 及其
打 agent 标签的全部子实体）再重建，保证「重复加载同版本不重复建实体」、
「发布即生效」。装配失败回滚删干净，避免"建了一半"的 agent。
"""

from __future__ import annotations

import asyncio

import parlant.sdk as p

from app.core.builder import AgentBuilder
from app.core.evaluator import AgentEvaluator
from app.core.unloader import AgentUnloader
from app.models.definition import AgentDefinition
from app.patches.eval_cache_namespace import eval_cache_namespace


class AgentLoader:
    """定义 -> Parlant 实体装配门面（每个 p.Server() 一个实例即可）。"""

    def __init__(self, server: p.Server) -> None:
        self._server = server
        self._builder = AgentBuilder(server)
        self._evaluator = AgentEvaluator(server)
        self._unloader = AgentUnloader(server)

    async def load(
        self,
        definition: AgentDefinition,
        *,
        wait_eval: bool = False,
        cache_namespace: str = "",
    ) -> p.Agent:
        agent_def = definition.agent
        # 幂等清理：**无条件**先卸载再重建——不能只在本进程 find_agent 命中时才清：
        # variable_store 已外置 Mongo（持久化）而 AgentStore 瞬态，runtime 重启后
        # find_agent 必 miss，若跳过清理，旧代变量实体（含 tool 绑定）会在 Mongo 里
        # 逐代累积，引擎按 tag 全量加载 → 每代各触发一次 freshness 工具调用
        # （2026-11-30 实测：draft tag 下 3 代旧绑定 → 单次加载 10+ 次重复调工具）。
        await self._unloader.delete_entities(agent_def.id, delete_variables=False)
        try:
            agent, journey_map = await self._builder.build(definition)
        except Exception:
            # 失败回滚：删干净（仅当 agent 已存在时；create_agent 未成功则无可删）
            if await self._server.find_agent(id=agent_def.id):
                await self._unloader.delete_entities(agent_def.id, delete_variables=False)
            raise
        # 装配成功后调度后台评估（旅程分叉表 + 指南元数据；见 evaluator）。
        # contextvars 在 create_task 时拷贝：草稿命名空间对后台任务同样生效。
        status_key = agent_def.id
        if cache_namespace.startswith("draft:"):
            parts = cache_namespace.split(":", 2)
            if len(parts) == 3:
                from app.services import eval_status

                status_key = eval_status.status_key(agent_def.id, parts[2])
        with eval_cache_namespace(cache_namespace):
            tasks = list(
                self._evaluator.evaluate_journeys_now(
                    agent_def.id, list(journey_map.values()), status_key=status_key
                )
            )
            tasks.extend(self._evaluator.evaluate_guidelines_now())
            if wait_eval and tasks:
                # 发布/准备路径：同步等待评估完成（含失败/blocked 状态写入 eval_status），
                # 不阻塞普通按需加载路径。
                await asyncio.gather(*tasks, return_exceptions=True)
        if cache_namespace.startswith("draft:") and tasks:
            # 草稿评估完成后写共享 Redis 短 TTL 缓存（不阻塞加载）
            from app.services.eval_cache_sync import schedule_draft_save

            parts = cache_namespace.split(":", 2)
            if len(parts) == 3:
                schedule_draft_save(self._server, parts[1], parts[2], tasks)
        return agent

    async def unload(self, agent_id: str) -> bool:
        return await self._unloader.unload(agent_id)
