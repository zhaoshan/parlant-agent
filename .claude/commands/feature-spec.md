---
description: 为新功能/缺陷修复编写 EARS 验收标准（AC）与测试映射，写入 docs/specs
argument-hint: <feature-name> [需求描述]
---
按 `.claude/rules/testing.md` 为本次需求编写规格，**先不改业务代码**：

1. 阅读 `.claude/rules/testing.md` 与相关子应用的 `.claude/rules/architecture-*.md`、`engineering-standards.md`。
2. 在 `docs/specs/$1.md`（无参数则按需求命名）输出：
   - 背景与范围（in/out of scope）
   - **验收标准表**：每条 `AC-<模块>-<序号>`，使用 EARS 句式（WHEN/IF/WHILE/WHERE/THE SYSTEM SHALL），必须可判定
   - 每条 AC 对应的测试文件/用例名（预留）与验证方式
   - 边界条件、错误处理、并发/多副本、安全、兼容性、可观测性检查点
3. 自查：每条 AC 是否都能写出可执行测试？检查是否有“功能正常”这类模糊描述，发现则改写。
4. 输出文件内容摘要，等待确认后再进入实现。
