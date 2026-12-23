"""工具结果回传上限配置（Parlant 插件工具客户端 payload 限制）。

背景：`parlant/core/services/tools/plugins.py` 在模块 import 时读取
``TOOL_RESULT_MAX_PAYLOAD_KB = int(os.environ.get("PARLANT_TOOL_RESULT_MAX_PAYLOAD_KB", 16))``，
默认仅 16KB。runtime 的 `invoke_skill` 允许技能输出 JSON 最大 256KB（见 server
`MAX_JSON_OUTPUT_CHARS`），大结果经本机 8818 端口回传时超过 16KB 会被客户端直接
拒绝（``ToolResultError: Response exceeds 16KB limit``），表现为模型看到 `Tool call error`。

注意：runtime `app/main.py` 先 `import parlant.sdk` 再 `get_settings()`（load_dotenv），
因此 plugins 模块 import 时拿不到 `.env` 里的 `PARLANT_TOOL_RESULT_MAX_PAYLOAD_KB`。本 patch
在 `install_runtime_patches()`（p.Server 装配前、get_settings 之后）把配置值写回模块常量，
使运行时真正生效；默认 512KB 覆盖 256KB 技能 JSON 上限。

上游若支持工具结果大小配置或改为流式分块，可删除本 patch。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import structlog

from app.patches.patch_guard import assert_anchor

logger = structlog.get_logger()

DEFAULT_TOOL_RESULT_MAX_PAYLOAD_KB = 512
_PATCHED = False


def resolve_payload_limit_kb(value: Any = None, *, env: Mapping[str, str] | None = None) -> int:
    """解析工具结果回传上限（KB）：显式参数 > 环境变量 > 默认 512；非法值回退默认。"""
    if value is None:
        value = (env if env is not None else os.environ).get("PARLANT_TOOL_RESULT_MAX_PAYLOAD_KB")
    if value is None or str(value).strip() == "":
        return DEFAULT_TOOL_RESULT_MAX_PAYLOAD_KB
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        logger.warning(f"[tool-payload-limit] 非法上限 {value!r}，回退默认 {DEFAULT_TOOL_RESULT_MAX_PAYLOAD_KB}KB")
        return DEFAULT_TOOL_RESULT_MAX_PAYLOAD_KB
    if parsed <= 0:
        logger.warning(f"[tool-payload-limit] 上限必须为正数（收到 {parsed}），回退默认 {DEFAULT_TOOL_RESULT_MAX_PAYLOAD_KB}KB")
        return DEFAULT_TOOL_RESULT_MAX_PAYLOAD_KB
    return parsed


def install_tool_payload_limit(max_payload_kb: int | None = None) -> int:
    """幂等安装：在 p.Server 装配前把 payload 上限写入 Parlant plugins 模块常量。"""
    global _PATCHED
    from parlant.core.services.tools import plugins

    assert_anchor(
        plugins,
        "TOOL_RESULT_MAX_PAYLOAD_KB",
        patch="tool-payload-limit",
        hint="上游若已改为可配置/流式分块，请删除本 patch 并同步配置。",
    )
    resolved = resolve_payload_limit_kb(max_payload_kb)
    current = getattr(plugins, "TOOL_RESULT_MAX_PAYLOAD_KB", None)
    plugins.TOOL_RESULT_MAX_PAYLOAD_KB = resolved
    if not _PATCHED and current != resolved:
        logger.info(
            f"[tool-payload-limit] 工具结果回传上限 {current}KB -> {resolved}KB"
            f"（适配技能 JSON 256KB 输出；配置项 PARLANT_TOOL_RESULT_MAX_PAYLOAD_KB）"
        )
    _PATCHED = True
    return resolved
