"""证据融合 hook（B 类：EngineHooks 官方扩展点，docs/specs/evidence-fusion.md 阶段1）。

在 ``on_generating_messages`` 链中于 retrieval hook 之后执行：
收集本轮可融合的 tool_events（tavily_search / invoke_skill / RAGFlow retriever）→
归一化 → 去重/相关性过滤 → 紧凑统一证据块替换原事件 → Langfuse span/日志。

失败安全：解析/打分/注入异常时保留原始 tool_events，不阻断对话；enabled=false no-op。
"""

from __future__ import annotations

import json
import time
from typing import Any

import structlog
from opentelemetry import trace
from parlant.core.engines.alpha.engine_context import EngineContext
from parlant.core.engines.alpha.hooks import EngineHookResult
from parlant.core.tools import ToolId, ToolResult

from app.services import get_runtime
from app.services.evidence_fusion import (
    build_fusion_block,
    rerank_and_filter,
    resolve_effective_config,
)
from app.services.evidence_normalize import (
    EvidenceItem,
    NormalizeResult,
    normalize_retriever,
    normalize_skill,
    normalize_tavily,
)

logger = structlog.get_logger()


def _event_calls(event: Any) -> list[dict[str, Any]]:
    data = getattr(event, "data", None)
    if not isinstance(data, dict):
        return []
    calls = data.get("tool_calls")
    if not isinstance(calls, list):
        return []
    return [c for c in calls if isinstance(c, dict)]


def _classify_event(event: Any) -> tuple[str, str, Any, Any] | None:
    """返回 (kind, label, result_data, metadata) 若事件属于可融合来源；否则 None。"""
    for call in _event_calls(event):
        tool_id = str(call.get("tool_id") or "")
        tool_name = tool_id.split(":", 1)[1] if ":" in tool_id else tool_id
        raw_result = call.get("result")
        if not isinstance(raw_result, dict):
            continue
        result: dict[str, Any] = raw_result
        data = result.get("data")
        raw_metadata = result.get("metadata")
        metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
        rid = str(metadata.get("retriever_id") or "")
        if rid:
            return ("retriever", tool_name or rid, data, metadata)
        if tool_name in ("tavily_search", "invoke_skill"):
            return (tool_name, tool_name, data, metadata)
    return None


def _normalize_event(
    kind: str, label: str, data: Any, config_max_items: int
) -> tuple[NormalizeResult | None, bool]:
    """归一化单个事件；返回 (NormalizeResult|None, eligible)。None 表示失败事件应原样保留。"""
    if kind == "tavily_search":
        if isinstance(data, dict) and data.get("error"):
            return None, False
        return normalize_tavily(data, source="tavily_search"), True
    if kind == "retriever":
        return normalize_retriever(data, title=label, source=f"retriever:{label}"), True
    if kind == "invoke_skill":
        if not isinstance(data, dict):
            return None, False
        status = str(data.get("status") or "")
        if status in ("failed", "error") or (data.get("error") and status != "ok"):
            return None, False
        res = normalize_skill(data, max_items=config_max_items)
        if res.parse_mode == "skipped":
            return None, False
        return res, True
    return None, False


def _last_query(context: EngineContext) -> str:
    try:
        message = context.interaction.last_customer_message
        return ((message.content if message else "") or "").strip()
    except Exception:  # noqa: BLE001 - 上下文缺字段时不阻断
        return ""


