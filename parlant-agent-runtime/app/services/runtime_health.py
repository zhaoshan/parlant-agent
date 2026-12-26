"""runtime 健康/就绪摘要（多 pod 前置，不暴露连接串/凭据）。"""

from __future__ import annotations

import os
from typing import Any


def effective_pod_id(settings: Any) -> str:
    return str(getattr(settings, "pod_id", "") or os.environ.get("HOSTNAME") or "unknown")


def build_health_payload(
    registry: Any,
    settings: Any,
    *,
    detailed: bool = False,
    eval_status: Any = None,
) -> dict[str, Any]:
    loaded = registry.loaded_info() if registry is not None and hasattr(registry, "loaded_info") else []
    payload: dict[str, Any] = {
        "status": "ok",
        "service": "parlant-agent-runtime",
        "pod_id": effective_pod_id(settings),
        "loaded_count": len(loaded),
    }
    if detailed:
        payload["loaded"] = loaded
        if eval_status is not None:
            payload["eval_summary"] = {
                item["agent_id"]: eval_status.get_status(item["agent_id"]).get("summary", {})
                for item in loaded
            }
    return payload
