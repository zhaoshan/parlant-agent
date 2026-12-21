"""检索器 hooks（B 类：EngineHooks 官方扩展点）——每轮客户消息自动 RAGFlow 检索。

语义对齐 SDK 的 agent 级 retriever 机制（sdk.py `_setup_retrievers`，~4938–5090 行）：
- ``on_preparing``：与准备迭代（指南匹配等）**并行**启动检索任务（不增本轮延迟）
- ``on_generating_messages``：await 结果 → ``add_tool_event``（lifespan=response）→
  进 ``ctx.state.tool_events`` → message_generation prompt 的 STAGED EVENTS
  （"Prioritize their data over any other sources"）。

为什么不用 SDK 的 ``agent.attach_retriever``：SDK 的 ``_setup_retrievers`` 只在
``__aexit__``（启动时）跑一次注册 hooks；本 runtime 的 agent 是启动后动态热加载的
（AgentLoader），hot-load 时 attach 不会注册 hooks。改在 EngineHooks 自行实现，
行为一致且零 parlant 源码改动。

范围：``global=true`` 的 Agent 级检索器（定义层 retrievers.retrievers[]）；
``global=false``（按指南/旅程/状态引用挂载）为后续项。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

import structlog
from opentelemetry import trace
from parlant.core.engines.alpha.engine_context import EngineContext
from parlant.core.engines.alpha.hooks import EngineHookResult
from parlant.core.tools import ToolId, ToolResult

from app.models.definition import RetrieverDef
from app.services import get_runtime
from app.services.ragflow_retriever import is_configured, retrieve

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


async def _retrieve_with_span(r: RetrieverDef, query: str) -> dict[str, Any] | None:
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
        data = await retrieve(r, query)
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


async def on_preparing(
    context: EngineContext,
    payload: Any = None,
    exc: Optional[Exception] = None,
) -> EngineHookResult:
    """on_preparing：并行启动本轮检索（query = 最后一条客户消息）。"""
    try:
        _gc()
        retrievers = _active_global_retrievers(str(context.agent.id))
        if not retrievers:
            return EngineHookResult.CALL_NEXT
        message = context.interaction.last_customer_message
        query = message.content if message else ""
        if not (query or "").strip():
            return EngineHookResult.CALL_NEXT
        tasks: list[tuple[str, str, asyncio.Task[Any]]] = []
        for r in retrievers:
            task = asyncio.create_task(_retrieve_with_span(r, query), name=f"ragflow-retriever-{r.id}")
            # tool_name 用 title（可读，进 prompt 的 tool_id）；无 title 用 id
            tasks.append((r.id, r.title or r.id, task))
        _pending[context.tracer.trace_id] = (time.time(), tasks)
    except Exception as err:  # noqa: BLE001 - 检索失败不阻断引擎
        logger.warning(f"[parlant-agent] retrieval.on_preparing 异常（忽略）: {err!r}")
    return EngineHookResult.CALL_NEXT


async def on_generating_messages(
    context: EngineContext,
    payload: Any = None,
    exc: Optional[Exception] = None,
) -> EngineHookResult:
    """on_generating_messages：await 本轮检索 → tool event（lifespan=response）注入 prompt。"""
    entry = _pending.pop(context.tracer.trace_id, None)
    if not entry:
        return EngineHookResult.CALL_NEXT
    _, tasks = entry
    for rid, tool_name, task in tasks:
        try:
            data = await task
        except Exception as err:  # noqa: BLE001
            logger.warning(f"[retriever:{rid}] 检索任务异常（忽略）: {err!r}")
            continue
        if not data:
            continue
        try:
            # 与 SDK agent 级 retriever 同形：tool_id=built-in:<retriever>、lifespan=response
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
            logger.warning(f"[retriever:{rid}] 注入 tool event 失败（忽略）: {err!r}")
    return EngineHookResult.CALL_NEXT