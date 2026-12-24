"""统一日志格式化（runtime）。

规范输出形态（structlog 默认输出时间戳/级别，本模块补齐 [business] [trace_id] 前缀）：

    2026-12-24 10:08:24 [info     ] [builtin-tools] [b3ecf510...] invoke_skill: ...

- business：小写 kebab-case 或 `模块:子类型`（如 builtin-tools / retriever:rtr_xxx / evidence-fusion）
- trace_id：优先使用调用方传入的 context/trace id；缺失时尽量取当前 OpenTelemetry span；无则不输出
- 禁止把完整正文/密钥/PII 写进日志；详情字段需截断（如 content_preview ≤50 字符）
"""

from __future__ import annotations

from typing import Any

from opentelemetry import trace


def current_trace_id() -> str:
    """当前 OTel span 的 trace_id（32 位 hex）；无有效 span 返回空串。"""
    try:
        span = trace.get_current_span()
        ctx = span.get_span_context() if span is not None else None
        if ctx is not None and getattr(ctx, "is_valid", False):
            return f"{int(ctx.trace_id):032x}"
    except Exception:  # noqa: BLE001 - 取 trace_id 失败不阻断
        return ""
    return ""


def trace_id_for_context(context: Any) -> str:
    """优先从 EngineContext.tracer.trace_id 取，其次当前 OTel span。"""
    tid = ""
    try:
        tid = str(getattr(context.tracer, "trace_id", "") or "")
    except Exception:  # noqa: BLE001 - 上下文缺字段时回退
        tid = ""
    if tid:
        return tid
    return current_trace_id()


def format_log_message(business: str, message: str, trace_id: str = "") -> str:
    parts = [f"[{business}]"]
    if trace_id:
        parts.append(f"[{trace_id}]")
    parts.append(message)
    return " ".join(parts)


def log_info(logger: Any, business: str, message: str, *, trace_id: str = "") -> None:
    logger.info(format_log_message(business, message, trace_id))


def log_warning(logger: Any, business: str, message: str, *, trace_id: str = "") -> None:
    logger.warning(format_log_message(business, message, trace_id))


def log_debug(logger: Any, business: str, message: str, *, trace_id: str = "") -> None:
    logger.debug(format_log_message(business, message, trace_id))


def log_error(logger: Any, business: str, message: str, *, trace_id: str = "") -> None:
    logger.error(format_log_message(business, message, trace_id))
