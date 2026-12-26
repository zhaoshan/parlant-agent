"""internal 子包：面向 parlant-agent-runtime 的内部端点（`/api/internal/*`，不面向前端）。

对外路由在 `app/routers/` 顶层（agents / sessions / traces / health）。
"""

from app.routers.internal.agents import router as internal_agents_router
from app.routers.internal.artifacts import router as internal_artifacts_router
from app.routers.internal.eval_cache import router as internal_eval_cache_router
from app.routers.internal.sessions import router as internal_sessions_router
from app.routers.internal.settings import router as internal_settings_router
from app.routers.internal.skills import router as internal_skills_router

__all__ = [
    "internal_agents_router",
    "internal_artifacts_router",
    "internal_eval_cache_router",
    "internal_sessions_router",
    "internal_settings_router",
    "internal_skills_router",
]
