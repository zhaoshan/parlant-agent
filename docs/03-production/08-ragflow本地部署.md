# RAGFlow 本地部署（知识管理底座）

> 2026-12-02 安装；**2026-12-05 重部署为"MySQL 复用 + kvrocks 独立"方案**（本节按新方案记录）。
> RAGFlow 是开源 RAG 引擎（深度文档理解），本工程定义层 retrievers
> 的 `type: "ragflow_http"` 即对接它——为后续知识管理能力（检索器）提供底座。

## 部署形态

| 项 | 值 |
|---|---|
| 版本 | v1.0.0（官方预构建镜像 `infiniflow/ragflow:v1.0.0`，压缩 ~360MB；1.0 起不再区分 slim/full，模型全部外配） |
| 安装目录 | `/Users/zhaoshan/workspace/ragflow/docker/`（稀疏克隆，仅 docker/ 目录，31 个部署文件） |
| 编排 | `docker-compose.yml`（预构建镜像版；`docker-compose-macos.yml` 是源码构建版，**不用**） |
| 组件 | ragflow-cpu（API+worker+nginx）、es01（文档引擎）、minio（对象存储）、kvrocks（Redis 协议缓存/队列）、nats（消息队列） |
| **MySQL** | **复用既有容器 `spring-ai-alibaba-mysql`（MySQL 9.4，:3306）**——自带 mysql 服务块已从 `docker-compose-base.yml` 整段删除（含 ragflow 的 `depends_on.mysql`）。注意：仅挂 profiles 不够，compose 解析工程模型时会**预拉全部服务的镜像**（实测白下 848MB mysql:8.0.40），整段删除才干净 |
| 容器命名 | compose 顶层项目名 `COMPOSE_PROJECT_NAME=ragflow`（.env）+ ragflow-cpu 服务 `container_name: ragflow` → 主容器就叫 **ragflow**，其余 `ragflow-es01-1` 等 |

### 复用 MySQL 的配置（.env）

```
MYSQL_HOST=host.docker.internal   # 容器访问宿主机 MySQL
MYSQL_PORT=3306
MYSQL_PASSWORD=root123456         # 与 spring-ai-alibaba-mysql 一致（user 默认 root）
MYSQL_DBNAME=rag_flow             # 已预建：utf8mb4 / utf8mb4_unicode_ci（官方 init.sql 干的事）
```

⚠️ **版本差风险**：既有实例是 MySQL 9.4（官方锁 8.0.40），9.x 移除了 `mysql_native_password`。
PyMySQL 走 `caching_sha2_password` 正常则无碍；若连库报认证错，回退方案 = 去掉 .env 的
MYSQL_HOST 覆盖、带 `--profile mysql` 启动自带容器。

## 端口

| 服务 | 宿主端口 | 说明 |
|---|---|---|
| Web/API | **80** | `http://localhost`（`SVR_WEB_HTTP_PORT`） |
| RAGFlow API 直连 | 9380 | `SVR_HTTP_PORT`（管理台/API key 调用走 80 经 nginx 即可） |
| kvrocks | **6380** | 避让 iam-redis 6379；`.env KVROCKS_PORT`（v1.0.0 默认 6379，需改） |
| ES | 1200 | `ES_PORT`（v1.0.0 默认即 1200） |
| MinIO | 9000/9001 | — |
| ~~MySQL 5455~~ | — | 复用方案下无自带 mysql 容器，此端口弃用 |

## 常用命令

```bash
cd /Users/zhaoshan/workspace/ragflow/docker

docker compose up -d      # 启动（COMPOSE_PROJECT_NAME=ragflow；mysql 在 profile 下不会拉起）
docker compose down       # 停止（数据在 named volumes + 外部 MySQL，不丢）
docker compose ps         # 状态
docker logs -f ragflow    # 主服务日志（container_name 已固定为 ragflow）
curl -s http://localhost/api/v1/system/healthz  # 健康检查（db/redis/doc_engine/storage/mq 全 ok）
```

## ⚠️ Docker Desktop 重启后的必做项

ES 要求 `vm.max_map_count ≥ 262144`，该设置**随 Docker Desktop 重启失效**，失效后 ES 无法启动：

```bash
docker run --rm --privileged --pid=host justincormack/nsenter1 /bin/sh -c 'sysctl -w vm.max_map_count=262144'
```

（建议：Docker Desktop 重启后、启动 ragflow 前执行；或写进启动脚本。快速检查现值：
`docker run --rm mysql:latest cat /proc/sys/vm/max_map_count`。）

## 初始化步骤（Web UI，http://localhost）

