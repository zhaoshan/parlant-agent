# 15. runtime 多 pod 前置验证记录（2026-12-26）

> 验证目标（对应方案文档 14 的前置风险）：
> 1. 草稿评估结果与正式版本评估结果放在不同存储（Redis / OSS-MinIO）的可行性；
> 2. 本机启动 + 本地 Docker 启动是否能模拟多 pod 验证。
> 结论：**两项均可行，但发现 3 个实现前必须处理的缺口**（见 §4）。

---

## 1. 存储基础设施验证

### 1.1 Redis

本地 `iam-redis`（Docker，`redis:7-alpine`，实际 `redis_version:7.4.12`，standalone）：

- `PING` → `PONG`；
- 基本读写/过期：`SET key value EX 60` / `GET` / `DEL` 正常；
- Streams 基础能力 smoke：
  - `XGROUP CREATE ... MKSTREAM`
  - `XADD`
  - `XREADGROUP GROUP ... COUNT 1 STREAMS ... >`
  - `XPENDING` 返回 pending 信息
  - `XAUTOCLAIM ... 0 0-0 COUNT 1` 成功转移 pending entry
  - `DEL` 清理成功
- 配置观察：`appendonly=no`，RDB `save` 已启用，`maxmemory-policy=noeviction`。
- **缺口**：
  - 当前 server / runtime Python venv 未安装 `redis` 客户端包（需要新增依赖并配置 `REDIS_URL`）；
  - 本地 Redis 未开 AOF；生产按方案开启 AOF/RDB 或哨兵/集群。

### 1.2 对象存储（现有 MinIO/OSS 客户端）

通过 server 现有 `MinioClient` 配置验证：

- `ping` / `list_buckets` 成功；
- `parlant-artifacts`、`parlant-skills` bucket 可访问；
- **发现写入问题**：使用现有 `MinioClient.put_bytes()` 上传测试 JSON 时发生
  `SSLEOFError`（botocore urllib3 走系统代理导致 SSL 握手失败）；
- 同一参数改用 `botocore Config(proxies={})` 后 `put_object` / `get_object` / `delete_object` 全部成功。
- **结论**：对象存储读写本身可用；`MinioClient` 需补 `proxies={}`（或等价无代理配置）后再用于评估缓存上传。此问题与本项目其他客户端 `trust_env=False` 直连约定同类。

### 1.3 评估缓存格式与规模

现有本地 `parlant-agent-runtime/parlant-data/evaluation_cache.json`：

- 169,920 bytes（约 166 KB），JSON 可正常解析/序列化；
- `guideline_evaluations_3.3.1`：51 条，字段 `creation_utc/id/properties/version`；
- `journey_evaluations_3.3.1`：7 条，字段 `creation_utc/id/node_properties/edge_properties/version`；
- `node_properties` key 中已有 53 个带 `@` 的实例后缀 key，说明草稿/实例评估结果与正式结果确实通过实例后缀区分，存储体量可直接放 Redis 或对象存储。

---

## 2. 草稿/正式评估结果分存的可行性

### 2.1 代码验证

通过 runtime venv 对 `parlant.sdk._CachedEvaluator` 做了无 LLM 的集合代理探针：

- `evaluate_journey` / `evaluate_guideline` 的缓存命中路径通过
  `self._(journey|guideline)_collection.find_one(...)` 读取；
- 将 `_journey_collection` / `_guideline_collection` 替换为自定义 proxy collection 后，
  草稿/正式查询可分别路由到 `draft_redis` / `published_oss`，缓存命中返回
  `JourneyEvaluation` / `GuidelineEvaluation`，探针结果 `collection_proxy_feasible=True`；
- 现有 `journey` 哈希包含 `journey.id`（`@draft` 与 `@version` 天然不同 key）；
- **注意**：`guideline` 哈希只按内容计算，不含实例 id。因此：
  - 若草稿与正式**同名同内容指南**共享评估结果，可继续按内容寻址共享（推荐，避免重复评估）；
  - 若要求指南也严格按草稿/正式分库，需要在 `AgentEvaluator._evaluate_guideline` 传入/绑定 `instance_id` 的上下文（或由 loader 记录所属实例），再让 collection proxy 路由；可行但需额外改动。

### 2.2 推荐存储映射

| 评估对象 | 存储 | Key/命名空间 | 说明 |
|---|---|---|---|
| 正式 `{agent_id}@{version}` 评估 | OSS/MinIO（不可变快照/manifest） | 版本实例 id + 内容 hash | 发布前在任意 pod 评估一次并上传；所有 pod 按需读取合并 |
| 草稿 `{agent_id}@draft` 评估 | Redis 短 TTL | `parlant:eval:draft:{agent_id}:{fingerprint}` | 不写 OSS/MinIO，草稿变化后新 fingerprint / TTL 淘汰 |
| 本地 | `evaluation_cache.json` | 兼容现有 SDK 行为 | 作为本地一级缓存；远端缺失/不可用时仍可工作 |

### 2.3 需要实现/验证的改造点

