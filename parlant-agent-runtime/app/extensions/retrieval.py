"""检索器 hooks（B 类：EngineHooks 官方扩展点）——按范围自动检索 + 结果注入上下文。

支持两种触发范围（配置在定义层 ``retrievers.retrievers[]`` 的 RetrieverDef）：
1. **global=true**（Agent 级，每轮无条件）：
   - ``on_preparing``：与准备迭代（指南匹配等）**并行**启动检索任务（不增本轮延迟）
   - ``on_generating_messages``：await 结果 → ``add_tool_event``（lifespan=response）→
     进 ``ctx.state.tool_events`` → message_generation prompt 的 STAGED EVENTS
2. **global=false + 绑定**（按命中范围触发，非 global 不自动跑）：
   - **Guideline**：``guideline.retrievers`` 引用的检索器；当该指南本轮命中
     （``context.state.ordinary_guideline_matches`` / ``tool_enabled_guideline_matches``）时触发
   - **Journey State**：``journey.states[].retrievers`` 引用的检索器；当该状态对应节点指南本轮
     命中（节点指南 metadata 含 ``journey_node``，id 形如 ``journey_node:<state_id>[:<edge>]``）时触发
   - 在 ``on_generating_messages`` 里（准备迭代/工具调用完成后）并行执行并 await → 注入；
     语义对齐 SDK ``Guideline/JourneyState.attach_retriever`` 的 ``should_run`` 判定，
     但由中心化 hook 驱动：热加载/卸载无残留重复 hook、支持并行、带 Langfuse retriever span。

为什么不用 SDK 的 ``attach_retriever``：SDK 的 ``_setup_retrievers`` 只在 ``__aexit__``（启动时）
跑一次注册 hooks；本 runtime 的 agent 是启动后动态热加载的（AgentLoader），且
``_attach_conditional_retriever`` 往 EngineHooks 追加闭包没有 detach API（热重载会重复注册）。

注意：命中指南 id 带实例后缀（如 ``gdl_x@draft`` / ``sta_x@draft``），比对定义层 id 前剥掉 ``@`` 后缀。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import structlog
from opentelemetry import trace
from parlant.core.engines.alpha.engine_context import EngineContext
from parlant.core.engines.alpha.hooks import EngineHookResult
from parlant.core.journey_guideline_projection import (
    extract_node_id_from_journey_node_guideline_id,
)
from parlant.core.tools import ToolId, ToolResult

from app.models.definition import AgentDefinition, RetrieverDef
from app.services import get_runtime
from app.services.ragflow_retriever import MAX_CHUNK_CHARS, is_configured, retrieve_with_raw
from app.services.trace_artifacts import dispatch_artifact, payload_stats
from app.utils.log_format import current_trace_id, log_warning, trace_id_for_context

logger = structlog.get_logger()

_TTL_SECONDS = 600
# trace_id -> (started_at, [(retriever_id, tool_name, task)])
_pending: dict[str, tuple[float, list[tuple[str, str, asyncio.Task[Any]]]]] = {}


def _gc() -> None:
    """清理未消费的过期任务（如本轮处理中途异常、未走到 on_generating_messages）。"""
    now = time.time()
    for trace_id in [t for t, (ts, _) in _pending.items() if now - ts > _TTL_SECONDS]:
        _, tasks = _pending.pop(trace_id)
        for _, _, task in tasks:
            if not task.done():
                task.cancel()


def _last_customer_query(context: EngineContext) -> str:
    message = context.interaction.last_customer_message
    return ((message.content if message else "") or "").strip()


def _active_global_retrievers(agent_id: str) -> list[RetrieverDef]:
    """当前 agent 实例（含 @draft 后缀）的 active + global 检索器（配置齐全的）。"""
    definition = get_runtime().registry.definition(str(agent_id))
    if not definition:
        return []
    return [
        r
        for r in definition.retrievers.retrievers
        if r.global_ and is_configured(r)
    ]


def _base_id(raw: str) -> str:
    """剥掉实例后缀（``gdl_x@draft`` → ``gdl_x``；published 无后缀原样返回）。"""
    return raw.split("@", 1)[0]


def _scoped_retrievers(context: EngineContext) -> list[tuple[RetrieverDef, str]]:
    """按本轮命中的 guideline / journey state 解析应触发的非 global 检索器。

    返回 [(RetrieverDef, trigger)]，同一检索器只触发一次（按 id 去重）。
    """
    definition: AgentDefinition | None = get_runtime().registry.definition(str(context.agent.id))
    if not definition:
        return []
    # 只取 active、配置齐全且非 global 的检索器（global=true 已走每轮自动路径，避免重复）
    by_id = {
        r.id: r
        for r in definition.retrievers.retrievers
        if not r.global_ and is_configured(r)
    }
    if not by_id:
        return []

    guideline_bindings: dict[str, list[str]] = {}
    for g in list(definition.guidelines.guidelines) + list(definition.observations.observations):
        if g.retrievers:
            guideline_bindings[g.id] = list(g.retrievers)
    state_bindings: dict[str, list[str]] = {}
    for j in definition.journeys.journeys:
        for s in j.states:
            if s.retrievers:
                state_bindings[s.id] = list(s.retrievers)
    if not guideline_bindings and not state_bindings:
        return []

    matches = list(context.state.ordinary_guideline_matches) + list(
        context.state.tool_enabled_guideline_matches.keys()
    )
    chosen: dict[str, tuple[RetrieverDef, str]] = {}

    def _pick(rid: str, trigger: str) -> None:
        r = by_id.get(rid)
        if r is not None and rid not in chosen:
            chosen[rid] = (r, trigger)

    for m in matches:
        g = m.guideline
        gid = str(g.id)
        base = _base_id(gid)
        for rid in guideline_bindings.get(base, []):
            _pick(rid, f"guideline:{base}")
        metadata = getattr(g, "metadata", None) or {}
        if "journey_node" in metadata:
            try:
                node_id = str(extract_node_id_from_journey_node_guideline_id(g.id))
            except Exception:  # noqa: BLE001, S112 - 非标准节点指南 id 跳过
                continue
            sbase = _base_id(node_id)
            for rid in state_bindings.get(sbase, []):
                _pick(rid, f"journey_state:{sbase}")

    return list(chosen.values())


def _span_id_of(span: Any) -> str:
    try:
        ctx = span.get_span_context()
        if ctx is not None and getattr(ctx, "is_valid", False):
            return f"{int(ctx.span_id):016x}"
    except Exception:  # noqa: BLE001 - 取 span_id 失败不阻断
        return ""
    return ""


async def _retrieve_with_span(
    r: RetrieverDef, query: str, *, trigger: str = "global", trace_id: str = ""
) -> dict[str, Any] | None:
    """检索 + Langfuse observation：子 span（parent = 当前 process span，context 随 task 复制）。

    ``langfuse.observation.type=retriever`` + input/output → 在 langfuse trace 树里
    直接看到本次检索的耗时/query/命中 chunks（此前检索结果只藏在 gen_ai.chat 的 prompt
    的 STAGED EVENTS 里，没有独立 observation）。
    """
    tracer = trace.get_tracer("parlant-agent.retrieval")
    name = f"retriever:{r.title or r.id}"
    with tracer.start_as_current_span(name) as span:
        span.set_attribute("langfuse.observation.type", "retriever")
        span.set_attribute(
            "langfuse.observation.input",
            json.dumps(
                {
                    "question": query,
                    "dataset_ids": list(r.dataset_ids),
                    "top_k": r.top_k,
                    "min_score": r.min_score,
                },
                ensure_ascii=False,
            ),
        )
        span.set_attribute("langfuse.observation.metadata.retriever_id", r.id)
        span.set_attribute("langfuse.observation.metadata.trigger", trigger)
        data, raw_obj = await retrieve_with_raw(r, query)
        if raw_obj is not None:
            raw_chars, raw_sha = payload_stats(raw_obj)
            span.set_attribute("langfuse.observation.metadata.raw_chars", str(raw_chars))
            span.set_attribute("langfuse.observation.metadata.raw_sha256", raw_sha)
            span.set_attribute(
                "langfuse.observation.metadata.prompt_chunk_max_chars",
                str(MAX_CHUNK_CHARS),
            )
            tid = trace_id or current_trace_id()
            artifact_meta: dict[str, Any] | None = None
            try:
                artifact_meta = dispatch_artifact(
                    raw_obj,
                    kind="retriever",
                    name=name,
                    trace_id=tid,
                    span_id=_span_id_of(span),
                )
            except Exception:  # noqa: BLE001 - 二次兜底：artifact 失败不阻断检索
                artifact_meta = None
            if isinstance(artifact_meta, dict) and artifact_meta.get("raw_ref"):
                span.set_attribute(
                    "langfuse.observation.metadata.raw_ref", str(artifact_meta["raw_ref"])
                )
                span.set_attribute(
                    "langfuse.observation.metadata.artifact_id",
                    str(artifact_meta.get("artifact_id") or ""),
                )
                span.set_attribute("langfuse.observation.metadata.raw_captured", "true")
            else:
                span.set_attribute("langfuse.observation.metadata.raw_captured", "false")
        if data:
            span.set_attribute("langfuse.observation.output", json.dumps(data, ensure_ascii=False))
            span.set_attribute(
                "langfuse.observation.metadata.hit_count", str(len(data.get("results") or []))
            )
        else:
            span.set_attribute(
                "langfuse.observation.output",
                json.dumps({"results": [], "note": "无命中或检索失败"}, ensure_ascii=False),
            )
            span.set_attribute("langfuse.observation.metadata.hit_count", "0")
        return data


def _spawn(
    r: RetrieverDef, query: str, trigger: str, *, trace_id: str = ""
) -> tuple[str, str, asyncio.Task[Any]]:
    task = asyncio.create_task(
        _retrieve_with_span(r, query, trigger=trigger, trace_id=trace_id),
        name=f"ragflow-retriever-{r.id}",
    )
    # tool_name 用 title（可读，进 prompt 的 tool_id）；无 title 用 id
    return (r.id, r.title or r.id, task)


async def _inject_tasks(
    context: EngineContext, tasks: list[tuple[str, str, asyncio.Task[Any]]]
) -> None:
    """await 检索任务并把结果注入 tool event（与 SDK agent 级 retriever 同形）。"""
    for rid, tool_name, task in tasks:
        try:
            data = await task
        except Exception as err:  # noqa: BLE001
            log_warning(logger, f"retriever:{rid}", f"检索任务异常（忽略）: {err!r}", trace_id=trace_id_for_context(context))
            continue
        if not data:
            continue
        try:
            await context.add_tool_event(
                ToolId(service_name="built-in", tool_name=tool_name),
                {},
                ToolResult(
                    data=data,
                    metadata={"retriever_id": rid},
                    control={"lifespan": "response"},
                ),
            )
        except Exception as err:  # noqa: BLE001
            log_warning(logger, f"retriever:{rid}", f"注入 tool event 失败（忽略）: {err!r}", trace_id=trace_id_for_context(context))


async def on_preparing(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    """on_preparing：与准备迭代并行预热本轮 global 检索（query = 最后一条客户消息）。"""
    try:
        _gc()
        retrievers = _active_global_retrievers(str(context.agent.id))
        if not retrievers:
            return EngineHookResult.CALL_NEXT
        query = _last_customer_query(context)
        if not query:
            return EngineHookResult.CALL_NEXT
        tasks = [_spawn(r, query, "global", trace_id=trace_id_for_context(context)) for r in retrievers]
        _pending[context.tracer.trace_id] = (time.time(), tasks)
    except Exception as err:  # noqa: BLE001 - 检索失败不阻断引擎
        log_warning(logger, "retrieval", f"on_preparing 异常（忽略）: {err!r}", trace_id=current_trace_id())
    return EngineHookResult.CALL_NEXT


async def on_generating_messages(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    """on_generating_messages：await global 结果 + 触发命中 guideline/state 绑定的非 global 检索器并注入。"""
    entry = _pending.pop(context.tracer.trace_id, None)
    if entry:
        _, tasks = entry
        await _inject_tasks(context, tasks)

    try:
        scoped = _scoped_retrievers(context)
        if scoped:
            query = _last_customer_query(context)
            if query:
                tasks = [_spawn(r, query, trigger, trace_id=trace_id_for_context(context)) for r, trigger in scoped]
                await _inject_tasks(context, tasks)
    except Exception as err:  # noqa: BLE001 - 检索失败不阻断引擎
        log_warning(logger, "retrieval", f"on_generating_messages scoped 异常（忽略）: {err!r}", trace_id=trace_id_for_context(context))
    return EngineHookResult.CALL_NEXT
