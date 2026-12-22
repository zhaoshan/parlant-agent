"""工具调用观测：给每次 tool 调用加 Langfuse observation（type=tool，input=参数，output=结果）。

引擎自带的 ``tool_caller`` span 没有 input/output（parlant 未记录），工具结果此前只出现在
之后 message_generation 的 ``gen_ai.chat`` prompt 的 STAGED EVENTS 文本里——langfuse 链路树
里没有独立的工具调用节点（看不到参数/结果/耗时）。这里 monkey-patch ``ToolCaller._run_tool``，
用 OpenTelemetry span 包住实际执行（parent = 当前 tool_caller span）：

- span 名 ``tool:<tool_name>``，``langfuse.observation.type=tool``
- input = tool_call.arguments；output = result.data
- 覆盖全部工具（builtin 与 remote 均经 ``ToolCaller._run_tool``）

须在 p.Server 装配前幂等安装（入口 ``app.main.install_runtime_patches``）。
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from opentelemetry import trace

logger = structlog.get_logger()

_PATCHED = False
_orig_run_tool: Any = None

_MAX_DUMP_CHARS = 8000


def _dump(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    return text if len(text) <= _MAX_DUMP_CHARS else text[:_MAX_DUMP_CHARS] + "…(truncated)"


async def _patched_run_tool(self: Any, context: Any, tool_call: Any, tool_id: Any) -> Any:
    tool_id_str = str(getattr(tool_call, "tool_id", None) or tool_id)
    name = tool_id_str.split(":", 1)[-1]  # "built-in:tavily_search" → "tavily_search"
    tracer = trace.get_tracer("parlant-agent.tools")
    with tracer.start_as_current_span(f"tool:{name}") as span:
        span.set_attribute("langfuse.observation.type", "tool")
        span.set_attribute("langfuse.observation.metadata.tool_id", tool_id_str)
        span.set_attribute(
            "langfuse.observation.input",
            _dump(getattr(tool_call, "arguments", {}) or {}),
        )
        try:
            result = await _orig_run_tool(self, context, tool_call, tool_id)
        except Exception as exc:
            span.set_attribute("langfuse.observation.level", "ERROR")
            span.set_attribute("langfuse.observation.status_message", f"{type(exc).__name__}: {exc}")
            raise
        data = None
        try:
            data = (result.result or {}).get("data")
        except Exception:  # noqa: BLE001
            data = None
        span.set_attribute("langfuse.observation.output", _dump(data))
        if isinstance(data, dict) and data.get("error"):
            span.set_attribute("langfuse.observation.level", "WARNING")
            span.set_attribute("langfuse.observation.status_message", str(data.get("error"))[:300])
        return result


def install_tool_call_span() -> None:
    """幂等安装：替换 `ToolCaller._run_tool` 为带 Langfuse observation 的版本。"""
    global _PATCHED, _orig_run_tool
    if _PATCHED:
        return
    from parlant.core.engines.alpha.tool_calling.tool_caller import ToolCaller

    from app.patches.patch_guard import assert_anchor

    assert_anchor(
        ToolCaller,
        "_run_tool",
        patch="tool-call-span",
        hint="上游若已记录 tool span 的 input/output，可删除本 patch。",
    )
    _orig_run_tool = ToolCaller._run_tool
    ToolCaller._run_tool = _patched_run_tool
    _PATCHED = True
    logger.info("[tool-span] 已安装工具调用 Langfuse observation patch")