1. `MinioClient` 无代理配置修复（当前写入实测失败）；
2. 运行时安装 `redis` Python 依赖、读取 `REDIS_URL`；
3. 在 `p.Server.__aenter__` 之后、后台加载 agents 之前安装/替换 `_CachedEvaluator` 两个 collection proxy（或等价 patch）；需验证真实 `p.Server` 生命周期下的替换时机；
4. 草稿/发布评估缓存的合并、锁与写入失败降级（评估本身不能因缓存远端失败而失败）；
5. 指南是否需要严格按 draft/published 分库（建议先共享内容寻址缓存，仅旅程按实例后缀分离）；
6. 评估缓存远端合并后应用回引擎（`_apply_single_evaluation`）及 `eval_status` 共享状态验证。

---

## 3. 本机 + Docker 多 pod 模拟验证

### 3.1 已验证可行的部分

- Docker Server `28.0.1` 可用，已拉取 `python:3.11-slim`；
- 容器 → 宿主机（`host.docker.internal`）：
  - `8081`（server）、`27017`（Mongo）、`6379`（Redis）TCP 均 open；
  - 容器内 `http://host.docker.internal:8081/health` 返回 HTTP 200；
  - 容器内 `redis-cli -h host.docker.internal -p 6379` 认证后 `PING` → `PONG`；
- 宿主机 → 容器映射端口：启动 `python -m http.server 18080` 容器并以 `-p 18080:18080` 映射，宿主机请求返回 HTTP 200；
- 容器使用 `--add-host=host.docker.internal:host-gateway` 时解析到宿主机网关（实测 IPv4 `192.168.65.254`）；Docker Desktop 通常也自带该解析。

### 3.2 方式 B（两个 runtime 都在 Docker 网络）已验证

2026-12-26 已用 Docker 网络 + Nginx + 两个探针容器完成方式 B 拓扑验证（探针容器代替真实 runtime，验证网络/代理能力；真实 runtime 容器化见 §3.3 限制）：

- 创建 Docker network，启动 `probe-a:8000`、`probe-b:8000` 与 `probe-lb`（Nginx upstream `probe-a/probe-b`）；
- Nginx 使用 `random two least_conn` + `proxy_buffering off` + `proxy_connect_timeout 2s` + `proxy_next_upstream error timeout http_502 http_503 http_504`；
- 10 次请求分布到两个探针（非全部打到单点）；SSE `/stream` 返回 `data: 0/1/2` 逐帧透传；
- stop `probe-a` 后，Nginx 对失败 upstream 标记临时不可用并切换到 `probe-b`（首请求有 connect timeout 后重试，后续请求直接到 b）；
- 结论：**方式 B 的 Docker 网络 + Nginx L7 代理 + SSE + 被动故障切换可行**。生产仍由 K8s Service/readiness 或 HAProxy/Traefik 做主动健康检查；Nginx 开源版只有被动失败重试。

> 注意：探针中默认 upstream 选择曾偏向首个节点，建议本地验证显式配置 `least_conn` / `random two least_conn`（或使用 HAProxy），并在真实 runtime 验证时确认分布。

### 3.3 发现的限制/注意事项

1. **仓库没有 runtime Dockerfile**（只有基础设施 `docker-compose.yml`），要跑真实 runtime 容器需补镜像构建（Python 3.11 + `uv sync` + 本地 `../parlant` editable 源码；注意不能把 `.env`/密钥打进镜像）。
2. **宿主机端口与工具端口**：
   - 当前本机已有 runtime 占用 `8000` 和 `8818`，server 占用 `8081`；
   - `runtime/main.py` 目前创建 `p.Server(host=settings.host, port=settings.port, ...)`，**未暴露 `tool_service_port` 配置**，默认 8818；
   - 两个宿主机 runtime 进程会撞 8818 端口；**本机 + Docker 双 pod 没问题**（容器内 8818 是独立网络命名空间；宿主机 runtime 用 8818；Docker 映射 `-p 8001:8000`，不要映射 8818）；两个 Docker 容器也各自独立。
   - 若要两个宿主机进程并行，需补 `TOOL_SERVICE_PORT` 配置（或改为容器模拟）。
3. **PARLANT_HOME**：默认是启动 cwd 下 `parlant-data/`（`evaluation_cache.json` 等）；本机与容器若挂同一目录会并发读写同一缓存，必须为每个 pod 指定独立 `PARLANT_HOME`/volume。
4. **环境变量**：
   - 本机 runtime：`HOST=127.0.0.1`、`SERVER_BASE_URL=http://127.0.0.1:8081`、Redis/Mongo 指向本机；
   - Docker runtime：`HOST=0.0.0.0`、`SERVER_BASE_URL=http://host.docker.internal:8081`、`MONGO_URI`/`QDRANT_URL`/`REDIS_URL` 的 host 改为 `host.docker.internal`；`RUNTIME_ADVERTISE_URL`（仅启用可选 pod 注册/定向时）填 server 宿主机可达的 `http://127.0.0.1:8001`；
   - 不要把真实 `.env` 打进镜像，使用 `--env-file` 或环境变量；密码不要写进验证脚本/文档。