1. **注册账号**：首次访问注册（邮箱+密码，本地实例随意）
2. **配置模型**（v1.0.0 不内置任何模型，必须外配）：
   - 头像 → User settings → **Model providers** → 选 **SiliconFlow** → 填 API Key（项目已有）
   - 添加 **Chat 模型**：`deepseek-ai/DeepSeek-V4-Flash`（或所用模型）
   - 添加 **Embedding 模型**：`BAAI/bge-m3`（中英混合检索推荐）或 `BAAI/bge-large-zh-v1.5`
   - **Set default models** 里指定默认 Chat / Embedding
3. **建知识库**：Dataset → Create dataset → 选 Embedding 模型 → Parsing mode=General
4. **传文档**：Files → Upload（勾 Parse on creation）→ 等解析完成（chunk 生成）
5. **取 API Key**（parlant 对接用）：头像 → **API** → Create new key（`ragflow-xxx`）

## 与 parlant-agent 的对接（已实施 2026-12-21）

**配置**：Agent 构建 → 检索器（retrievers[]，type=`ragflow_http`）：

| 字段 | 值 |
|---|---|
| Endpoint | `http://localhost/api/v1`（RAGFlow API 基址；代码拼 `/retrieval`） |
| API Key | RAGFlow Key `ragflow-xxx`（留空回退 runtime env `RAGFLOW_API_KEY`；存定义层 Mongo 明文） |
| 数据集 IDs（`dataset_ids`） | RAGFlow 知识库 ID（URL 或 `GET /api/v1/datasets` 取得），可多个——**必填** |
| 限定文档（`document_ids`） | 可选 |
| `top_k` / `min_score` / `fetch_limit` / `timeout_seconds` | 返回条数 / → `similarity_threshold`（null=默认 0.2）/ 拉取上限 / HTTP 超时 |
| 全局检索 `global` | 开=true：Agent 级，**每轮客户消息自动检索**；关=false：仅按引用挂载（后续） |
| `status` | active 才生效；inactive 跳过 |

**运行时行为**（runtime `app/services/ragflow_retriever.py` + `app/extensions/retrieval.py`）：
- 每轮客户消息：`on_preparing` 阶段用 `last_customer_message.content` 作 question 并行调
  `POST {endpoint}/retrieval`（`httpx trust_env=False`）→ `on_generating_messages` await 结果
  → 作为 tool event（`lifespan=response`、`tool_id=built-in:<title>`）进 message generation
  prompt 的 STAGED EVENTS（"Prioritize their data over any other sources"）
- 结果 data 形如 `{"results":[{"content","source","score"}],"total":N}`（content 截断 500 字，按相似度降序取 top_k）
- 失败（超时/连不上/HTTP 错误/`code≠0`）记 warning 返回空（不打断对话）
- 未配置完整（缺 endpoint / dataset_ids / api_key）的检索器加载时跳过
- **追踪**：每次检索生成一个子 span `retriever:<title>`（Langfuse observation type=retriever，
  parent=process），带 `langfuse.observation.input`（question/dataset_ids/top_k/min_score）与
  `langfuse.observation.output`（results chunks + total）；另有检索结果以 STAGED EVENTS 进入
  gen_ai.chat 的 prompt input
- 不用 SDK 的 `agent.attach_retriever`：它依赖启动期 `_setup_retrievers()` 注册 hooks，
  本项目 agent 是启动后热加载的（动态 attach 不生效）→ 用 EngineHooks 同语义复刻

**注意**：容器内访问宿主机其它服务用 `host.docker.internal`；宿主机（runtime）访问 RAGFlow 用 `localhost:80`

## 已做的本地调优

- **ES 堆压到 1g**（`docker-compose-base.yml` es01 environment 加 `ES_JAVA_OPTS=-Xms1g -Xmx1g`）：
  默认按 mem_limit(7.5G) 的 50% 自动堆出 **4G**，本机 Docker VM 共 7.7G 且与 parlant-mongo/
  spring-ai-alibaba-mysql 等容器并存——2026-12-02 实测 ES 因内存压力重启，期间 RAGFlow 报
  `failed to check index existence: dial tcp ...:9200: connection refused`（瞬时错误，
  ES 恢复后自愈）。若再遇同类报错先看 `docker ps` 里 es01 的 uptime 是否刚重启。

## 资源与边界

- Docker VM 7.7GB 内存下实测可跑（ES ~1GB + ragflow ~1GB + 其余轻量）；解析大 PDF 时
  DeepDoc（CPU 推理）吃 CPU，属正常
- 数据持久化：RAGFlow 业务数据在**外部 MySQL 的 `rag_flow` 库**；esdata/minio_data/kvrocks_data
  在 compose named volumes；`down` 不丢数据，`down -v` 清 volumes（不动外部 MySQL）
- 复用 MySQL 的边界：与 spring-ai-alibaba 项目库级隔离（各自 database），但大文档解析的
  写入压力共享同一实例；`.env` 默认密码（MinIO/ES）未改——本地开发可接受，**不要直接暴露公网**
