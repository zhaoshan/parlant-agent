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

from typing import Any

import structlog
from opentelemetry import trace

from app.services.trace_artifacts import dispatch_artifact, payload_stats, serialize_payload
from app.utils.log_format import current_trace_id

logger = structlog.get_logger()

_PATCHED = False
_orig_run_tool: Any = None

_DEFAULT_PREVIEW_CHARS = 8000


def _preview_limit() -> int:
    """工具 span 输出预览上限（TOOL_SPAN_PREVIEW_CHARS；默认 8000）。"""
    try:
        from app.config import get_settings

        return max(500, int(get_settings().tool_span_preview_chars))
    except Exception:  # noqa: BLE001 - 配置读取失败回退默认
        return _DEFAULT_PREVIEW_CHARS


def _dump(value: Any, max_chars: int | None = None) -> str:
    try:
        text = serialize_payload(value)
    except Exception:  # noqa: BLE001
        text = str(value)
    limit = max_chars if max_chars is not None else _preview_limit()
    return text if len(text) <= limit else text[:limit] + "…(truncated)"


def _tool_trace_id() -> str:
    tid = current_trace_id()
    if tid:
        return tid
    try:
        from parlant.core.engines.alpha.entity_context import EntityContext

        ctx = EntityContext.get()
        return str(getattr(getattr(ctx, "tracer", None), "trace_id", "") or "")
    except Exception:  # noqa: BLE001 - 无上下文时返回空
        return ""


def _span_id_of(span: Any) -> str:
    try:
        ctx = span.get_span_context()
        if ctx is not None and getattr(ctx, "is_valid", False):
            return f"{int(ctx.span_id):016x}"
    except Exception:  # noqa: BLE001
        return ""
    return ""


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
        full_text = serialize_payload(data)
        full_chars = len(full_text)
        _chars, full_sha = payload_stats(data)
        limit = _preview_limit()
        preview = full_text if full_chars <= limit else full_text[:limit] + "…(truncated)"
        preview_truncated = full_chars > limit
        span.set_attribute("langfuse.observation.output", preview)
        span.set_attribute("langfuse.observation.metadata.output_chars", str(full_chars))
        span.set_attribute("langfuse.observation.metadata.output_sha256", full_sha)
        span.set_attribute("langfuse.observation.metadata.output_truncated", str(preview_truncated).lower())
        trace_id = _tool_trace_id()
        session_id = str(getattr(context, "session_id", "") or "")
        agent_id = str(getattr(context, "agent_id", "") or "")
        artifact_meta: dict[str, Any] | None = None
        if data is not None:
            try:
                artifact_meta = dispatch_artifact(
                    data,
                    kind="tool",
                    name=name,
                    trace_id=trace_id,
                    session_id=session_id,
                    agent_id=agent_id,
                    span_id=_span_id_of(span),
                )
            except Exception:  # noqa: BLE001 - 二次兜底：artifact 绝不阻断工具返回
                artifact_meta = None
        if isinstance(artifact_meta, dict) and artifact_meta.get("raw_ref"):
            span.set_attribute(
                "langfuse.observation.metadata.raw_ref", str(artifact_meta["raw_ref"])
            )
            span.set_attribute(
                "langfuse.observation.metadata.artifact_id", str(artifact_meta.get("artifact_id") or "")
            )
            span.set_attribute("langfuse.observation.metadata.artifact_captured", "true")
        else:
            span.set_attribute("langfuse.observation.metadata.artifact_captured", "false")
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