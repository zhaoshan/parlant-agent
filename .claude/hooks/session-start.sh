#!/usr/bin/env bash
# SessionStart：提示 harness 工具链状态与规则入口
exec python3 "${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}/.claude/hooks/harness_gate.py" session-start
