"""server 统一日志格式验收测试（docs/specs/evidence-fusion.md AC-EVID-21）。"""

from __future__ import annotations

import logging
from typing import Any

from app.utils.log_format import (
    UnifiedLogFormatter,
    format_log_message,
    log_info,
    log_warning,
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


def test_format_log_message_and_helpers__AC_EVID_21() -> None:
    assert format_log_message("diagnosis", "started", "trace-1") == "[diagnosis] [trace-1] started"
    assert format_log_message("skills", "ok") == "[skills] ok"
    logger: Any = _Logger()
    log_info(logger, "skills", "invoke ok", trace_id="t1")
    log_warning(logger, "skills", "preflight warn")
    assert logger.calls == [("info", "[skills] [t1] invoke ok"), ("warning", "[skills] preflight warn")]


def test_unified_log_formatter_level_and_time__AC_EVID_21() -> None:
    formatter = UnifiedLogFormatter(
        fmt="%(asctime)s [%(levelname)-8s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    record = logging.LogRecord(
        name="app.services.skills",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="[skills] [trace-1] invoke ok",
        args=(),
        exc_info=None,
    )
    line = formatter.format(record)
    assert "[info    ]" in line
    assert "[skills] [trace-1] invoke ok" in line
    assert record.levelname == "INFO"  # 不污染 record
