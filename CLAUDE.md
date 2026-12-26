# Parlant 生产级客服 Agent 搭建工程 · 项目入口（CLAUDE.md）

> 给 Claude 看的项目总入口。定位、架构、启动方法、目录地图、关键约定都在这；细节见 `docs/` 与 `plan/`，当前能力与缺口见 `docs/06-dev-process/13-能力现状与待完善.md`。

## 一、这是什么

围绕 **Parlant v3.3.1** 搭建的一套「**可配置、可调度、可观测**」生产级客服智能体系统。
核心资产：

- **`agent-definition.json`** 是 Agent 配置的单一事实源（schema 见 `parlant-agent-runtime/app/models/definition.py`）。
- **langfuse** 展示整体执行链路（OTLP 直投）。

## 二、三应用架构（当前形态）

```
parlant-agent-web ──REST/SSE──> parlant-agent-server :8081 ──HTTP/SSE──> parlant-agent-runtime :8000
                                   │ 定义层（Mongo，server 独占写）+ 技能/诊断/仿真/平台配置（MySQL + MinIO）
                                   └─ 台账（MySQL：user_sessions / session_messages 等）
```

| 应用 | 定位 | 技术 | 端口 |
|---|---|---|---|
| **parlant-agent-runtime** | 执行引擎：`p.Server()` 加载 Agent、调度引擎（问答/旅程/工具）；**不直接面向前端**，Parlant REST/SSE 仅内网 | Python + FastAPI 包装 p.Server | 8000（REST/SSE）+ 8818（工具） |
| **parlant-agent-server** | BFF/元数据服务：定义层 **独占写** + 发布编排 + 会话代理 + SSE 透传；前端唯一入口 | Python + FastAPI（独立进程） | 8081 |
| **parlant-agent-web** | 统一前端：Agent 首页 + 浅色侧栏工作台（构建/技能市场/渠道部署/模拟对话/自动仿真/追踪与观测/系统设置）+ /console 坐席台 | Vite + React 19 + TS + Tailwind v4 + zustand + router 7 | 5173（dev） |

**关键设计决策**：
1. **执行与元数据分离**：runtime 只装载定义 → 执行；定义层 Mongo 由 server 独占写，发布时 server 推 runtime 热加载，runtime 启动时反向从 server 拉 published。runtime 的 session/customer/variable store 使用共享 Mongo（`SESSION_STORE_URI` 缺省复用 `MONGO_URI`）。
2. **问答全链路经 server 代理**：web 不直连 runtime；SSE 透传回前端；鉴权/CORS/内部 token 集中在 server（限流待补）。
3. **配置与运行分离**：定义层（Source of Truth）→ runtime 加载器转换为 Parlant 实体（Agent/Guideline/Journey/Variable/Glossary/CannedResponse/Tool）。
4. **server↔runtime 现阶段同步 HTTP + SSE 透传**；消息队列（削峰/解耦/故障转移）推迟阶段5 多 pod。

## 三、启动顺序

```bash
# 前置：MongoDB、MySQL、MinIO；按需 Qdrant / RAGFlow / Langfuse（根 .env 可放 LANGFUSE_* 三件套）
# 1. server（BFF）
cd parlant-agent-server && uv sync && cp .env.example .env && .venv/bin/python -m app.main
# 2. runtime（引擎；不可达 server 时降级本地示例，开发期可单独跑）
cd parlant-agent-runtime && uv sync && cp .env.example .env && .venv/bin/python -m app.main
# 3. web（前端）
cd parlant-agent-web && npm install && npm run dev   # localhost:5173，/api 代理到 8081
```

> 每个子项目自带 `README.md`（更详细）。

## 四、目录地图

```
parlant-agent/
├── CLAUDE.md                 # 本文件：Claude 项目入口
├── README.md                 # 快速启动与导航
├── plan/                     # 实施计划：README 总纲 + 阶段0~7
├── docs/                     # 技术参考（中文）
│   ├── 01-quickstart/ 02-concepts/
│   ├── 03-production/        # 生产实践：01 设计方法论、02 输入审核、03 人工转交、04 API增强、
│   │                         #   05 官方前端参考、06 可观测性、07 FastAPI/Web Widget、08 RAGFlow、
│   │                         #   09 技能市场、10 渠道部署、11 前端UI
│   ├── 04-execution-chain/ 05-sample-agents/
│   ├── specs/                # 已实现能力的规格与 AC（evidence-fusion/auto-simulation/诊断/UI 等）
│   ├── to-follow-up/         # 待跟进问题记录
│   └── 06-dev-process/       # 开发过程：01-12 专题记录 + 13 能力现状与待完善
├── parlant-agent-runtime/    # 执行引擎（见其 README）
├── parlant-agent-server/     # BFF（见其 README）
├── parlant-agent-web/        # 前端（见其 README）
├── invest-advisor-demo/      # 三方服务示例应用（智能投顾：文件存储客户/产品/订单；:8300）
├── design/                   # 设计稿（design/agentstudio/ v3.2 当前有效；admin/v1、chat/v2 历史稿）
├── .gitignore
└── .env                      # 根环境变量：LANGFUSE_*（不入库）
```

