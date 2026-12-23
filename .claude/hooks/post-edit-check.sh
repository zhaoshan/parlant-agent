#!/usr/bin/env bash
# PostToolUse(Edit|Write) 快速检查：语法/lint/类型/安全策略/依赖清单 SCA
exec python3 "${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}/.claude/hooks/harness_gate.py" post-edit
