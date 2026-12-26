"""运行期单例：把 p.Server、AgentRegistry 绑在一起。

configure_api 在 p.Server 装配期被调用，彼时 registry 已随 __aenter__ 创建。
internal API 通过 get_runtime() 延迟取用，避免在 Server 构造前传递未就绪对象。

阶段3.2：定义层已归 parlant-agent-server 独占写（AgentDefinitionRepository），
runtime 不再持有定义存储；定义经 server 推送（/internal/agents/{id}/load）或启动拉取。
"""

from __future__ import annotations

from dataclasses import dataclass

import parlant.sdk as p

from app.services.agent_registry import AgentRegistry


@dataclass
class EngineRuntime:
    server: p.Server
    registry: AgentRegistry


_RT: EngineRuntime | None = None


async def init_runtime(server: p.Server) -> EngineRuntime:
    global _RT
    registry = AgentRegistry(server)
    _RT = EngineRuntime(server=server, registry=registry)
    from app.config import get_settings
    from app.services import eval_status

    settings = get_settings()
    await eval_status.configure_shared_redis(settings.redis_url, settings.eval_status_ttl_seconds)
    from app.services.session_state import SessionStateService, set_session_state_service

    session_state = SessionStateService(settings.session_store_uri or settings.mongo_uri)
    await session_state.ensure_indexes()
    set_session_state_service(session_state)
    # 按需加载 patch 的 resolver：任意请求落到本 pod 时，缺失实例自动向 server 拉定义加载
    from app.patches.on_demand_loading import set_agent_resolver

    set_agent_resolver(registry.ensure)
    return _RT


def get_runtime() -> EngineRuntime:
    if _RT is None:
        raise RuntimeError("EngineRuntime 未初始化：init_runtime() 须在 p.Server __aenter__ 之后调用")
    return _RT