## 五、关键约定与陷阱（务必先读）

1. **Parlant 源码本地安装**：`parlant` 经 `[tool.uv.sources]` 指向 `../parlant` editable 安装（工作区外独立 repo）。**本地适配已挤压为 1 个提交（`cd7183a4`）、3 个文件**（基线 `ea737442`：litellm_service 惰性导入 Jina / opentelemetry console 开关 / sdk.py 评估任务名解析 bugfix），**升级平移 SOP 见 `docs/04-execution-chain/04-parlant升级平移指南.md`**。**2026-09-28 已落地去 hack 化**：
   - **保留的必需 hack（勿还原）**：`litellm_service.py`（惰性导入 `JinaAIEmbedder`，Intel 机器无 torch wheel）、`opentelemetry.py`（console exporter 加开关默认关，`PARLANT_OTEL_CONSOLE_EXPORTER=1` 才开；**timeout 是 runtime 配置非源码 hack**）。
   - **上游 bug 修复（应贡献上游）**：`sdk.py` 评估任务名解析（`split("_")[-1]` → `removeprefix`，否则含下划线 id 启动崩溃）。
   - **观测插桩已全部还原**（git checkout 5 文件：generation/engine/next_step/batch/entity_cq），功能迁入 runtime：**A 类 SDK patch → `app/patches/`（含模型护栏、缓存稳定哈希/原子写、工具/span 观测等）、B 类扩展 → `app/extensions/`（检索/证据融合/变量刷新/观测 hooks）、C 类工具 → `app/utils/`**。litellm patch（DeepSeek 关 reasoning + gen_ai.chat span）、EngineHooks（journey.progress index:名称 + process 根 span I/O）、langfuse_otel（OTEL 派生 + FastAPI instrument；litellm OTel 回调弃用）。升级时锚点由 `patch_guard` 硬校验。详见 `docs/06-dev-process/05` 与 `docs/04-execution-chain/04`。
2. **定义层 ↔ 引擎实体 id**：加载器显式传旅程/状态 id（`jny_*`/`sta_*`，进全局存储）；**带 `@` 后缀的实例**（草稿 `{agent_id}@draft`）子实体 id 统一加后缀隔离，否则旅程 id 冲突报错、状态 id 静默覆盖。
3. **热加载旅程必须后台补评估**：`reachable_follow_ups`（分叉条件表）只由 SDK 启动评估产出；热加载（publish/rollback/@draft）实体由 `AgentLoader` `asyncio.create_task` 后台逐旅程评估（缓存 `parlant-data/evaluation_cache.json`，实测可达 8 分钟，阻塞会拖死 load/会话创建）。评估完成前 fork 暂不可推进。**评估内容是评估时的模型生成的，可能静默残缺**（缺分支不报错、旅程跑偏但无 invalid condition id）——换模型/旅程结构变更后需质检分叉完整性，运维 SOP 见 `docs/06-dev-process/07-评估机制与evaluation-cache.md`。
4. **服务间 502 陷阱**：本机 macOS 系统代理（`:7899`）+ httpx `trust_env` 默认读 → 127.0.0.1 请求被转代理。**runtime↔server 全部 httpx 客户端 `trust_env=False` 直连**；server 的 `load_agent` 超时单独 600s。
5. **时间一律 UTC**（`datetime.now(timezone.utc).replace(tzinfo=None)`）；**request_id/user 用 query 参数传中文**（header 会 latin-1 乱码）；**消息历史落库靠 SSE 旁路**（前端必须始终开 SSE）。
6. **会话有效性在台账侧判定**（status=active 且未结束且未超时），不依赖 runtime 本地文件；runtime 的 session/customer/variable store 使用共享 Mongo（`SESSION_STORE_URI` 缺省复用 `MONGO_URI`；早期 `parlant-data/sessions.json` 历史数据不再读取）。
7. **Parllant 陷阱**：建会话前必须先建客户（否则 ItemNotFoundError）；`POST /sessions` body 传 id 被忽略；事件 DTO 的 `source/kind` 在顶层、`data` 内才是 message/status；p.Server() 核心 store 默认 transient（实体不落盘，靠启动时重建）。
8. **tool 节点必须补建 REEVALUATION 关系**（`app/core/builder.py::_build_journey`）：loader 直接 `_create_state` 会绕过 SDK `_transition` 的关系创建 → 迭代2 反查不到 → 重评估返回 0 → **tool→fork 不推进**。**任何"分支依赖工具结果"的旅程都依赖这条关系**；变量默认值**勿承载具体业务断言**（全量注入 LLM，会在无关节点被当事实引用，见 `docs/to-follow-up/挽留计数与工具职责.md`）。
9. **变量与证据融合**：工具写入变量后由 `app/extensions/variable_refresh.py` 在下一轮迭代前刷新上下文变量快照；证据融合只融合检索器、`tavily_search`、以及 `evidence_fusion=true` 的 `invoke_skill`，其它工具原样保留（见 `docs/specs/variable-refresh.md`、`docs/specs/evidence-fusion.md`）。

