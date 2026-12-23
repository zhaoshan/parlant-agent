---
description: 运行完整交付门禁（lint/类型检查/SAST/策略/AC 测试约束/测试）并汇总修复项
allowed-tools: Bash, Read, Edit, Write
---
运行项目全量工程门禁并汇总：

!`cd ${CLAUDE_PROJECT_DIR} && python3 .claude/hooks/harness_gate.py full`

对输出中每个失败项：定位文件与规则（对照 `.claude/rules/`），修复实现/测试，然后重新运行门禁直到通过。不要通过删除测试或放宽规则来绕过；如确认为规则误报，说明原因并给出规则修订建议。
