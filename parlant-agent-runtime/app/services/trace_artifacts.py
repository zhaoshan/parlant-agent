"""链路观测原始结果 artifact 上传（runtime → server internal 端点 → MinIO）。

- Langfuse span 只保留有界预览 + `output_chars`/`output_sha256`/`raw_ref`；
- 完整 payload 通过 server `POST /api/internal/artifacts` 上架（MySQL 元数据 + MinIO 对象）；
- 上传失败/超时/服务不可用只记 WARNING，不阻断工具/检索/对话（返回值 None）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any

import httpx
import structlog

from app.config import get_settings
from app.utils.log_format import log_warning

logger = structlog.get_logger()

# 后台 artifact 上传任务（保持引用防 GC；完成后自动移除）
_pending_tasks: set[asyncio.Task[Any]] = set()


def new_artifact_id() -> str:
    return f"art_{uuid.uuid4().hex[:12]}"


def artifact_raw_ref(trace_id: str, artifact_id: str) -> str:
    return f"/api/traces/{trace_id}/artifacts/{artifact_id}"


def serialize_payload(payload: Any) -> str:
    """稳定 JSON 序列化（摘要/预览/artifact 同口径）。"""
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:  # noqa: BLE001 - 极端不可序列化回退 str
        return str(payload)


def payload_stats(payload: Any) -> tuple[int, str]:
    """返回 (字符数, sha256)。"""
    text = serialize_payload(payload)
    return len(text), hashlib.sha256(text.encode("utf-8")).hexdigest()


async def store_artifact(
    payload: Any,
    *,
    kind: str,
    name: str,
    trace_id: str,
    session_id: str = "",
    agent_id: str = "",
    span_id: str = "",
    artifact_id: str | None = None,
) -> dict[str, Any] | None:
    """上架完整 payload；失败返回 None 并记录 WARNING（带 trace_id），绝不抛出。"""
    settings = get_settings()
    if not settings.trace_artifact_enabled:
        return None
    trace_id = (trace_id or "").strip()
    if not trace_id:
        return None
    url = f"{settings.server_base_url}/api/internal/artifacts"
    headers: dict[str, str] = {}
    if settings.internal_token:
        headers["X-Internal-Token"] = settings.internal_token
    body = {
        "trace_id": trace_id,
        "kind": kind,
        "name": name,
        "payload": payload,
        "session_id": session_id or None,
        "agent_id": agent_id or None,
        "span_id": span_id or None,
    }
    if artifact_id:
        body["artifact_id"] = artifact_id
    try:
        async with httpx.AsyncClient(
            timeout=settings.trace_artifact_timeout_seconds, trust_env=False
        ) as client:
            resp = await client.post(url, json=body, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        return data if isinstance(data, dict) else None
    except Exception as exc:  # noqa: BLE001 - artifact 失败不得阻断主链路
        log_warning(
            logger,
            "trace-artifacts",
            f"上传失败 kind={kind} name={name} error={type(exc).__name__}: {exc}",
            trace_id=trace_id,
        )
        return None


def dispatch_artifact(
    payload: Any,
    *,
    kind: str,
    name: str,
    trace_id: str,
    session_id: str = "",
    agent_id: str = "",
    span_id: str = "",
) -> dict[str, Any] | None:
    """非阻塞上架：立即返回确定性 artifact_id/raw_ref，HTTP 上传在后台任务执行。

    - 不在工具/检索关键路径等待远程 MinIO 上传（避免每工具 1~3s 延迟）；
    - 后台失败由 store_artifact 记录带 trace_id 的 WARNING，不抛出；
    - 关闭开关或无 trace_id 时返回 None（span metadata 标 artifact_captured=false）。
    """
    try:
        settings = get_settings()
    except Exception:  # noqa: BLE001 - 配置异常降级
        return None
    trace_id = (trace_id or "").strip()
    if not settings.trace_artifact_enabled or not trace_id:
        return None
    aid = new_artifact_id()
    task = asyncio.create_task(
        store_artifact(
            payload,
            kind=kind,
            name=name,
            trace_id=trace_id,
            session_id=session_id,
            agent_id=agent_id,
            span_id=span_id,
            artifact_id=aid,
        ),
        name=f"trace-artifact-{kind}-{name[:40]}",
    )
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)
    return {"artifact_id": aid, "raw_ref": artifact_raw_ref(trace_id, aid)}