## 六、工程化 Harness（开发流程强制）

> 通过 `.claude/rules/`（约束）+ `.claude/hooks/`（自动拦截）+ `.claude/commands/`（场景命令）保证代码质量。
> 规则对 Claude 是上下文，**hooks 才是硬拦截**；所有不满足门禁的收尾会被 Stop hook 打回。

### 工作流（每个功能/缺陷都按此走）
1. 写规格：`/feature-spec <name>`（或手工在 `docs/specs/<feature>.md`）写 **EARS 验收标准**（`AC-<模块>-<序号>`），禁止“功能正常”这类不可判定描述。
2. 每个 AC 至少 1 个可执行测试，测试名/注释引用 AC 编号；改生产代码必须同时改同子应用测试。
3. 实现后跑 `/acceptance-review` 与 `/quality-gate`，通过后再提交。
4. 部署前跑 `/deploy-check`。

### Rules（`.claude/rules/`，自动加载）
- `testing.md`：**全项目强制** EARS 验收标准 + AC→可执行测试映射 + 三个子应用测试约定（runtime/server: pytest；web: Vitest+Testing Library）。
- `engineering-standards.md`：边界条件、错误处理、多副本部署、业务并发、安全、兼容性、可观测性统一要求 + 交付门禁说明。
- `architecture-runtime.md` / `architecture-server.md` / `architecture-web.md`（path-scoped）：各子应用目录结构、分层边界、接口契约、禁止规则。
- `api-contracts.md`（path-scoped）：定义 schema / REST / SSE / 鉴权 / 工具与检索器结果契约。
- `observability-release.md`：上线前可观测性检查（指标采集 / 监控看板 / 告警 / 开源 APM 选型 / 发布就绪清单；当前可暂不实现但发布前必须评估）。

### Hooks（`.claude/settings.json` → `.claude/hooks/`）
- `PreToolUse(Bash)` → `pre-bash-guard.sh`：拦截危险命令（rm -rf 根、force push main、`curl|sh`、git add .env）。
- `PostToolUse(Edit|Write)` → `post-edit-check.sh`：单文件快速检查（Python 语法+ruff+策略 SAST；web tsc+oxlint+策略；依赖清单变更触发 SCA 提示）。
- `Stop` → `stop-delivery-gate.sh`：**交付门禁**——changed-lines 的 ruff/mypy/bandit + web `tsc -b`/oxlint + secret/SAST 策略扫描 + 同一子应用测试文件与 `AC-` 引用校验 + pytest/vitest 执行；失败 exit 2 打回。
- `SessionStart` → `session-start.sh`：提示缺失的工具链（请先 `uv sync` / `npm install`）。
- 工具链：server/runtime `uv sync` 会装 dev 组（pytest/ruff/mypy/bandit/pip-audit）；web `npm install` 含 vitest/jsdom/@testing-library。

### Commands（`.claude/commands/`）
- `/feature-spec <name>`：生成 EARS 验收标准与测试映射（不改代码）
- `/acceptance-review`：对照 AC 与工程规范审查当前变更
- `/quality-gate`：运行完整交付门禁（lint/类型/SAST/策略/AC 测试约束/测试）
- `/security-scan`：secrets + SAST（bandit+策略）+ SCA（npm audit / pip-audit）
- `/deploy-check`：部署前检查（依赖/env/schema/重启/契约）

## 七、术语对照（简体中文 → Parlant 英文）

Guideline=指南 · Journey=旅程 · JourneyState=状态 · Canned Response=预设话术 · Context Variable=变量 · Glossary=术语表 · Tool=工具 · Retriever=检索器 · Relationship=关系 · Observation=观察 · AgentDefinition=定义。

## 八、当前状态与待完善

- **阶段0~4 已完成**；阶段5 中人工转交/坐席台、API 鉴权骨架、Web Widget、观测去 hack 化落地；阶段6 自动仿真 v1、技能市场 + `invoke_skill`、证据融合、会话诊断、变量刷新、界面一致性已落地（详见 `docs/06-dev-process/13-能力现状与待完善.md`）。
- **仍需完善（摘要）**：输入审核、限流/审计、runtime 多 pod/HA/队列、Prometheus/告警/日志采集、版本×渠道部署矩阵与钉钉/飞书、IAM 个人账号与租户隔离激活、guideline 匹配性能优化、平台级技能（阶段7）。
- 规格与验收标准见 `docs/specs/`；排障结论见 `docs/06-dev-process/` 与 `memory/`。
