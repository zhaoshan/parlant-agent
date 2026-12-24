"""runtime 统一日志格式验收测试（docs/specs/evidence-fusion.md AC-EVID-21）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.utils.log_format import (
    current_trace_id,
    format_log_message,
    log_info,
    log_warning,
    trace_id_for_context,
)


class _Logger:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def info(self, msg: str) -> None:
        self.calls.append(("info", msg))

    def warning(self, msg: str) -> None:
        self.calls.append(("warning", msg))

    def debug(self, msg: str) -> None:
        self.calls.append(("debug", msg))

    def error(self, msg: str) -> None:
        self.calls.append(("error", msg))


def test_format_log_message_business_and_trace__AC_EVID_21() -> None:
    assert format_log_message("builtin-tools", "invoke_skill: ok", "trace-abc") == (
        "[builtin-tools] [trace-abc] invoke_skill: ok"
    )
    assert format_log_message("evidence-fusion", "normalized", "") == "[evidence-fusion] normalized"


def test_log_helpers_emit_unified_prefix__AC_EVID_21() -> None:
    logger = _Logger()
    log_info(logger, "builtin-tools", "hello", trace_id="t1")
    log_warning(logger, "retriever:rtr_1", "empty")
    assert logger.calls == [
        ("info", "[builtin-tools] [t1] hello"),
        ("warning", "[retriever:rtr_1] empty"),
    ]


def test_trace_id_helpers__AC_EVID_21() -> None:
    ctx: Any = SimpleNamespace(tracer=SimpleNamespace(trace_id="ctx-trace"))
    assert trace_id_for_context(ctx) == "ctx-trace"
    assert trace_id_for_context(SimpleNamespace(tracer=SimpleNamespace(trace_id=""))) == current_trace_id()
    # 无有效 span 时返回空串（不抛异常）
    assert isinstance(current_trace_id(), str)
