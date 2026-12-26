# parlant-agent

围绕 **Parlant v3.3.1** 搭建的生产级客服 Agent 系统：可配置、可调度、可观测。

- **单一事实源**：`agent-definition.json`（schema 见 `parlant-agent-runtime/app/models/definition.py`）
- **三应用**：`parlant-agent-web`（5173）→ `parlant-agent-server`（8081，BFF/元数据 + 会话代理）→ `parlant-agent-runtime`（8000，Parlant 执行引擎 + 8818 工具）
- **数据**：MongoDB（Agent 定义 + runtime 会话/客户/变量 store）、MySQL（台账/技能/诊断/仿真/平台配置）、MinIO（技能包/链路 artifact）、Langfuse（执行链路观测）

## 快速启动

```bash
# 前置：MongoDB、MySQL、MinIO；按需 Qdrant / RAGFlow / Langfuse
# 1) server（BFF，定义层唯一写方）
cd parlant-agent-server && uv sync && cp .env.example .env
.venv/bin/python -m app.main

# 2) runtime（执行引擎；启动时向 server 拉取 published 定义）
cd parlant-agent-runtime && uv sync && cp .env.example .env
.venv/bin/python -m app.main

# 3) web（统一前端，/api 代理到 8081）
cd parlant-agent-web && npm install && npm run dev
```

首次使用先完成 `.env` 配置（数据库连接、模型配置、`INTERNAL_TOKEN` 等），不要提交任何 `.env` 或密钥。

## 已落地能力（摘要）

- Agent 构建工作台（指南/旅程/变量/术语/话术/工具/检索器/关系/观察/边界）、草稿试跑、版本发布与差异对比、静态配置审计
- 模拟对话、追踪与观测（按轮查看 + Langfuse 链路）、会话诊断
- 人工转交与 `/console` 坐席台、Web Widget 渠道部署
- 技能市场与 `invoke_skill`、证据融合（仅检索器 / `tavily_search` / 开启开关的技能）、变量刷新
- 自动仿真 v1（客户模拟器对练）、IAM 鉴权接入（dev/gateway）

## 文档

- [CLAUDE.md](CLAUDE.md)：开发入口、关键约定与陷阱、工程化门禁
- [docs/README.md](docs/README.md)：技术参考与文档索引
- [docs/06-dev-process/13-能力现状与待完善.md](docs/06-dev-process/13-能力现状与待完善.md)：当前能力盘点与下一步缺口
- 子项目说明：[runtime](parlant-agent-runtime/README.md) · [server](parlant-agent-server/README.md) · [web](parlant-agent-web/README.md) · [invest-advisor-demo](invest-advisor-demo/README.md)
