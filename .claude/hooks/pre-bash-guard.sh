#!/usr/bin/env bash
# PreToolUse(Bash) 危险命令拦截
exec python3 "${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}/.claude/hooks/harness_gate.py" pre-bash
