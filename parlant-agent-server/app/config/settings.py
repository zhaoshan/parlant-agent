"""配置包：Settings 集中从环境变量读取（.env 见 .env.example）。

DB 连接串（MONGO_URI / MYSQL_URI）不硬编码在代码里，必须从 .env 提供
（含凭据，不应入库）。缺键时 pydantic 启动即报错，便于发现配置缺失。
"""

from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 把项目 .env 也装载进 os.environ（供技能执行子进程按 required_env_vars 注入，如
# EASTMONEY_APIKEY；pydantic Settings 只读不写回 os.environ）。override=False：真实环境变量优先。
load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "parlant-agent-server"
    host: str = "0.0.0.0"
    port: int = 8081  # 8080 常被本机 Docker 占用；plan/README 端口规划同步为 8081

    # web widget（阶段5 §5.8）：嵌入代码里 loader.js 的**公网基址**——指向 parlant-agent-web
    # 的对外域名（widget 静态资源由 web 托管；该域的 /api 需反代到本服务，管理台本就依赖此代理）。
    # dev 默认 vite 源；生产配 web 公网域名，如 https://agent.example.com
    widget_public_base_url: str = "http://localhost:5173"

    # 下游：parlant-agent-runtime（Parlant REST，仅内网）
    runtime_base_url: str = "http://127.0.0.1:8000"
    runtime_timeout: float = 30.0
    # 发布/按需加载同步等待评估的超时预算（设计 ~120s；超过 warn 阈值打告警日志）
    runtime_load_timeout: float = 120.0
    publish_eval_warn_seconds: float = 60.0

    # Redis 协调层（多副本发布锁等；未配置时退回进程内锁，仅单副本安全）
    redis_url: str = ""
    publish_lock_ttl_seconds: float = 180.0

    # 定义层（本服务独占写）；必需：.env 的 MONGO_URI
    mongo_uri: str

    # 用户会话台账 / 未来身份（用户、登录、权限）；必需：.env 的 MYSQL_URI
    mysql_uri: str

    # 跨域（doc09 §4.3 收紧）：默认只放 web 开发来源，逗号分隔多来源，**不再默认 `*`**。
    # dev 下 web 经 Vite 代理 /api→8081（同源），CORS 多数场景不生效；有直连 8081 的其它源
    # （如未来网关形态）在服务端 CORS_ALLOW_ORIGINS 显式加。
    cors_allow_origins: str = "http://localhost:5173"

    # 可观测（langfuse 数据读取）：由本服务代理取数，密钥不下发到浏览器。
    # 未配置时 /api/traces/* 返回 503（说明性错误），不阻断其它功能。
    langfuse_base_url: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    # 鉴权（doc09 §4.1，2026-10-11 收敛为两档）：AUTH_MODE 决定 Provider——
    # dev=开发自动管理员（免令牌全权限，本地不减速，严禁生产）；gateway=接入 IAM（RS256+JWKS，唯一生产形态）。
    # jwt（HS256 本地自签发）已随"登录页收归 IAM hub"淘汰（无入口可发/取 token），见 doc11 §3 形态 B。
    auth_mode: str = "dev"
    jwt_issuer: str = ""                     # 空=不校验 iss；与令牌契约对齐（doc09 §3.4）
    jwt_audience: str = "parlant-agent-server"
    jwt_jwks_url: str = ""                   # AUTH_MODE=gateway（E2E-1）：IAM JWKS 端点
    iam_token_url: str = ""                  # 登录 BFF 的 IAM 令牌端点（POST {username,password}→access_token）；空=本地账号入口 503
    iam_refresh_url: str = ""                # 静默刷新（doc11 附录A）：IAM refresh 端点（POST {refresh_token}→新 access+refresh 轮换）；空=由 iam_token_url 同源推导 /api/v1/auth/refresh
    iam_versions_url: str = ""               # （同上推导 /api/v1/auth/versions）
    iam_authorization_url: str = ""          # JWT 瘦身权限解析（unify-iam docs/09 Step 2）：IAM 授权解析端点
                                             # （GET Bearer→roles/permissions/ver）；空=由 iam_token_url 同源推导
                                             # /api/v1/auth/authorization；解析器关闭时回落 claims 快照（双读期）               # 权限即时吊销（doc11 附录B / user-manual §6 方案①）：IAM 版本点查端点；空=由 iam_token_url 同源推导 /api/v1/auth/versions
    iam_versions_token: str = ""             # X-IAM-Service-Token（对齐 IAM iam.versions.service-token）；空=关闭版本校验（不做即时吊销）
    iam_sso_base: str = ""                   # SSO authorize 的 IAM 后端基址（doc11 §4.1）；gateway 下企业 SSO 经此 302
    iam_hub_base: str = ""                   # IAM 统一登录 hub（unify-iam-web）基址；gateway 模式 web 无 token 时跳它登录，回跳带 ?access_token；dev 不用
    internal_token: str = ""                 # runtime↔server 服务间信任（doc09 §4.4，未配置则不校验）
    token_transport: str = "query"           # SSE 令牌传输（doc09 §4.5）：query=短时 ?access_token（dev，EventSource 兼容）；cookie 预留（生产 HttpOnly）

    # MinIO 对象存储（技能市场：技能文件内容存对象存储；沿用 data-platform-service 的 boto3
    # path-style 对接，已验证）。Endpoint 指向 S3 API 端口（不是 Console 端口），如
    # http://localhost:9000 或 https://oss-api.example.com；未配置/不可达时仅技能文件操作降级。
    minio_endpoint: str = "http://localhost:9000"
    minio_access_key: str = "rag_flow"
    minio_secret_key: str = "infini_rag_flow"
    minio_secure: bool = False
    minio_skills_bucket: str = "parlant-skills"
    # 共享评估缓存（已发布版本评估条目快照；Phase 2）
    minio_eval_cache_bucket: str = "parlant-eval-cache"
    eval_cache_max_entries: int = 5000
    # 链路观测原始结果归档（Langfuse 只留预览+引用；完整 payload 存对象存储）
    minio_artifacts_bucket: str = "parlant-artifacts"
    trace_artifact_ttl_days: int = 30
    trace_artifact_max_bytes: int = 2 * 1024 * 1024

    # 会话诊断（AI 诊断，独立于对话/评估模型；未配置时诊断任务 failed 并给出明确原因）
    diagnosis_llm_model: str = Field(
        default="", validation_alias=AliasChoices("DIAGNOSIS_LLM_MODEL_NAME", "DIAGNOSIS_LLM_MODEL")
    )
    diagnosis_llm_base_url: str = ""
    diagnosis_llm_api_key: str = ""
    diagnosis_timeout_seconds: float = 180.0
    diagnosis_max_turns: int = 50
    diagnosis_max_tokens: int = 8000

    # 自动仿真（阶段6）：客户模拟器 LLM 独立配置；未配置时发起仿真返回 503
    sim_llm_model: str = Field(
        default="", validation_alias=AliasChoices("SIM_LLM_MODEL_NAME", "SIM_LLM_MODEL")
    )
    sim_llm_base_url: str = ""
    sim_llm_api_key: str = ""
    sim_llm_timeout_seconds: float = 60.0
    sim_llm_max_tokens: int = 1200
    # 单轮等待业务 Agent 回复的超时（秒）；脚本 turn_timeout_seconds=0 时用此默认
    sim_turn_timeout_seconds: int = 120
    # 单次仿真最大轮次上限（脚本 max_turns 超过时截断）
    sim_max_turns_limit: int = 30
    # 轮询 runtime 会话事件的单次长轮询时长（秒）
    sim_event_poll_seconds: float = 2.0


@lru_cache
def get_settings() -> Settings:
    return Settings()