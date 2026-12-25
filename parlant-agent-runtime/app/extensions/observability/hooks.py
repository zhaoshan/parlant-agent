"""EngineHooks 观测装配（替代 parlant 源码的 journey.progress / engine.reeval /
engine.not_prepared 与 process 根 span I/O 插桩，见 docs/06-dev-process/05 §2.2）。

- ``journey_progress_log``：挂 `on_preparation_iteration_end`——每次准备迭代结束
  打印 `[parlant-agent] journey.progress`（session + 迭代号 + 各旅程 **index:名称** 路径）。
  原 engine.py 插桩在同一时机（`_run_preparation_iteration` 后）取 `state.journey_paths`，
  这里用官方 EngineHooks，零 parlant 源码改动。
- ``_process_span_input_hook`` / ``_process_span_output_hook``：分别挂 `on_preparing` /
  `on_messages_emitted`，用 `trace.get_current_span()` 取 process 根 span
  （parlant `OpenTelemetryTracer.span` 用 `trace.use_span` 管理 current）→ 设
  `langfuse.observation.input/output`（无旅程的 Agent 也要写——不再依赖 journey_paths）。

诊断信息派生（doc05 §2.4）：REEVALUATION 是否生效看路径是否推进；executed_tools 看
`state.iterations[-1].executed_tools`；tool 节点命中看路径尾节点 type（runtime 有 definition）。
"""

from typing import Any

from opentelemetry import trace
from parlant.core.engines.alpha.engine_context import EngineContext
from parlant.core.engines.alpha.hooks import EngineHookResult, EngineHooks

from app.services import get_runtime
from app.utils.journey_labels import JourneyLabelResolver

_resolver = JourneyLabelResolver()


def _fmt_index(labels: dict[str, str], idx: str) -> str:
    return f"{idx}:{labels.get(idx, '?')}"


def _process_span_input(context: EngineContext) -> None:
    """process 根 span 的 input = 本条客户消息（on_preparing 时写入）。"""
    span = trace.get_current_span()
    if span is None or not span.is_recording():
        return
    if msg := context.interaction.last_customer_message:
        span.set_attribute("langfuse.observation.input", msg.content)


def _process_span_output(context: EngineContext) -> None:
    """process 根 span 的 output = 本轮生成的 agent 消息（on_messages_emitted 时写入）。"""
    span = trace.get_current_span()
    if span is None or not span.is_recording():
        return
    outs = [
        str(e.data.get("message"))
        for e in context.state.message_events
        if getattr(e, "kind", None) is not None
        and e.kind.name == "MESSAGE"
        and e.data.get("message")
    ]
    if outs:
        span.set_attribute("langfuse.observation.output", "\n".join(outs))


async def _process_span_input_hook(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    try:
        _process_span_input(context)
    except Exception:  # noqa: BLE001 - 观测失败不阻断引擎
        return EngineHookResult.CALL_NEXT
    return EngineHookResult.CALL_NEXT


async def _process_span_output_hook(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    try:
        _process_span_output(context)
    except Exception:  # noqa: BLE001 - 观测失败不阻断引擎
        return EngineHookResult.CALL_NEXT
    return EngineHookResult.CALL_NEXT


async def _journey_progress_log(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    """旅程推进观测日志（index:名称）；观测失败不影响主链路。"""
    try:
        state = context.state
        if not state.journey_paths:
            return EngineHookResult.CALL_NEXT

        # agent id 带实例后缀（@draft）；registry 按定义 id（无后缀）存定义
        agent_base = context.agent.id.split("@")[0]
        definition = get_runtime().registry.definition(agent_base)

        paths = {
            str(jid): [
                _fmt_index(_resolver.labels(str(jid), definition), n) if n else None
                for n in path
            ]
            for jid, path in state.journey_paths.items()
        }
        context.logger.info(
            f"[parlant-agent] journey.progress session={context.info.session_id} "
            f"iter={len(state.iterations)} paths={paths}"
        )

        # 诊断派生：未准备原因（executed_tools / tool 节点命中）
        if state.iterations:
            last = state.iterations[-1]
            if last.executed_tools:
                context.logger.info(
                    f"[parlant-agent] engine.not_prepared session={context.info.session_id} "
                    f"iter={len(state.iterations)} "
                    f"executed_tools={[t.to_string() for t in last.executed_tools]}"
                )

    except Exception:  # noqa: BLE001 - 观测失败不阻断引擎
        return EngineHookResult.CALL_NEXT
    return EngineHookResult.CALL_NEXT


async def configure_engine_hooks(hooks: EngineHooks) -> EngineHooks:
    """p.Server(configure_hooks=...) 回调：把观测 hook 挂到官方 EngineHooks。

    在 p.Server `__aenter__` 装配期被调用（sdk.py:5695），彼时 registry 尚未初始化；
    hook 实际执行在会话处理时（lazy get_runtime()，彼时已就绪）。

    同时挂检索器 hooks（app/extensions/retrieval.py）：on_preparing 并行启动
    RAGFlow 检索、on_generating_messages 注入 tool event（等价 SDK agent 级 retriever）。
    """
    from app.extensions.evidence_fusion import (
        on_generating_messages as _evidence_fusion_on_generating_messages,
    )
    from app.extensions.retrieval import (
        on_generating_messages as _retrieval_on_generating_messages,
    )
    from app.extensions.retrieval import (
        on_preparing as _retrieval_on_preparing,
    )
    from app.extensions.variable_refresh import (
        on_preparation_iteration_end as _variable_refresh_on_preparation_iteration_end,
    )

    # 工具执行后刷新变量快照：须在其它 iteration_end 观测 hook 之前（确保后续匹配/生成读到新值）
    hooks.on_preparation_iteration_end.append(_variable_refresh_on_preparation_iteration_end)
    hooks.on_preparation_iteration_end.append(_journey_progress_log)
    hooks.on_preparing.append(_process_span_input_hook)
    hooks.on_messages_emitted.append(_process_span_output_hook)
    hooks.on_preparing.append(_retrieval_on_preparing)
    hooks.on_generating_messages.append(_retrieval_on_generating_messages)
    # 证据融合必须在检索器注入之后执行（读取本轮全部 tool_events）
    hooks.on_generating_messages.append(_evidence_fusion_on_generating_messages)
    return hooks
