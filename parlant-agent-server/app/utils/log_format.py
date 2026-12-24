"""统一日志格式化（server / BFF）。

统一输出形态：

    2026-12-24 10:08:24 [info    ] [business] [trace_id] {message}

- main.py 的 ``logging.basicConfig`` 使用 ``UnifiedLogFormatter`` 统一时间戳/级别（小写）/logger 名；
- 业务日志通过 ``log_info/log_warning/...`` 在消息前补 ``[business] [trace_id]``；
- trace_id 优先取请求链路 trace；无 trace_id 时按规则使用 request_id/session_id/agent_id；
- 禁止在日志里输出密钥/PII 或工具/模型完整原文（详情需截断，如 content_preview ≤50 字符）。
"""

from __future__ import annotations

import logging
from typing import Any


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


class UnifiedLogFormatter(logging.Formatter):
    """统一时间戳 + 小写定宽级别（例：`2026-12-24 10:08:24 [info    ] [name] msg`）。"""

    def format(self, record: logging.LogRecord) -> str:
        original = record.levelname
        record.levelname = original.lower()
        try:
            return super().format(record)
        finally:
            record.levelname = original
