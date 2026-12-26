"""parlant-agent-server（BFF / 元数据服务）应用装配。

架构定位（2026-09-22 起）：
- 前端（parlant-agent-web）唯一后端入口：Agent 定义 CRUD/版本/发布编排 +
  会话代理（REST + SSE 透传）。
- 定义层（MongoDB agent_definitions）由本服务**独占写**；发布时把定义推送给
  parlant-agent-runtime（POST /internal/agents/{id}/load）热加载。
- 本服务不承载 Parlant 引擎；引擎在 parlant-agent-runtime（p.Server()）。

lifespan：启动时建连接层（MongoConnection + MySqlConnection）→ 仓储层
（AgentDefinitionRepository + UserSessionRepository + JourneyLayoutRepository，建索引/表）→ RuntimeClient，
挂到 app.state；关闭时释放连接。路由经 routers/__init__ 统一注册。

运行：
    uvicorn app.main:app --host 0.0.0.0 --port 8081
    或：python -m app.main
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.utils.log_format import UnifiedLogFormatter, log_warning

# 应用级 stdlib 日志：统一时间戳/小写级别格式（与 uvicorn 日志并存；仅在没有 root handler 时生效）
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)-8s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
for _handler in logging.getLogger().handlers:
    _handler.setFormatter(
        UnifiedLogFormatter(
            fmt="%(asctime)s [%(levelname)-8s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )

from app.authz import get_auth_provider
from app.authz.middleware import AuthzMiddleware
from app.boundary import LangfuseClient, MinioClient, RuntimeClient
from app.config import get_settings
from app.databases import MongoConnection, MySqlConnection
from app.middleware.widget_cors import WidgetCorsMiddleware
from app.repository import (
    AgentDefinitionRepository,
    JourneyLayoutRepository,
    PlatformSettingRepository,
    SessionDiagnosisRepository,
    SessionMessageRepository,
    SimConfigRepository,
    SimRunRepository,
    SkillRepository,
    TraceArtifactRepository,
    UserSessionRepository,
)
from app.repository.widget_deployment_repository import WidgetDeploymentRepository
from app.routers import (
    agents_router,
    auth_router,
    customers_router,
    diagnosis_router,
    handoff_router,
    health_router,
    internal_agents_router,
    internal_artifacts_router,
    internal_eval_cache_router,
    internal_sessions_router,
    internal_settings_router,
    internal_skills_router,
    me_router,
    sessions_router,
    settings_router,
    sim_configs_router,
    sim_runs_router,
    skills_router,
    tools_router,
    traces_router,
)
from app.routers.widget import widget_admin_router, widget_public_router
from app.services import (
    AgentDefinitionService,
    DiagnosisService,
    SessionService,
    SimulationService,
    SkillService,
)
from app.services.eval_cache import EvalCacheService
from app.services.platform_settings import PlatformSettingsService
from app.services.publish_lock import PublishLock, build_publish_lock
from app.services.task_lease import TaskLeaseManager
from app.services.trace_artifacts import TraceArtifactService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()

    # 连接层：只建连接/句柄
    mongo = MongoConnection(settings.mongo_uri)
    mysql = MySqlConnection(settings.mysql_uri)

    # 仓储层：注入连接句柄，建索引/表
    agent_repo = AgentDefinitionRepository(mongo)
    await agent_repo.ensure_indexes()
    await agent_repo.ensure_published_pointers()
    session_repo = UserSessionRepository(mysql)
    await session_repo.ensure_schema()
    message_repo = SessionMessageRepository(mysql)
    await message_repo.ensure_schema()
    layout_repo = JourneyLayoutRepository(mongo)
    await layout_repo.ensure_indexes()
    widget_repo = WidgetDeploymentRepository(mongo)
    await widget_repo.ensure_indexes()
    skill_repo = SkillRepository(mysql)
    await skill_repo.ensure_schema()
    diagnosis_repo = SessionDiagnosisRepository(mysql)
    await diagnosis_repo.ensure_schema()
    trace_artifact_repo = TraceArtifactRepository(mysql)
    await trace_artifact_repo.ensure_schema()
    platform_setting_repo = PlatformSettingRepository(mysql)
    await platform_setting_repo.ensure_schema()
    sim_config_repo = SimConfigRepository(mysql)
    await sim_config_repo.ensure_schema()
    sim_run_repo = SimRunRepository(mysql)
    await sim_run_repo.ensure_schema()

    # 领域服务
    runtime_client = RuntimeClient(
        settings.runtime_base_url,
        timeout=settings.runtime_timeout,
        internal_token=settings.internal_token,  # doc09 §4.4：服务间信任，双向同值
        load_timeout=settings.runtime_load_timeout,
    )
    langfuse_client = LangfuseClient(
        settings.langfuse_base_url,
        settings.langfuse_public_key,
        settings.langfuse_secret_key,
    )
    minio_client = MinioClient(
        settings.minio_endpoint,
        settings.minio_access_key,
        settings.minio_secret_key,
        settings.minio_secure,
    )
    publish_lock = build_publish_lock()
    task_lease = TaskLeaseManager(settings.redis_url)
    eval_cache_lock = PublishLock(settings.redis_url, ttl_seconds=60.0)
    eval_cache_service = EvalCacheService(
        minio_client,
        settings.minio_eval_cache_bucket,
        max_entries=settings.eval_cache_max_entries,
        snapshot_lock=eval_cache_lock,
    )
    try:
        await asyncio.to_thread(minio_client.ensure_bucket, settings.minio_eval_cache_bucket)
    except Exception as exc:  # noqa: BLE001 - MinIO 不可用仅告警，发布时会显式失败
        log_warning(
            logging.getLogger(__name__),
            "eval-cache",
            f"MinIO eval-cache bucket 初始化失败（{settings.minio_eval_cache_bucket}，{type(exc).__name__}: {exc}）",
        )
    agent_service = AgentDefinitionService(agent_repo, runtime_client, publish_lock=publish_lock)
    session_service = SessionService(
        runtime_client, session_repo, message_repo=message_repo, agent_repo=agent_repo
    )
    # 技能市场：技能文件存 MinIO（沿用 data-platform 的 boto3 path-style 对接），
    # 元数据存 MySQL skills；启动时幂等建 bucket，MinIO 不可达仅告警不阻断启动。
    skill_service = SkillService(skill_repo, minio_client, settings.minio_skills_bucket)
    try:
        await asyncio.to_thread(minio_client.ensure_bucket, settings.minio_skills_bucket)
    except Exception as exc:  # noqa: BLE001 - MinIO 未开放时启动不失败，技能文件操作再报 503
        log_warning(
            logging.getLogger(__name__),
            "skills",
            f"MinIO bucket 初始化失败（{settings.minio_endpoint}，{type(exc).__name__}: {exc}）"
            "——技能文件读写将不可用，元数据查询不受影响",
        )

    trace_artifact_service = TraceArtifactService(
        trace_artifact_repo,
        minio_client,
        settings.minio_artifacts_bucket,
        ttl_days=settings.trace_artifact_ttl_days,
        max_bytes=settings.trace_artifact_max_bytes,
    )
    try:
        await asyncio.to_thread(minio_client.ensure_bucket, settings.minio_artifacts_bucket)
    except Exception as exc:  # noqa: BLE001 - MinIO 不可用仅告警
        log_warning(
            logging.getLogger(__name__),
            "trace-artifacts",
            f"MinIO artifacts bucket 初始化失败（{settings.minio_endpoint}，{type(exc).__name__}: {exc}）"
            "——artifact 归档将降级不可用",
        )
    try:
        await trace_artifact_service.purge_expired()
    except Exception as exc:  # noqa: BLE001 - 清理失败不阻断启动
        log_warning(logging.getLogger(__name__), "trace-artifacts", f"过期 artifact 清理失败：{exc}")

    app.state.mongo = mongo
    app.state.mysql = mysql
    app.state.agent_repository = agent_repo
    app.state.session_repository = session_repo
    app.state.message_repository = message_repo
    app.state.journey_layout_repository = layout_repo
    app.state.widget_deployment_repository = widget_repo
    app.state.runtime_client = runtime_client
    app.state.publish_lock = publish_lock
    app.state.eval_cache_service = eval_cache_service
    app.state.eval_cache_lock = eval_cache_lock
    app.state.task_lease = task_lease
    app.state.langfuse_client = langfuse_client
    app.state.agent_service = agent_service
    app.state.session_service = session_service
    diagnosis_service = DiagnosisService(
        diagnosis_repo,
        session_repo,
        message_repo,
        agent_repo,
        langfuse_client,
        settings,
        skill_service=skill_service,
        lease_manager=task_lease,
    )
    await diagnosis_service.recover_interrupted()

    app.state.skill_repository = skill_repo
    app.state.skill_service = skill_service
    app.state.diagnosis_repository = diagnosis_repo
    app.state.diagnosis_service = diagnosis_service
    app.state.trace_artifact_repository = trace_artifact_repo
    app.state.trace_artifact_service = trace_artifact_service
    app.state.platform_setting_repository = platform_setting_repo
    app.state.platform_settings_service = PlatformSettingsService(platform_setting_repo)
    simulation_service = SimulationService(
        sim_config_repo,
        sim_run_repo,
        session_service,
        runtime_client,
        settings,
        lease_manager=task_lease,
    )
    await simulation_service.recover_interrupted()
    app.state.sim_config_repository = sim_config_repo
    app.state.sim_run_repository = sim_run_repo
    app.state.simulation_service = simulation_service
    yield
    await publish_lock.close()
    await eval_cache_lock.close()
    await task_lease.close()
    await mongo.close()
    await mysql.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.service_name, version="0.1.0", lifespan=lifespan)

    # 鉴权接缝（doc09 §4.1）：全局认证中间件（除 /health、/docs、/api/internal 外全量要求认证）。
    # 注意 add_middleware 顺序：最后注册的在外层。此处先注册 Authz，后注册 CORS，
    # 使 CORS 包在 Authz 外层——中间件返回的 401/403 也能补上跨域头。
    auth_provider = get_auth_provider(settings.auth_mode, settings)
    app.state.auth_provider = auth_provider
    app.add_middleware(AuthzMiddleware, provider=auth_provider)

    # 阶段3 前后端分离联调放开 CORS（生产按 cors_allow_origins 收紧）
    origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # web widget 渠道（/api/widget/*）跨域放行：必须最后注册（最外层）——Starlette
    # CORSMiddleware 对未知 Origin 的 preflight 直接 400 短路不下传，内层方案无效。
    # 固定 ACAO:*（无 credentials），域名访问控制在 init 的 Origin 白名单硬校验。
    app.add_middleware(WidgetCorsMiddleware)

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(me_router)
    app.include_router(agents_router)
    app.include_router(sessions_router)
    app.include_router(customers_router)
    app.include_router(handoff_router)
    app.include_router(traces_router)
    app.include_router(settings_router)
    app.include_router(tools_router)
    app.include_router(skills_router)
    app.include_router(diagnosis_router)
    app.include_router(sim_configs_router)
    app.include_router(sim_runs_router)
    app.include_router(internal_agents_router)
    app.include_router(internal_sessions_router)
    app.include_router(internal_skills_router)
    app.include_router(internal_settings_router)
    app.include_router(internal_artifacts_router)
    app.include_router(internal_eval_cache_router)
    # web widget 渠道（阶段5 §5.8）：公开 API + 管理 CRUD + 静态资源（loader/frame/demo）
    app.include_router(widget_public_router)
    app.include_router(widget_admin_router)
    # 注：widget 的 loader.js/frame/demo 静态资源由 parlant-agent-web 托管（public/widget/）——
    # 部署约束：公网只开 web 一个域名，业务方从 web 域引用 loader；web 域的 /api 反代
    # 到本服务（管理台本就依赖），frame 与 /api/widget/* 经 web 域同源，零 CORS 保持。
    return app


app = create_app()


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    asyncio.run(main())