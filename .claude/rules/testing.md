# 测试与验收标准规则（全项目强制）

> 适用于三个子应用：`parlant-agent-runtime`、`parlant-agent-server`、`parlant-agent-web`。
> 核心原则：**先写可判定的验收标准（AC），再写实现与测试；没有 AC 编号与可执行测试的功能不算交付。**

## 1. 验收标准（EARS）——强制

每个功能/缺陷修复在实现前，必须先在 `docs/specs/<feature>.md`（或对应设计文档的 `## 验收标准` 章节）写出验收标准。每条必须有唯一编号 `AC-<模块>-<序号>`（如 `AC-SKILL-01`），使用 EARS 句式，**可判定、可观察、可测试**：

| 句式 | 模板 | 示例 |
|---|---|---|
| 事件驱动 | WHEN <触发>，THE SYSTEM SHALL <响应> | WHEN 用户提交无效邮箱，THE SYSTEM SHALL 返回 400 并附带字段级错误信息 |
| 状态驱动 | IF <前置条件>，THEN THE SYSTEM SHALL <响应> | IF 库存不足，THEN THE SYSTEM SHALL 拒绝下单并返回 `INSUFFICIENT_STOCK` 错误码 |
| 持续约束 | WHILE <状态>，THE SYSTEM SHALL <持续保证> | WHILE 支付处理中，THE SYSTEM SHALL 保证同一订单不会被重复扣款 |
| 可选特性 | WHERE <配置/开关>，THE SYSTEM SHALL <行为> | WHERE `mode=draft`，THE SYSTEM SHALL 使用 `@draft` 独立实例 |
| 非预期 | IF <异常>，THEN THE SYSTEM SHALL <降级/错误> | IF 检索器超时，THEN THE SYSTEM SHALL 跳过注入且不中断对话 |

**禁止**：“功能正常”“性能良好”“用户体验好”“兼容旧版本”这类无法判定的描述。写不出测试用例的 AC 视为不合格，先改写 AC。

## 2. AC → 可执行测试（硬性）

1. **每条 AC 至少对应 1 个可执行自动化测试**；测试名称或紧邻注释必须引用 AC 编号（Python 函数名可用下划线形式如 `test_claim_conflict_returns_409__AC_CONSOLE_03`，前端/注释可用 `// AC-WEB-02`；门禁同时接受 `AC-` 与 `AC_` 两种写法）。项目 Stop hook 会校验新增/修改测试文件是否包含 AC 编号引用。
2. **改动任一子应用的生产代码（app/src 下）必须同时新增/更新该子应用的测试文件**，否则交付门禁拦截；纯文档/样式/配置改动除外。确需跳过时在交付说明中写明原因。
3. 测试必须覆盖：主路径 + 至少一个边界条件 + 至少一个错误/异常路径（见 `engineering-standards.md`）。不得只有 happy path。
4. 每个缺陷修复必须带回归测试（先能复现失败，再修复通过）。
5. 测试必须确定性、离线可跑：不调用真实 LLM / RAGFlow / 外部 HTTP / 外部 MinIO；用 fake/monkeypatch/依赖注入/固定时钟/固定数据。集成测试显式标注并默认可跳过。
6. 禁止在测试/夹具中写真实密钥、真实客户 PII 或生产连接串。

## 3. 各子应用测试约定

### parlant-agent-runtime（Python / pytest）
- 目录：`parlant-agent-runtime/tests/`，文件 `test_*.py`；运行：`cd parlant-agent-runtime && .venv/bin/pytest -q`（或 `uv run pytest -q`）。
- 单元测试对象：纯函数与解析逻辑（`app/utils/*`、`ragflow_retriever` 的结果整理、`retrieval._scoped_retrievers`、definition 校验）、`patch_guard` 锚点断言。
- 涉及 `p.parlant` EngineContext / hooks 时用轻量 fake（如 `SimpleNamespace`）构造最小上下文，禁止启动真实 `p.Server()`。
- 不得依赖 `../parlant` 真实 LLM 评测；评估缓存测试使用固定 JSON 夹具。

### parlant-agent-server（Python / pytest + asyncio）
- 目录：`parlant-agent-server/tests/`，文件 `test_*.py`；运行：`cd parlant-agent-server && .venv/bin/pytest -q`。`asyncio_mode=auto`。
- HTTP 测试用 `httpx.ASGITransport` / FastAPI TestClient 与依赖覆盖；不连真实 Mongo/MySQL/MinIO。
- 存储测试用 FakeRepository / FakeStorage（参考 `SkillService` 已有 FakeStorage 单测方式）；需要 DB 的测试必须显式标记 integration 且缺环境变量时 `pytest.skip`。
- API 契约测试必须断言：HTTP 状态码、错误 `detail`/错误码、响应字段形状、鉴权拒绝（401/403）、幂等与并发行为（如认领 409、同 message_id upsert）。
- 时间断言用 UTC naive ISO（`datetime.now(timezone.utc).replace(tzinfo=None)`）。

### parlant-agent-web（TypeScript / Vitest + Testing Library）
- 目录：`src/**/*.test.ts(x)` / `*.spec.ts(x)`；运行：`cd parlant-agent-web && npm test`（`vitest run`）；类型/构建：`npm run build`（`tsc -b && vite build`），lint：`npm run lint`（oxlint）。
- 组件测试用 `@testing-library/react` + jsdom，断言用户可见行为（角色/文本/点击结果/请求参数），不断言内部实现细节。
- API 调用用 `vi.mock('../api/client')` 或 mock fetch，禁止真实网络；SSE/定时器用 fake timers 并在测试结束清理。
- 纯函数（`utils/*`、diff、格式化）优先单测；路由/恢复逻辑测试覆盖刷新、无数据、错误态、空态。
- 所有新组件必须有至少一个渲染/交互测试；类型错误视为测试失败。

## 4. 交付前自检

- [ ] 设计文档/PR 描述列出 AC 列表（`AC-xxx-01`…）
- [ ] 每个 AC 有同名/带编号的测试用例，且 `pytest` / `npm test` 通过
- [ ] 新增/修改生产代码同时有同子应用测试文件改动
- [ ] `npm run build`、`ruff`、`mypy`、SAST/SCA 门禁通过（见 hooks 与 `/quality-gate`、`/security-scan`）
