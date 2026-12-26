"""按客户维度覆盖 Context Variable：共享 store 直写（不依赖实例已在某 pod 加载）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import parlant.sdk as p
from parlant.core.context_variables import ContextVariableStore
from parlant.sdk import _Tag


async def apply_variable_overrides(
    store: ContextVariableStore,
    instance_id: str,
    customer_id: str,
    variables: dict[str, Any],
    *,
    ensure: Callable[[str], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """在共享 Mongo variable store 中按变量名解析实例变量并 update_value(key=customer_id)。

    变量 id 为确定性 id（name + agent:<instance_id> tag）；同名变量按 list_variables(tag)
    查找（兼容存量随机 id）。若 store 尚无变量（实例从未被任何 pod 加载）且提供 ensure，
    先 on-demand 加载一次以创建变量定义，再重查。
    """
    tag = _Tag.for_agent_id(p.AgentId(instance_id)).id

    async def _by_name() -> dict[str, Any]:
        return {v.name: v for v in await store.list_variables(tags=[tag])}

    mapping = await _by_name()
    if not mapping and ensure is not None:
        try:
            await ensure(instance_id)
        except Exception:  # noqa: BLE001 - 加载失败仍返回 missing（不阻断调用方）
            mapping = {}
        else:
            mapping = await _by_name()

    applied: dict[str, str] = {}
    missing: list[str] = []
    for name, value in variables.items():
        var = mapping.get(str(name))
        if var is None:
            missing.append(str(name))
            continue
        await store.update_value(variable_id=var.id, key=customer_id, data=value)
        applied[str(name)] = str(var.id)
    return {
        "agent_id": instance_id,
        "customer_id": customer_id,
        "applied": applied,
        "missing": missing,
    }
