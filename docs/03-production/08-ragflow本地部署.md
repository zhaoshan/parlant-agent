# RAGFlow 本地部署（知识管理底座）

> 2026-12-02 安装。RAGFlow 是开源 RAG 引擎（深度文档理解），本工程定义层 retrievers
> 的 `type: "ragflow_http"` 即对接它——为后续知识管理能力（检索器）提供底座。

## 部署形态

| 项 | 值 |
|---|---|
| 版本 | v1.0.0（官方预构建镜像 `infiniflow/ragflow:v1.0.0`，压缩 ~360MB；1.0 起不再区分 slim/full，模型全部外配） |
| 安装目录 | `/Users/zhaoshan/workspace/ragflow/docker/`（稀疏克隆，仅 docker/ 目录，31 个部署文件） |
| 编排 | `docker-compose.yml`（预构建镜像版；`docker-compose-macos.yml` 是源码构建版，**不用**） |
| 组件 | ragflow-cpu（API+worker+nginx）、es01（文档引擎）、mysql、minio（对象存储）、kvrocks（Redis 协议缓存）、nats（消息队列） |

## 端口（已避让本地既有服务）

| 服务 | 宿主端口 | 说明 |
|---|---|---|
| Web/API | **80** | `http://localhost`（`SVR_WEB_HTTP_PORT`） |
| RAGFlow API 直连 | 9380 | `SVR_HTTP_PORT`（管理台/API key 调用走 80 经 nginx 即可） |
| MySQL | **5455** | 避让本地 3306（spring-ai-alibaba-mysql）；`.env EXPOSE_MYSQL_PORT` |
| kvrocks | **6380** | 避让 iam-redis 6379；`.env KVROCKS_PORT` |
| ES | 1200 | `ES_PORT` |
| MinIO | 9000/9001 | — |

## 常用命令

```bash
cd /Users/zhaoshan/workspace/ragflow/docker

docker compose -f docker-compose.yml up -d      # 启动
docker compose -f docker-compose.yml down       # 停止（数据在 named volumes，不丢）
docker compose -f docker-compose.yml ps         # 状态
docker logs -f docker-ragflow-cpu-1             # 主服务日志
curl -s http://localhost/api/v1/system/healthz  # 健康检查（db/redis/doc_engine/storage/mq 全 ok）
```

## ⚠️ Docker Desktop 重启后的必做项

ES 要求 `vm.max_map_count ≥ 262144`，该设置**随 Docker Desktop 重启失效**，失效后 ES 无法启动：

```bash
docker run --rm --privileged --pid=host justincormack/nsenter1 /bin/sh -c 'sysctl -w vm.max_map_count=262144'
```

（建议：Docker Desktop 重启后、启动 ragflow 前执行；或写进启动脚本。）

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

## 与 parlant-agent 的对接（下一步开发）

- 定义层 retrievers 已预留 `type: "ragflow_http"`（`agent-definition.json` 的 `retrievers[]`，
  字段含 endpoint/top_k/min_score 等）——检索器实体的引擎装配是后续开发项
- 对接参数：endpoint=`http://localhost/api/v1`（或宿主机 IP），API Key=上一步的 ragflow key，
  dataset_id=知识库 id
- 容器内访问宿主机其它服务用 `host.docker.internal`；宿主机（runtime）访问 RAGFlow 用 `localhost:80`

## 已做的本地调优

- **ES 堆压到 1g**（`docker-compose-base.yml` es01 加 `ES_JAVA_OPTS=-Xms1g -Xmx1g`）：
  默认按 mem_limit(7.5G) 的 50% 自动堆出 **4G**，本机 Docker VM 共 7.7G 且与 iam-kc/
  parlant-mongo 等容器并存——2026-12-02 实测 ES 因内存压力重启，期间 RAGFlow 报
  `failed to check index existence: dial tcp ...:9200: connection refused`（瞬时错误，
  ES 恢复后自愈）。若再遇同类报错先看 `docker ps` 里 es01 的 uptime 是否刚重启。

## 资源与边界

- Docker VM 7.7GB 内存下实测可跑（ES ~1GB + ragflow ~1GB + 其余轻量）；解析大 PDF 时
  DeepDoc（CPU 推理）吃 CPU，属正常
- 数据持久化在 compose named volumes（mysql_data/esdata/minio_data/kvrocks_data）；
  `down` 不丢数据，`down -v` 才清
- `.env` 里的默认密码（MySQL/MinIO/ES）未改——本地开发可接受，**不要直接暴露公网**
