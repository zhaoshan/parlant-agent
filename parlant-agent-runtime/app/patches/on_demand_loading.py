"""按需实例加载 patch（Phase 1）：任意 pod 收到未加载实例请求时自动补加载。

任意 runtime pod 都可从 Service DNS/LB 收到会话创建/事件请求；若请求实例不在本 pod
本地 Registry（`{agent_id}@{version}` / `@draft` / 旧裸 id），会在以下入口先同步 ensure：
- `SessionModule.create`（controller POST /sessions 首先 read_agent）
- `SessionModule.create_human_agent_on_behalf_of_ai_agent_message_event`（直接 read_agent）
- `Engine.process`（后台处理轮次前确保 agent 存在）

Resolver 由 `init_runtime` 注入（`AgentRegistry.ensure`）；未初始化时为 no-op，
便于离线单测/脚本导入 patch 模块。锚点缺失由 patch_guard 启动即失败。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

_PATCHED = False
_RESOLVER: Callable[[str], Awaitable[Any]] | None = None


def set_agent_resolver(resolver: Callable[[str], Awaitable[Any]] | None) -> None:
    global _RESOLVER
    _RESOLVER = resolver


async def _ensure_agent(instance_id: str) -> None:
    resolver = _RESOLVER
    if resolver is None or not instance_id:
        return
    try:
        await resolver(instance_id)
    except Exception as exc:
        logger.warning("按需加载实例失败 instance=%s: %s: %s", instance_id, type(exc).__name__, exc)
        raise


def install_on_demand_loading_patch() -> None:
    global _PATCHED
    if _PATCHED:
        return
    from parlant.core.app_modules.sessions import SessionModule
    from parlant.core.engines.alpha.engine import Engine

    from app.patches.patch_guard import assert_anchor

    assert_anchor(SessionModule, "create", patch="on-demand-loading")
    assert_anchor(
        SessionModule,
        "create_human_agent_on_behalf_of_ai_agent_message_event",
        patch="on-demand-loading",
    )
    assert_anchor(Engine, "process", patch="on-demand-loading")

    orig_create = SessionModule.create
    orig_human_on_behalf = SessionModule.create_human_agent_on_behalf_of_ai_agent_message_event
    orig_process = Engine.process

    async def _create(self: Any, customer_id: Any, agent_id: Any, *args: Any, **kwargs: Any) -> Any:
        await _ensure_agent(str(agent_id))
        return await orig_create(self, customer_id, agent_id, *args, **kwargs)

    async def _human_on_behalf(
        self: Any,
        session_id: Any,
        message: str,
        metadata: Any,
    ) -> Any:
        session = await self._session_store.read_session(session_id)
        await _ensure_agent(str(session.agent_id))
        return await orig_human_on_behalf(self, session_id, message, metadata)

    async def _process(self: Any, context: Any, event_emitter: Any) -> Any:
        await _ensure_agent(str(context.agent_id))
        return await orig_process(self, context, event_emitter)

    SessionModule.create = _create  # type: ignore[method-assign]
    SessionModule.create_human_agent_on_behalf_of_ai_agent_message_event = _human_on_behalf  # type: ignore[method-assign]
    Engine.process = _process  # type: ignore[method-assign]
    _PATCHED = True
    logger.info("已安装按需实例加载 patch（SessionModule.create / Engine.process）")