async def on_generating_messages(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    try:
        agent_id = str(context.agent.id)
        definition = get_runtime().registry.definition(agent_id)
        config = resolve_effective_config(definition)
        if not config.enabled:
            return EngineHookResult.CALL_NEXT

        events = list(getattr(context.state, "tool_events", []) or [])
        eligible: list[tuple[int, str, str, NormalizeResult]] = []
        for idx, event in enumerate(events):
            classified = _classify_event(event)
            if not classified:
                continue
            kind, label, data, metadata = classified
            if kind == "retriever":
                rid = str(metadata.get("retriever_id") or "")
                res = normalize_retriever(data, retriever_id=rid, title=label, source=f"retriever:{label}")
                result: NormalizeResult | None = res
                ok = True
            else:
                result, ok = _normalize_event(kind, label, data, config.max_items)
            if not ok or result is None:
                continue
            eligible.append((idx, kind, label, result))

        if not eligible:
            return EngineHookResult.CALL_NEXT

        started = time.monotonic()
        tracer = trace.get_tracer("parlant-agent.evidence_fusion")
        with tracer.start_as_current_span("evidence_fusion") as span:
            span.set_attribute("langfuse.observation.type", "span")
            query = _last_query(context)
            all_items: list[EvidenceItem] = []
            parse_modes: list[str] = []
            warnings: list[str] = []
            input_truncated = False
            for _idx, _kind, _label, norm in eligible:
                all_items.extend(norm.items)
                if norm.parse_mode:
                    parse_modes.append(norm.parse_mode)
                warnings.extend(norm.warnings)
                input_truncated = input_truncated or norm.truncated

            span.set_attribute(
                "langfuse.observation.input",
                json.dumps(
                    {
                        "query": query,
                        "sources": [label for _i, _k, label, _r in eligible],
                        "candidates_count": len(all_items),
                    },
                    ensure_ascii=False,
                ),
            )
            fusion_result = await rerank_and_filter(
                all_items,
                query,
                config,
                parse_modes=parse_modes,
                input_truncated=input_truncated,
            )
            fusion_result.warnings = list(dict.fromkeys([*warnings, *fusion_result.warnings]))
            block = build_fusion_block(fusion_result, config)
            out_payload = {
                "status": fusion_result.status,
                "kept_count": len(fusion_result.items),
                "dropped_count": fusion_result.dropped_count,
                "candidates_count": fusion_result.candidates_count,
                "items": [
                    {
                        "source": it.source,
                        "title": it.title[:120],
                        "final_score": round(it.final_score, 4),
                        "sources": it.sources,
                    }
                    for it in fusion_result.items
                ],
                "directive": block.get("directive"),
            }
            span.set_attribute("langfuse.observation.output", json.dumps(out_payload, ensure_ascii=False))
            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            meta = {
                "status": fusion_result.status,
                "candidates": fusion_result.candidates_count,
                "kept": len(fusion_result.items),
                "dropped": fusion_result.dropped_count,
                "parse_modes": fusion_result.parse_modes,
                "degraded": fusion_result.degraded,
                "warnings": fusion_result.warnings,
                "elapsed_ms": elapsed_ms,
                "enabled": config.enabled,
                "min_final_score": config.min_final_score,
                "top_k": config.top_k,
            }
            span.set_attribute("langfuse.observation.metadata", json.dumps(meta, ensure_ascii=False))
            if fusion_result.status != "ok":
                span.set_attribute("langfuse.observation.level", "WARNING")

        # 替换：移除参与融合的原始事件，追加统一 evidence_fusion 事件（失败可恢复）
        original_events = list(events)
        try:
            fused_indices = {i for i, *_ in eligible}
            context.state.tool_events[:] = [
                e for i, e in enumerate(context.state.tool_events) if i not in fused_indices
            ]
            await context.add_tool_event(
                ToolId(service_name="built-in", tool_name="evidence_fusion"),
                {},
                ToolResult(data={"evidence_fusion": block}, control={"lifespan": "response"}),
            )
        except Exception as inject_exc:  # noqa: BLE001 - 注入失败恢复原始事件
            logger.warning(f"[parlant-agent] evidence_fusion 注入失败（恢复原始事件）：{inject_exc!r}")
            context.state.tool_events[:] = original_events
            return EngineHookResult.CALL_NEXT

        logger.info(
            f"[parlant-agent] evidence_fusion candidates={fusion_result.candidates_count} "
            f"kept={len(fusion_result.items)} dropped={fusion_result.dropped_count} "
            f"status={fusion_result.status} degraded={fusion_result.degraded} elapsed_ms={elapsed_ms}"
        )
    except Exception as err:  # noqa: BLE001 - 融合失败不阻断引擎
        logger.warning(f"[parlant-agent] evidence_fusion hook 异常（忽略，保留原始事件）：{err!r}")
    return EngineHookResult.CALL_NEXT
