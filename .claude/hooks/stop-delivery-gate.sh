#!/usr/bin/env bash
# Stop 交付门禁：changed-lines lint/类型/SAST/策略/AC 测试约束/测试执行
exec python3 "${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}/.claude/hooks/harness_gate.py" stop
