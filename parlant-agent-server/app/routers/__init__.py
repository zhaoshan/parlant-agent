"""路由包：对外 REST（/api/agents/*、/api/sessions/*、/api/customers/*、/api/traces/*、/health）
+ 面向 runtime 的内部端点（/api/internal/*，见 ``internal`` 子包）。

- agents：Agent 定义 CRUD/版本/发布编排（server 独占写）。
- sessions：会话代理 + SSE 透传 + 客户代理（任务 3.3）。
- traces：链路历史数据代理（langfuse 取数，web 链路历史 tab）。
- health：探活。
- internal：面向 parlant-agent-runtime 的内部端点（当前 published-agents 拉取，可扩展）。
"""

from app.routers.agents import router as agents_router
from app.routers.auth import me_router
from app.routers.auth import router as auth_router
from app.routers.diagnosis import router as diagnosis_router
from app.routers.health import router as health_router
from app.routers.internal import (
    internal_agents_router,
    internal_artifacts_router,
    internal_eval_cache_router,
    internal_sessions_router,
    internal_settings_router,
    internal_skills_router,
)
from app.routers.sessions import customers_router, handoff_router, sessions_router
from app.routers.settings import router as settings_router
from app.routers.simulations import configs_router as sim_configs_router
from app.routers.simulations import runs_router as sim_runs_router
from app.routers.skills import skills_router
from app.routers.tools import tools_router
from app.routers.traces import traces_router

__all__ = [
    "agents_router",
    "auth_router",
    "customers_router",
    "diagnosis_router",
    "handoff_router",
    "health_router",
    "internal_agents_router",
    "internal_artifacts_router",
    "internal_eval_cache_router",
    "internal_sessions_router",
    "internal_settings_router",
    "internal_skills_router",
    "me_router",
    "sessions_router",
    "settings_router",
    "sim_configs_router",
    "sim_runs_router",
    "skills_router",
    "tools_router",
    "traces_router",
]
