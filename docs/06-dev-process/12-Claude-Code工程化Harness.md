# Claude Code 工程化开发 Harness（2026-12-22）

目标：通过 `.claude/` 下的 **rules（约束）+ hooks（自动拦截）+ commands（场景命令）** 把「可判定验收标准 → 可执行测试 → 质量/安全/规范门禁」固化到日常开发流程，保证生成代码可交付。

## 1. 目录结构

```
.claude/
├── settings.json                 # 项目级 hooks 绑定（入库；settings.local.json 仍本地忽略）
├── rules/
│   ├── testing.md                # 全项目：EARS 验收标准 + AC→测试映射（强制）+ 三应用测试约定
│   ├── engineering-standards.md  # 全项目：边界/错误/多副本/并发/安全/兼容/可观测 + 交付门禁
│   ├── architecture-runtime.md   # path-scoped: parlant-agent-runtime/** 分层/边界/契约/禁止
│   ├── architecture-server.md    # path-scoped: parlant-agent-server/** 分层/边界/契约/禁止
│   ├── architecture-web.md       # path-scoped: parlant-agent-web/** 分层/边界/契约/禁止
│   └── api-contracts.md          # path-scoped: routers/api/definition：REST/SSE/鉴权/定义契约
├── hooks/
│   ├── pre-bash-guard.sh         # PreToolUse(Bash)：危险命令拦截（返回 permissionDecision=deny）
│   ├── post-edit-check.sh        # PostToolUse(Edit|Write)：快速语法/lint/类型/策略/依赖 SCA
│   ├── stop-delivery-gate.sh     # Stop：交付门禁（changed-lines lint/类型/SAST/AC/测试）
│   ├── session-start.sh          # SessionStart：工具链缺失提示 + 规则入口提示
│   └── harness_gate.py           # 统一实现（stdlib only；模式 post-edit|stop|full|security|pre-bash）
├── commands/
│   ├── feature-spec.md           # /feature-spec 生成 EARS 验收标准 + 测试映射
│   ├── acceptance-review.md      # /acceptance-review 对照 AC 与规范审查变更
│   ├── quality-gate.md           # /quality-gate 全量交付门禁
│   ├── security-scan.md          # /security-scan secrets + SAST + SCA
│   └── deploy-check.md           # /deploy-check 部署前检查
docs/specs/README.md              # 规格/AC 模板（每条 AC 至少一个测试引用 AC 编号）
```

## 2. 工作流

1. `/feature-spec <name>` → 写 `docs/specs/<name>.md`：EARS 句式验收标准（`AC-<模块>-<序号>`，可判定，禁止“功能正常”）。
2. 为每条 AC 写可执行测试（测试名/注释含 `AC-` 编号），覆盖主路径 + 边界 + 错误路径。
3. 实现后 `/acceptance-review` → `/quality-gate`（Stop hook 也会自动拦截）。
4. 改依赖/环境/schema 时 `/deploy-check`。

## 3. Hooks 能力

| 事件 | 脚本 | 行为 |
|---|---|---|
| PreToolUse(Bash) | `pre-bash-guard.sh` | 拦截 `rm -rf /`、force push main、`curl|sh`、`git add .env` 等 |
| PostToolUse(Edit\|Write) | `post-edit-check.sh` | Python: `py_compile` + ruff(changed lines) + 策略 SAST；Web: `tsc -b` + oxlint(changed lines) + 策略；`package*.json` 触发 `npm audit`；`pyproject/uv.lock` 变更提示交付前 `/security-scan`（pip-audit 分钟级，不在编辑期跑） |
| Stop | `stop-delivery-gate.sh` | 交付门禁：secret/禁止文件、策略 SAST、ruff/mypy/bandit（changed-lines 过滤）、web tsc/oxlint、测试文件必须同应用改动且含 `AC-` 引用、pytest/vitest；失败 exit 2 打回 |
| SessionStart | `session-start.sh` | 提示缺失工具链（`uv sync` / `npm install`） |
| 手动 `/quality-gate` | `harness_gate.py full` | 同 Stop 门禁强制全量运行 |
| 手动 `/security-scan` | `harness_gate.py security` | secrets + bandit + 自定义策略 + SCA（`npm audit --omit=dev --audit-level=high`；`pip-audit --local --skip-editable`） |

设计取舍：
- 历史遗留 lint/mypy/bandit 告警较多 → 门禁按 **git diff 改动行** 过滤，只拦截本次新增/修改行的问题（未改动历史代码不被误伤）。
- SCA 的 `pip-audit` 较慢（可达 1 分钟+）→ 放在 `/security-scan` 手动/CI 流程阻断执行；依赖清单变更时 PostToolUse 仅给提示（npm audit 秒级，留在编辑期阻断）。
- `Stop` 读取 `stop_hook_active` 防止无限循环：首轮失败打回修复，后续不重复死循环。

## 4. 工具链

- Python 子应用（runtime/server）：`uv sync` 安装 dev 组：`pytest` / `pytest-asyncio` / `ruff` / `mypy` / `bandit` / `pip-audit`。
- Web：`npm install` 安装 `vitest` / `jsdom` / `@testing-library/react` / `@testing-library/jest-dom`；`npm test` = `vitest run`（配置 `vitest.config.ts`、`src/test/setup.ts`）。
- 规则对 Claude 只是上下文，**hooks 才是硬拦截**；hooks 在 `.claude/settings.json` 中通过 `${CLAUDE_PROJECT_DIR}` 引用脚本，重启 Claude Code 会话后生效。
