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

from app.services import evidence_judge, get_runtime
from app.services.evidence_fusion import (
    build_fusion_block,
    rerank_and_filter,
    resolve_effective_config_async,
)
from app.services.evidence_normalize import (
    EvidenceItem,
    NormalizeResult,
    normalize_generic_tool,
    normalize_retriever,
    normalize_skill,
    normalize_tavily,
)
from app.utils.log_format import log_info, log_warning, trace_id_for_context

logger = structlog.get_logger()

# 非证据型内置工具（不参与证据融合）
_IGNORED_TOOL_NAMES = frozenset(
    {
        "journey_node_counter",
        "variable_update",
        "transfer_to_human",
        "evidence_fusion",
    }
)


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
        if tool_name in _IGNORED_TOOL_NAMES:
            return None
        # remote/其他自定义工具：通用结果归一化纳入融合
        return ("remote_tool", tool_name, data, metadata)
    return None


def _skip_reason(kind: str, data: Any) -> dict[str, Any]:
    """被跳过（不参与融合）的来源摘要（用于日志告警；不记录大段业务原文）。"""
    if not isinstance(data, dict):
        return {"reason": "non_dict"}
    status = str(data.get("status") or "")
    error_code = str(data.get("error_code") or "")
    error = str(data.get("error") or "")[:300]
    reason = status or ("tavily_error" if data.get("error") else "failed")
    out: dict[str, Any] = {"reason": reason}
    if error_code:
        out["error_code"] = error_code
    if error:
        out["error"] = error
    return out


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
    if kind == "remote_tool":
        if isinstance(data, dict) and data.get("error"):
            return None, False
        return normalize_generic_tool(
            data, source=f"tool:{label}", max_items=config_max_items
        ), True
    return None, False


def _last_query(context: EngineContext) -> str:
    try:
        message = context.interaction.last_customer_message
        return ((message.content if message else "") or "").strip()
    except Exception:  # noqa: BLE001 - 上下文缺字段时不阻断
        return ""


def _trace_id(context: EngineContext) -> str:
    return trace_id_for_context(context)


def _session_id(context: EngineContext) -> str:
    try:
        return str(getattr(getattr(context, "session", None), "id", "") or "")
    except Exception:  # noqa: BLE001 - 上下文缺字段时不阻断
        return ""


