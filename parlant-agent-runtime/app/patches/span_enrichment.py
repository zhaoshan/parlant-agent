"""Langfuse span 输入/输出补充（A 类 patch：包装 SDK 引擎方法，给已有 span 写 input/output）。

SDK 自己创建的容器型 span（preparation_iteration_N / guideline_matcher / tool_caller /
message_generation / response_analysis）默认不带 input/output，langfuse 链路里显示为空。
本 patch 包装这些方法（不改 SDK 源码），进入时取当前 span（引擎已用 ``tracer.span(...)``
打开它），在方法执行前后写入 ``langfuse.observation.input`` / ``langfuse.observation.output``：

- ``GuidelineMatcher.match_guidelines``   ← 被匹配指南列表/客户消息 → 命中指南（condition/action/score）
- ``GuidelineMatcher.analyze_response``   ← 待分析指南/本轮回复 → 各指南是否已应用
- ``ToolCaller.infer_tool_calls``         ← 工具候选（指南×工具） → 推断出的工具调用
- ``ToolCaller.execute_tool_calls``       → 工具执行结果（data/metadata）
- ``ToolEventGenerator.infer/execute/generate_events``（tool_caller span 两条路径）
- ``AlphaEngine._run_*preparation_iteration`` → 迭代结果（匹配/解析/已执行工具/resolution）
- ``AlphaEngine._generate_messages``      → 选中的指南/工具事件 → 生成的回复消息

process 根 span 的 input/output 由 EngineHooks（app/extensions/observability/hooks.py）补充。
注意：``relational_resolver.resolve`` 的 span 在 SDK 内缩进有误（with 只包住 cache 初始化即退出），
属于上游 bug，patch 层无法在其闭包内写属性——保持为空，解析结果已体现在 guideline_matcher
的 output 中。

锚点缺失会在启动时由 patch_guard 硬失败（parlant 升级后需同步）。
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from opentelemetry import trace

logger = structlog.get_logger()

_PATCHED = False
_MAX_CHARS = 8000
_MAX_ITEMS = 60


def _trunc(s: Any, n: int = 400) -> str:
    text = s if isinstance(s, str) else str(s)
    return text if len(text) <= n else text[:n] + "…"


def _dump(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    return text if len(text) <= _MAX_CHARS else text[:_MAX_CHARS] + "…(truncated)"


def _recording_span() -> Any:
    span = trace.get_current_span()
    return span if span is not None and span.is_recording() else None


def _set(span: Any, key: str, value: Any) -> None:
    if span is None:
        return
    try:
        span.set_attribute(key, _dump(value))
    except Exception:  # noqa: BLE001 - 观测失败不影响引擎
        pass


def _guideline_brief(g: Any) -> dict[str, Any]:
    content = getattr(g, "content", None)
    return {
        "id": str(getattr(g, "id", "")),
        "title": getattr(g, "title", None),
        "condition": _trunc(getattr(content, "condition", "") or "", 300),
        "action": _trunc(getattr(content, "action", "") or "", 300),
    }


def _match_brief(m: Any) -> dict[str, Any]:
    out = _guideline_brief(getattr(m, "guideline", None))
    out["score"] = getattr(m, "score", None)
    rationale = getattr(m, "rationale", None)
    if rationale:
        out["rationale"] = _trunc(rationale, 300)
    return out


def _customer_message(context: Any) -> str:
    try:
        msg = context.interaction.last_customer_message
        return (msg.content if msg else "") or ""
    except Exception:  # noqa: BLE001
        return ""


def _tool_id_str(tid: Any) -> str:
    try:
        return tid.to_string()  # type: ignore[no-any-return]
    except Exception:  # noqa: BLE001
        return str(tid)


def _messages_text(events: Any) -> str:
    outs: list[str] = []
    for e in events or []:
        try:
            if getattr(e.kind, "name", "") == "MESSAGE" and isinstance(e.data, dict):
                m = e.data.get("message")
                if m:
                    outs.append(str(m))
        except Exception:  # noqa: BLE001
            continue
    return "\n".join(outs)


def _iteration_result_brief(result: Any) -> dict[str, Any]:
    state = getattr(result, "state", None)
    resolution = getattr(result, "resolution", None)
    return {
        "resolution": getattr(resolution, "name", str(resolution)),
        "matched_guidelines": [
            _match_brief(m) for m in (getattr(state, "matched_guidelines", None) or [])[:_MAX_ITEMS]
        ],
        "resolved_guidelines": [
            _match_brief(m) for m in (getattr(state, "resolved_guidelines", None) or [])[:_MAX_ITEMS]
        ],
        "executed_tools": [_tool_id_str(t) for t in (getattr(state, "executed_tools", None) or [])],
    }


def install_span_enrichment() -> None:
    """幂等安装：包装引擎/匹配器/工具调用方法，给 SDK span 补充 input/output。"""
    global _PATCHED
    if _PATCHED:
        return

    from parlant.core.engines.alpha.engine import AlphaEngine
    from parlant.core.engines.alpha.guideline_matching.guideline_matcher import GuidelineMatcher
    from parlant.core.engines.alpha.tool_calling.tool_caller import ToolCaller
    from parlant.core.engines.alpha.tool_event_generator import ToolEventGenerator

    from app.patches.patch_guard import assert_anchor

    # ---------------- GuidelineMatcher.match_guidelines
    assert_anchor(GuidelineMatcher, "match_guidelines", patch="span-enrichment")
    _orig_match = GuidelineMatcher.match_guidelines

    async def _match_guidelines(self: Any, context: Any, active_journeys: Any, guidelines: Any) -> Any:
        span = _recording_span()
        if span is not None:
            set_input = {
                "customer_message": _trunc(_customer_message(context), 1000),
                "guidelines_count": len(guidelines or []),
                "guidelines": [_guideline_brief(g) for g in list(guidelines or [])[:_MAX_ITEMS]],
                "active_journeys": [str(getattr(j, "id", j)) for j in (active_journeys or [])],
            }
            _set(span, "langfuse.observation.input", set_input)
        result = await _orig_match(self, context, active_journeys, guidelines)
        if span is not None:
            _set(
                span,
                "langfuse.observation.output",
                {
                    "matched": [_match_brief(m) for m in (getattr(result, "matches", None) or [])[:_MAX_ITEMS]],
                    "batch_count": getattr(result, "batch_count", None),
                    "duration_ms": round(float(getattr(result, "total_duration", 0.0) or 0.0) * 1000),
                },
            )
        return result

    GuidelineMatcher.match_guidelines = _match_guidelines  # type: ignore[method-assign]

    # ---------------- GuidelineMatcher.analyze_response
    assert_anchor(GuidelineMatcher, "analyze_response", patch="span-enrichment")
    _orig_analyze = GuidelineMatcher.analyze_response

    async def _analyze_response(
        self: Any,
        agent: Any,
        session: Any,
        customer: Any,
        context_variables: Any,
        interaction_history: Any,
        terms: Any,
        staged_tool_events: Any,
        staged_message_events: Any,
        guideline_matches: Any,
    ) -> Any:
        span = _recording_span()
        if span is not None:
            _set(
                span,
                "langfuse.observation.input",
                {
                    "guideline_matches": [
                        _match_brief(m) for m in list(guideline_matches or [])[:_MAX_ITEMS]
                    ],
                    "staged_messages": _trunc(_messages_text(staged_message_events), 2000),
                },
            )
        result = await _orig_analyze(
            self,
            agent,
            session,
            customer,
            context_variables,
            interaction_history,
            terms,
            staged_tool_events,
            staged_message_events,
            guideline_matches,
        )
        if span is not None:
            analyzed = getattr(result, "analyzed_guidelines", None) or []
            _set(
                span,
                "langfuse.observation.output",
                {
                    "analyzed": [
                        {
                            "id": str(getattr(a.guideline, "id", "")),
                            "title": getattr(a.guideline, "title", None),
                            "is_previously_applied": bool(getattr(a, "is_previously_applied", False)),
                        }
                        for a in list(analyzed)[:_MAX_ITEMS]
                    ],
                    "batch_count": getattr(result, "batch_count", None),
                    "duration_ms": round(float(getattr(result, "total_duration", 0.0) or 0.0) * 1000),
                },
            )
        return result

    GuidelineMatcher.analyze_response = _analyze_response  # type: ignore[method-assign]

    # ---------------- ToolCaller.infer_tool_calls
    assert_anchor(ToolCaller, "infer_tool_calls", patch="span-enrichment")
    _orig_infer = ToolCaller.infer_tool_calls

    async def _infer_tool_calls(self: Any, context: Any) -> Any:
        span = _recording_span()
        if span is not None:
            candidates: list[dict[str, Any]] = []
            try:
                for match, tids in (context.tool_enabled_guideline_matches or {}).items():
                    for tid in tids:
                        candidates.append(
                            {"tool_id": _tool_id_str(tid), "guideline": _match_brief(match)}
                        )
            except Exception:  # noqa: BLE001
                pass
            _set(
                span,
                "langfuse.observation.input",
                {
                    "customer_message": _trunc(_customer_message(context), 1000),
                    "tool_candidates": candidates[:_MAX_ITEMS],
                },
            )
        result = await _orig_infer(self, context)
        if span is not None:
            calls = [
                {"tool_id": _tool_id_str(getattr(c, "tool_id", "")), "arguments": getattr(c, "arguments", {})}
                for batch in (getattr(result, "batches", None) or [])
                for c in batch
            ]
            _set(
                span,
                "langfuse.observation.output",
                {
                    "tool_calls": calls[:_MAX_ITEMS],
                    "batch_count": getattr(result, "batch_count", None),
                    "duration_ms": round(float(getattr(result, "total_duration", 0.0) or 0.0) * 1000),
                },
            )
        return result

    ToolCaller.infer_tool_calls = _infer_tool_calls  # type: ignore[method-assign]

    # ---------------- ToolCaller.execute_tool_calls
    assert_anchor(ToolCaller, "execute_tool_calls", patch="span-enrichment")
    _orig_execute = ToolCaller.execute_tool_calls

    async def _execute_tool_calls(self: Any, context: Any, tool_calls: Any) -> Any:
        span = _recording_span()
        results = await _orig_execute(self, context, tool_calls)
        if span is not None:
            out: list[dict[str, Any]] = []
            for r in results or []:
                tc = getattr(r, "tool_call", None)
                data = (getattr(r, "result", None) or {}).get("data")
                out.append(
                    {
                        "tool_id": _tool_id_str(getattr(tc, "tool_id", "")),
                        "arguments": getattr(tc, "arguments", {}),
                        "data": data,
                        "error": ((getattr(r, "result", None) or {}).get("metadata") or {}).get(
                            "error_details"
                        ),
                    }
                )
            _set(span, "langfuse.observation.output", {"tool_results": out[:_MAX_ITEMS]})
        return results

    ToolCaller.execute_tool_calls = _execute_tool_calls  # type: ignore[method-assign]

    # ---------------- ToolEventGenerator.infer_tool_calls（迭代 2 无工具候选时早退，当前 tool_caller span 也要有 input/output）
    assert_anchor(ToolEventGenerator, "infer_tool_calls", patch="span-enrichment")
    _orig_teg_infer = ToolEventGenerator.infer_tool_calls

    async def _teg_infer_tool_calls(self: Any, preexecution_state: Any, context: Any) -> Any:
        span = _recording_span()
        if span is not None:
            candidates: list[dict[str, Any]] = []
            try:
                for match, tids in (context.state.tool_enabled_guideline_matches or {}).items():
                    for tid in tids:
                        candidates.append(
                            {"tool_id": _tool_id_str(tid), "guideline": _match_brief(match)}
                        )
            except Exception:  # noqa: BLE001
                pass
            _set(
                span,
                "langfuse.observation.input",
                {
                    "customer_message": _trunc(_customer_message(context), 1000),
                    "tool_candidates": candidates[:_MAX_ITEMS],
                },
            )
        result = await _orig_teg_infer(self, preexecution_state, context)
        if span is not None:
            if result is None:
                _set(
                    span,
                    "langfuse.observation.output",
                    {"tool_calls": [], "note": "无工具候选（tool_enabled_guideline_matches 为空）"},
                )
            else:
                calls = [
                    {
                        "tool_id": _tool_id_str(getattr(c, "tool_id", "")),
                        "arguments": getattr(c, "arguments", {}),
                    }
                    for batch in (getattr(result, "batches", None) or [])
                    for c in batch
                ]
                _set(span, "langfuse.observation.output", {"tool_calls": calls[:_MAX_ITEMS]})
        return result

    ToolEventGenerator.infer_tool_calls = _teg_infer_tool_calls  # type: ignore[method-assign]

    # ---------------- ToolEventGenerator.generate_events（_call_tools 路径的 tool_caller 包装）
    assert_anchor(ToolEventGenerator, "generate_events", patch="span-enrichment")
    _orig_generate_events = ToolEventGenerator.generate_events

    async def _generate_events(self: Any, preexecution_state: Any, context: Any) -> Any:
        span = _recording_span()
        if span is not None:
            candidates: list[dict[str, Any]] = []
            try:
                for match, tids in (context.state.tool_enabled_guideline_matches or {}).items():
                    for tid in tids:
                        candidates.append(
                            {"tool_id": _tool_id_str(tid), "guideline": _match_brief(match)}
                        )
            except Exception:  # noqa: BLE001
                pass
            _set(
                span,
                "langfuse.observation.input",
                {
                    "customer_message": _trunc(_customer_message(context), 1000),
                    "tool_candidates": candidates[:_MAX_ITEMS],
                },
            )
        result = await _orig_generate_events(self, preexecution_state, context)
        if span is not None:
            events_out: list[dict[str, Any]] = []
            for ev in getattr(result, "events", None) or []:
                try:
                    data = ev.data if isinstance(getattr(ev, "data", None), dict) else {}
                    for call in data.get("tool_calls", []) or []:
                        events_out.append(
                            {
                                "tool_id": call.get("tool_id"),
                                "arguments": call.get("arguments"),
                                "result_data": (call.get("result") or {}).get("data"),
                            }
                        )
                except Exception:  # noqa: BLE001
                    continue
            _set(span, "langfuse.observation.output", {"tool_events": events_out[:_MAX_ITEMS]})
        return result

    ToolEventGenerator.generate_events = _generate_events  # type: ignore[method-assign]

    # ---------------- AlphaEngine._run_initial_preparation_iteration
    assert_anchor(AlphaEngine, "_run_initial_preparation_iteration", patch="span-enrichment")
    _orig_initial = AlphaEngine._run_initial_preparation_iteration

    async def _run_initial(self: Any, context: Any, preamble_task: Any, plan: Any) -> Any:
        span = _recording_span()
        if span is not None:
            _set(
                span,
                "langfuse.observation.input",
                {
                    "iteration": len(context.state.iterations) + 1,
                    "phase": "initial",
                    "customer_message": _trunc(_customer_message(context), 1000),
                    "active_journeys": [str(getattr(j, "id", j)) for j in context.state.journeys],
                },
            )
        result = await _orig_initial(self, context, preamble_task, plan)
        if span is not None:
            _set(span, "langfuse.observation.output", _iteration_result_brief(result))
        return result

    AlphaEngine._run_initial_preparation_iteration = _run_initial  # type: ignore[method-assign]

    # ---------------- AlphaEngine._run_additional_preparation_iteration
    assert_anchor(AlphaEngine, "_run_additional_preparation_iteration", patch="span-enrichment")
    _orig_additional = AlphaEngine._run_additional_preparation_iteration

    async def _run_additional(self: Any, context: Any, plan: Any) -> Any:
        span = _recording_span()
        if span is not None:
            _set(
                span,
                "langfuse.observation.input",
                {
                    "iteration": len(context.state.iterations) + 1,
                    "phase": "additional",
                    "customer_message": _trunc(_customer_message(context), 1000),
                    "journey_paths": {
                        str(k): [str(x) if x else None for x in v]
                        for k, v in (context.state.journey_paths or {}).items()
                    },
                },
            )
        result = await _orig_additional(self, context, plan)
        if span is not None:
            _set(span, "langfuse.observation.output", _iteration_result_brief(result))
        return result

    AlphaEngine._run_additional_preparation_iteration = _run_additional  # type: ignore[method-assign]

    # ---------------- AlphaEngine._generate_messages
    assert_anchor(AlphaEngine, "_generate_messages", patch="span-enrichment")
    _orig_generate = AlphaEngine._generate_messages

    async def _generate_messages(self: Any, context: Any, latch: Any) -> Any:
        span = _recording_span()
        if span is not None:
            state = context.state
            matches = list(state.ordinary_guideline_matches) + list(
                state.tool_enabled_guideline_matches.keys()
            )
            staged_tools: list[str] = []
            for ev in state.tool_events or []:
                try:
                    for call in (ev.data or {}).get("tool_calls", []) or []:
                        staged_tools.append(str(call.get("tool_id")))
                except Exception:  # noqa: BLE001
                    continue
            _set(
                span,
                "langfuse.observation.input",
                {
                    "customer_message": _trunc(_customer_message(context), 1000),
                    "selected_guidelines": [_match_brief(m) for m in matches[:_MAX_ITEMS]],
                    "active_journeys": [str(getattr(j, "id", j)) for j in state.journeys],
                    "staged_tool_events": staged_tools,
                },
            )
        result = await _orig_generate(self, context, latch)
        if span is not None:
            parts = [
                m
                for mg in (result or [])
                for m in (getattr(mg, "messages", None) or [])
                if m
            ]
            _set(span, "langfuse.observation.output", "\n".join(parts) if parts else _messages_text(context.state.message_events))
        return result

    AlphaEngine._generate_messages = _generate_messages  # type: ignore[method-assign]

    _PATCHED = True
    logger.info("[span-enrichment] 已安装引擎 span 输入/输出补充 patch")