5. **Service DNS/LB**：当前项目没有 Kubernetes Service；本机+Docker 双实例验证时，推荐用 **Nginx 容器**做本地 L7 反向代理（比直接指向单地址更接近生产 Service/LB），server 仅配置 `RUNTIME_BASE_URL=http://127.0.0.1:9000`：
   - 若宿主机 runtime + Docker runtime：Nginx 容器（`--add-host=host.docker.internal:host-gateway`）upstream 分别指向 `host.docker.internal:8000`（宿主）和 `host.docker.internal:8001`（Docker 映射口）；
   - 若两个 runtime 都在 Docker 网络：upstream 指向 `runtime-a:8000`、`runtime-b:8000` 更接近生产拓扑；
   - SSE 必须关闭缓冲：`proxy_buffering off; proxy_cache off; proxy_request_buffering off; proxy_read_timeout 3600s; proxy_http_version 1.1; proxy_set_header Connection "";`；
   - OSS Nginx 只有被动失败重试（`max_fails/fail_timeout`、`proxy_next_upstream error timeout http_502 http_503 http_504`），没有主动健康检查；生产中由 K8s readiness/Service 或 HAProxy/Traefik 提供。
6. **当前代码还不能做完整多 pod E2E**：Redis 锁/Streams、版本化按需加载、变量 store 修复、共享评估缓存都尚未实现；现在启动第二个 runtime 连接当前共享 Mongo 还可能触发已知的加载器删除共享变量问题。因此当前验证完成到**基础设施与方案可行性**，完整 E2E 需在 Phase 0/1 落地后用两个 runtime（本机 + Docker）验证。

---

## 4. 前置验证结论与下一步

| 项 | 结论 | 待办 |
|---|---|---|
| 草稿放 Redis + 正式放 OSS/MinIO | **可行**（Redis/对象存储均可用，缓存体量小；collection proxy 已验证可行） | 修 `MinioClient` 无代理；加 redis 依赖/配置；实现 collection proxy 与合并锁 |
| 方式 B：两个 runtime 都在 Docker 网络 + Nginx | **可行**（Docker 网络/Nginx 分发/SSE/被动切换已用探针验证；真实 runtime 需自建镜像/独立 PARLANT_HOME） | 补 runtime Dockerfile；Phase 0/1 后用两个 runtime 容器 + Nginx 跑真实双 pod 验证 |
| 指南草稿/正式严格分库 | 可做但需传实例上下文；内容寻址共享也可行 | 决定是否严格分库（建议先共享指南评估，旅程按实例后缀分离） |


---

## 5. Phase 0~4 完成后的双容器 E2E 实录（2026-12-26）

**拓扑**：`runtime-a` + `runtime-b`（Docker 网络 `parlant-multipod`，各自独立 `PARLANT_HOME` 与缓存目录）+ `runtime-nginx`（`random two least_conn`，`:8000->80`）；server 仍跑宿主机 `:8081`，经 Nginx 访问 runtime，容器经 `host.docker.internal` 访问 server/Mongo/Redis/Qdrant。镜像由 `parlant-agent-runtime/Dockerfile` 构建（`scripts/build_multipod_image.sh`）。

**验证结果**（Agent 含 journey + variable + tool `journey_node_counter`）：

1. **发布不 fan-out**：发布 `agent-e2e-s5-...@1.0.0` 前两 pod 均 `loaded_count=8`；发布后仅 `runtime-a=9`、`runtime-b=8`（请求经 Nginx 落到 a，a 同步评估并上传共享缓存；指针条件切换）。
2. **任意 pod 按需加载 + 共享缓存**：直接向 `runtime-b` 请求 `ensure` 后 `runtime-b=9`，日志 `on-demand` 加载并 `cache命中预判=True` / 旅程 `用时=0.1s`（未重复调 LLM 评估）。
3. **跨 pod FIFO 与消息 ledger**：同一会话连续两条客户消息经 Nginx 创建/发送；`runtime-a` 持租约依次处理（Mongo `runtime_session_state.processed_offset=2`，`runtime_session_turns` 两轮 `completed` 且 `pod_id=runtime-a`）；无 SSE 客户端时消息历史仍完整（客户 2 条 + agent 回复/preamble，`request_id` 按轮正确关联）。
4. **故障转移与恢复**：`docker stop runtime-a` 后 Nginx 健康检查全部落到 `runtime-b`，server `/health` 仍 ok；同会话第三条消息由 `runtime-b` 接管处理（turn `pod_id=runtime-b`，`processed_offset=25`），消息 ledger 完整；`docker start runtime-a` 后其重新加载 9 个实例（命中共享缓存），Nginx 恢复向 a/b 轮询分发。

**注意**：本环境 MinIO 为远端对象存储（`oss-api.cloud-agent.top`），首次快照读取约 12~23s；server 侧对评估缓存快照做了进程内 TTL 缓存（合并即更新），runtime 拉取超时默认 60s。生产对象存储本地/内网时应更快。
