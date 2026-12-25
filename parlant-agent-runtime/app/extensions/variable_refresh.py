"""同轮工具写变量后刷新 EngineContext 变量快照（B 类：官方 EngineHooks 扩展）。

背景（2026-12-25）：AlphaEngine 每条客户消息只在 `_initialize_response_state()` 加载一次
`context.state.context_variables`。journey tool 节点在 preparation iteration 中执行工具、
把结果写进 `ContextVariableStore` 后，引擎不会重载快照——追加迭代的指南匹配与最终消息
仍读旧值（如 get_customer_profile 已写 risk_assessed=true，gdl_risk_first 仍按 false 命中）。

本 hook 挂在 `on_preparation_iteration_end`（工具执行之后、下一轮追加迭代匹配之前）：
- 仅当最近一次 iteration `executed_tools` 非空时刷新；
- 读取 `ContextVariableStore.list_values` 已有值（不触发 freshness tool，避免重复外部调用）；
- 严格对齐引擎 `_load_context_variables` 的变量作用域与 key 优先级；
- 任何异常只告警、不阻断引擎；始终返回 CALL_NEXT。
"""

from __future__ import annotations

import asyncio
from itertools import chain
from typing import Any, cast

from parlant.core.context_variables import (
    ContextVariable,
    ContextVariableStore,
    ContextVariableValue,
)
from parlant.core.engines.alpha.engine_context import EngineContext
from parlant.core.engines.alpha.hooks import EngineHookResult
from parlant.core.tags import Tag

from app.services import get_runtime
from app.utils.log_format import log_info, log_warning, trace_id_for_context

_BUSINESS = "variable-refresh"


def _should_refresh(context: EngineContext) -> bool:
    """仅当本轮 preparation iteration 真正执行过工具时才刷新。"""
    iterations = getattr(context.state, "iterations", None)
    if not iterations:
        return False
    last = iterations[-1]
    return bool(getattr(last, "executed_tools", None))


def _priority_keys(context: EngineContext) -> list[str]:
    """变量取值 key 优先级（与 engine._load_context_variables 一致）。"""
    keys: list[str] = [str(context.customer.id)]
    keys.extend(f"tag:{tag_id}" for tag_id in context.customer.tags)
    keys.append(str(Tag.for_agent_id(context.agent.id).id))
    keys.append(ContextVariableStore.GLOBAL_KEY)
    return keys


async def _variables_for_agent(
    cv_store: Any, agent: Any
) -> list[ContextVariable]:
    """读取 Agent 作用域变量：agent tag + 无标签 + agent.tags（与 EntityQueries 同款）。"""

    async def _empty() -> list[ContextVariable]:
        return []

    agent_tag = Tag.for_agent_id(agent.id).id
    results = await asyncio.gather(
        cv_store.list_variables(tags=[agent_tag]),
        cv_store.list_variables(tags=[]),
        cv_store.list_variables(tags=list(agent.tags)) if agent.tags else _empty(),
    )
    # ContextVariable 是 frozen dataclass（可 hash）；按名称排序保证快照/日志顺序稳定
    return sorted(set(chain(*results)), key=lambda v: (str(v.name), str(v.id)))


def _pick_value(
    values_by_key: dict[str, ContextVariableValue], priority_keys: list[str]
) -> ContextVariableValue | None:
    for key in priority_keys:
        if key in values_by_key:
            return values_by_key[key]
    return None


async def refresh_context_variables(context: EngineContext) -> list[str]:
    """从 ContextVariableStore 重载变量快照，返回值发生变化的变量名列表。

    只读 store 现有值；不调用 freshness tool，避免重复触发外部工具。
    """
    container = cast(Any, get_runtime().server.container)
    cv_store = container[ContextVariableStore]
    variables = await _variables_for_agent(cv_store, context.agent)
    values_lists = await asyncio.gather(*(cv_store.list_values(var.id) for var in variables))
    priority_keys = _priority_keys(context)

    old_values: dict[str, Any] = {}
    for var, value in getattr(context.state, "context_variables", []) or []:
        old_values[str(getattr(var, "name", ""))] = getattr(value, "data", None)

    refreshed: list[tuple[ContextVariable, ContextVariableValue]] = []
    changed: list[str] = []
    for var, pairs in zip(variables, values_lists):
        picked = _pick_value(dict(pairs), priority_keys)
        if picked is None:
            continue
        refreshed.append((var, picked))
        if old_values.get(str(var.name)) != picked.data:
            changed.append(str(var.name))

    context.state.context_variables = refreshed
    return changed


async def on_preparation_iteration_end(
    context: EngineContext,
    payload: Any = None,
    exc: Exception | None = None,
) -> EngineHookResult:
    """EngineHooks.on_preparation_iteration_end：工具执行后刷新变量快照。"""
    if not _should_refresh(context):
        return EngineHookResult.CALL_NEXT
    try:
        changed = await refresh_context_variables(context)
        if changed:
            logger = getattr(context, "logger", None)
            if logger is not None:
                names = ", ".join(sorted(changed)[:20])
                log_info(
                    logger,
                    _BUSINESS,
                    f"refreshed after tools session={getattr(context.info, 'session_id', '')} vars=[{names}]",
                    trace_id=trace_id_for_context(context),
                )
    except Exception as exc2:  # noqa: BLE001 - 刷新失败不阻断对话主链路
        logger = getattr(context, "logger", None)
        if logger is not None:
            log_warning(
                logger,
                _BUSINESS,
                f"refresh failed: {type(exc2).__name__}: {str(exc2)[:200]}",
                trace_id=trace_id_for_context(context),
            )
    return EngineHookResult.CALL_NEXT