async def on_generating_messages(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    trace_id = _trace_id(context)
    session_id = _session_id(context)
    query = _last_query(context)
    started = time.monotonic()
    try:
        agent_id = str(context.agent.id)
        definition = get_runtime().registry.definition(agent_id)
        config = await resolve_effective_config_async(definition)
        if not config.enabled:
            log_info(
                logger,
                "evidence-fusion",
                f"skipped session_id={session_id} agent_id={agent_id} reason=disabled",
                trace_id=trace_id,
            )
            return EngineHookResult.CALL_NEXT

        events = list(getattr(context.state, "tool_events", []) or [])
        eligible: list[tuple[int, str, str, NormalizeResult]] = []
        normalized_summary: list[dict[str, Any]] = []
        skipped_summary: list[dict[str, Any]] = []
        for idx, event in enumerate(events):
            classified = _classify_event(event)
            if not classified:
                continue
            kind, label, data, metadata = classified
            log_source = label
            if kind == "invoke_skill" and isinstance(data, dict) and data.get("skill"):
                log_source = f"skill:{data['skill']}"
            elif kind == "remote_tool":
                log_source = f"tool:{label}"
            if kind == "retriever":
                rid = str(metadata.get("retriever_id") or "")
                res = normalize_retriever(data, retriever_id=rid, title=label, source=f"retriever:{label}")
                result: NormalizeResult | None = res
                ok = True
            else:
                result, ok = _normalize_event(kind, label, data, config.max_items)
            if not ok or result is None:
                skipped_summary.append(
                    {"source": log_source, "kind": kind, **_skip_reason(kind, data)}
                )
                continue
            eligible.append((idx, kind, label, result))
            summary = {
                "source": log_source,
                "kind": kind,
                "parse_mode": result.parse_mode,
                "items": len(result.items),
                "rejected": result.rejected_count,
                "truncated": result.truncated,
                "warnings": result.warnings,
            }
            normalized_summary.append(summary)
            log_info(
                logger,
                "evidence-fusion",
                f"source_normalized session_id={session_id} agent_id={agent_id} source={log_source} "
                f"kind={kind} parse_mode={result.parse_mode} items={len(result.items)} "
                f"rejected={result.rejected_count} truncated={result.truncated} "
                f"warnings={result.warnings}",
                trace_id=trace_id,
            )
            if result.warnings or result.rejected_count > 0:
                log_warning(
                    logger,
                    "evidence-fusion",
                    f"normalize_degraded session_id={session_id} agent_id={agent_id} source={log_source} "
                    f"kind={kind} parse_mode={result.parse_mode} items={len(result.items)} "
                    f"rejected={result.rejected_count} truncated={result.truncated} "
                    f"warnings={result.warnings}",
                    trace_id=trace_id,
                )

        if skipped_summary:
            log_warning(
                logger,
                "evidence-fusion",
                f"skipped_events session_id={session_id} agent_id={agent_id} "
                f"events={json.dumps(skipped_summary, ensure_ascii=False)}",
                trace_id=trace_id,
            )

        if not eligible:
            log_info(
                logger,
                "evidence-fusion",
                f"skipped session_id={session_id} agent_id={agent_id} "
                f"reason=no_eligible_events events={len(events)} skipped={len(skipped_summary)}",
                trace_id=trace_id,
            )
            return EngineHookResult.CALL_NEXT

        normalized_count = sum(len(r.items) for _i, _k, _l, r in eligible)
        normalization_ms = round((time.monotonic() - started) * 1000, 2)
        log_info(
            logger,
            "evidence-fusion",
            f"normalized session_id={session_id} agent_id={agent_id} query={query[:120]!r} "
            f"events={len(events)} eligible_events={len(eligible)} "
            f"normalized_count={normalized_count} normalization_ms={normalization_ms} "
            f"sources={json.dumps(normalized_summary, ensure_ascii=False)}",
            trace_id=trace_id,
        )

        tracer = trace.get_tracer("parlant-agent.evidence_fusion")
        with tracer.start_as_current_span("evidence_fusion") as span:
            span.set_attribute("langfuse.observation.type", "span")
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
                        "normalized_count": normalized_count,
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
            rerank_kept = len(fusion_result.items)
            if config.use_llm_rerank and fusion_result.status == "ok" and rerank_kept >= 2:
                rerank_result = await evidence_judge.rerank_with_llm(
                    fusion_result.items, query, config
                )
                fusion_result.llm_rerank_called = rerank_result.called
                fusion_result.llm_rerank_ms = rerank_result.elapsed_ms
                fusion_result.llm_rerank_fallback = rerank_result.fallback_reason
                if rerank_result.scores:
                    for idx, item in enumerate(fusion_result.items, 1):
                        if idx in rerank_result.scores:
                            blended = 0.5 * item.final_score + 0.5 * rerank_result.scores[idx]
                            item.final_score = round(max(0.0, min(1.0, blended)), 6)
                    fusion_result.items.sort(key=lambda it: it.final_score, reverse=True)
                if rerank_result.fallback_reason:
                    log_warning(
                        logger,
                        "evidence-fusion",
                        f"llm_rerank_fallback session_id={session_id} agent_id={agent_id} "
                        f"reason={rerank_result.fallback_reason} "
                        f"elapsed_ms={rerank_result.elapsed_ms} "
                        f"rejected={rerank_result.rejected_count}",
                        trace_id=trace_id,
                    )
                else:
                    log_info(
                        logger,
                        "evidence-fusion",
                        f"llm_rerank session_id={session_id} agent_id={agent_id} "
                        f"called=True scored={len(rerank_result.scores)} "
                        f"rejected={rerank_result.rejected_count} "
                        f"elapsed_ms={rerank_result.elapsed_ms}",
                        trace_id=trace_id,
                    )
            if config.use_llm_judge and fusion_result.status == "ok" and rerank_kept >= 2:
                judge_result = await evidence_judge.judge_conflicts(
                    fusion_result.items, query, config
                )
                fusion_result.llm_judge_called = judge_result.called
                fusion_result.llm_judge_ms = judge_result.elapsed_ms
                fusion_result.conflict_rejected = judge_result.rejected_count
                fusion_result.llm_judge_fallback = judge_result.fallback_reason
                fusion_result.conflicts = judge_result.conflicts
                if judge_result.conflicts:
                    fusion_result.status = "conflict"
                if judge_result.fallback_reason:
                    log_warning(
                        logger,
                        "evidence-fusion",
                        f"llm_judge_fallback session_id={session_id} agent_id={agent_id} "
                        f"reason={judge_result.fallback_reason} "
                        f"elapsed_ms={judge_result.elapsed_ms} "
                        f"rejected={judge_result.rejected_count}",
                        trace_id=trace_id,
                    )
                else:
                    log_info(
                        logger,
                        "evidence-fusion",
                        f"llm_judge session_id={session_id} agent_id={agent_id} "
                        f"called=True conflicts={len(judge_result.conflicts)} "
                        f"rejected={judge_result.rejected_count} "
                        f"elapsed_ms={judge_result.elapsed_ms}",
                        trace_id=trace_id,
                    )
            log_info(
                logger,
                "evidence-fusion",
                f"dedupe_removed count={len(fusion_result.dedupe_removed)} "
                f"items={json.dumps(fusion_result.dedupe_removed, ensure_ascii=False)}",
                trace_id=trace_id,
            )
            log_info(
                logger,
                "evidence-fusion",
                f"dedupe_kept count={len(fusion_result.dedupe_kept)} "
                f"items={json.dumps(fusion_result.dedupe_kept, ensure_ascii=False)}",
                trace_id=trace_id,
            )
            log_info(
                logger,
                "evidence-fusion",
                f"rerank deduped={fusion_result.deduped_count} "
                f"threshold_passed={fusion_result.passed_count} rerank_kept={rerank_kept} "
                f"dropped_threshold={fusion_result.dropped_threshold_count} "
                f"dropped_topk={fusion_result.dropped_topk_count} dropped={fusion_result.dropped_count} "
                f"dedupe_ms={fusion_result.dedupe_ms} embedding_ms={fusion_result.embedding_ms} "
                f"scoring_ms={fusion_result.scoring_ms} "
                f"status={fusion_result.status} degraded={fusion_result.degraded} "
                f"parse_modes={fusion_result.parse_modes} warnings={fusion_result.warnings}",
                trace_id=trace_id,
            )
            block_t0 = time.monotonic()
            block = build_fusion_block(fusion_result, config)
            block_json = json.dumps(block, ensure_ascii=False, separators=(",", ":"))
            injected_items = len(block.get("items") or []) if isinstance(block.get("items"), list) else 0
            injection_truncated = bool(block.get("truncated")) or (
                block.get("status") == "low_confidence"
                and block.get("reason") == "prompt_budget_exhausted"
            )
            injected_chars = len(block_json)
            block_ms = round((time.monotonic() - block_t0) * 1000, 2)
            out_payload = {
                "status": fusion_result.status,
                "conflict_count": len(fusion_result.conflicts),
                "kept_count": rerank_kept,
                "dropped_count": fusion_result.dropped_count,
                "candidates_count": fusion_result.candidates_count,
                "injected_items": injected_items,
                "injection_truncated": injection_truncated,
                "injection_chars": injected_chars,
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
                "normalized_count": normalized_count,
                "candidates": fusion_result.candidates_count,
                "deduped": fusion_result.deduped_count,
                "threshold_passed": fusion_result.passed_count,
                "kept": rerank_kept,
                "dropped": fusion_result.dropped_count,
                "dropped_threshold": fusion_result.dropped_threshold_count,
                "dropped_topk": fusion_result.dropped_topk_count,
                "injected_items": injected_items,
                "injected_chars": injected_chars,
                "injection_truncated": injection_truncated,
                "conflicts": len(fusion_result.conflicts),
                "conflict_rejected": fusion_result.conflict_rejected,
                "llm_judge_called": fusion_result.llm_judge_called,
                "llm_judge_ms": fusion_result.llm_judge_ms,
                "llm_judge_fallback": fusion_result.llm_judge_fallback,
                "llm_rerank_called": fusion_result.llm_rerank_called,
                "llm_rerank_ms": fusion_result.llm_rerank_ms,
                "llm_rerank_fallback": fusion_result.llm_rerank_fallback,
                "parse_modes": fusion_result.parse_modes,
                "degraded": fusion_result.degraded,
                "warnings": fusion_result.warnings,
                "elapsed_ms": elapsed_ms,
                "normalization_ms": normalization_ms,
                "dedupe_ms": fusion_result.dedupe_ms,
                "embedding_ms": fusion_result.embedding_ms,
                "scoring_ms": fusion_result.scoring_ms,
                "block_ms": block_ms,
                "enabled": config.enabled,
                "min_final_score": config.min_final_score,
                "top_k": config.top_k,
            }
            span.set_attribute("langfuse.observation.metadata", json.dumps(meta, ensure_ascii=False))
            if fusion_result.status != "ok":
                span.set_attribute("langfuse.observation.level", "WARNING")

        # 替换：移除参与融合的原始事件，追加统一 evidence_fusion 事件（失败可恢复）
        original_events = list(events)
        fused_indices = {i for i, *_ in eligible}
        inject_t0 = time.monotonic()
        try:
            context.state.tool_events[:] = [
                e for i, e in enumerate(context.state.tool_events) if i not in fused_indices
            ]
            await context.add_tool_event(
                ToolId(service_name="built-in", tool_name="evidence_fusion"),
                {},
                ToolResult(data={"evidence_fusion": block}, control={"lifespan": "response"}),
            )
        except Exception as inject_exc:  # noqa: BLE001 - 注入失败恢复原始事件
            log_warning(
                logger,
                "evidence-fusion",
                f"inject_failed session_id={session_id} agent_id={agent_id} "
                f"inject_ms={round((time.monotonic() - inject_t0) * 1000, 2)} error={inject_exc!r}",
                trace_id=trace_id,
            )
            context.state.tool_events[:] = original_events
            return EngineHookResult.CALL_NEXT

        inject_ms = round((time.monotonic() - inject_t0) * 1000, 2)
        total_elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        log_info(
            logger,
            "evidence-fusion",
            f"injected session_id={session_id} agent_id={agent_id} status={fusion_result.status} "
            f"normalized={normalized_count} deduped={fusion_result.deduped_count} "
            f"threshold_passed={fusion_result.passed_count} rerank_kept={rerank_kept} "
            f"dropped={fusion_result.dropped_count} injected_items={injected_items} "
            f"injection_truncated={injection_truncated} injection_chars={injected_chars} "
            f"replaced_events={len(fused_indices)} degraded={fusion_result.degraded} "
            f"normalization_ms={normalization_ms} dedupe_ms={fusion_result.dedupe_ms} "
            f"embedding_ms={fusion_result.embedding_ms} scoring_ms={fusion_result.scoring_ms} "
            f"block_ms={block_ms} inject_ms={inject_ms} elapsed_ms={elapsed_ms} "
            f"total_elapsed_ms={total_elapsed_ms} "
            f"conflicts={len(fusion_result.conflicts)} "
            f"conflict_rejected={fusion_result.conflict_rejected} "
            f"llm_judge_called={fusion_result.llm_judge_called} "
            f"llm_judge_ms={fusion_result.llm_judge_ms} "
            f"llm_judge_fallback={fusion_result.llm_judge_fallback} "
            f"llm_rerank_called={fusion_result.llm_rerank_called} "
            f"llm_rerank_ms={fusion_result.llm_rerank_ms} "
            f"llm_rerank_fallback={fusion_result.llm_rerank_fallback} "
            f"parse_modes={fusion_result.parse_modes} "
            f"warnings={fusion_result.warnings}",
            trace_id=trace_id,
        )
    except Exception as err:  # noqa: BLE001 - 融合失败不阻断引擎
        log_warning(
            logger,
            "evidence-fusion",
            f"error session_id={session_id} error={err!r}（忽略，保留原始事件）",
            trace_id=trace_id,
        )
    return EngineHookResult.CALL_NEXT
