---
description: 对照 EARS 验收标准检查测试覆盖与交付规范（提交前自检）
allowed-tools: Bash, Read, Grep
---
对当前工作区变更做验收标准与工程规范审查：

!`cd ${CLAUDE_PROJECT_DIR} && git status --short && git diff --stat HEAD`

1. 找出本次变更对应的规格文档（`docs/specs/` 或设计文档的 `## 验收标准`），列出 `AC-*` 清单。
2. 检查每条 AC 是否至少有一个可执行测试引用其编号（`AC-xxx-01`），并确认测试覆盖主路径 + 边界 + 错误路径。
3. 对照 `.claude/rules/engineering-standards.md` 检查：边界条件、错误处理、多副本内存态、并发幂等、安全、兼容性、可观测性是否有落实（给出文件/行号证据或指出缺口）。
4. 对照对应子应用的 `architecture-*.md` 检查目录/分层/契约/禁止规则。
输出：通过项、阻塞项（需修复）、建议项；阻塞项未清零前不建议提交。
