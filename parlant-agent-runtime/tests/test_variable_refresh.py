"""同轮工具写变量后刷新上下文变量验收测试（docs/specs/variable-refresh.md AC-VARF-01..05）。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from parlant.core.context_variables import (
    ContextVariable,
    ContextVariableId,
    ContextVariableStore,
    ContextVariableValue,
    ContextVariableValueId,
)
from parlant.core.engines.alpha.hooks import EngineHookResult, EngineHooks
from parlant.core.tags import Tag, TagId

from app.extensions import variable_refresh as vr


def _var(name: str, vid: str, tags: list[str] | None = None) -> ContextVariable:
    return ContextVariable(
        id=ContextVariableId(vid),
        name=name,
        description=None,
        creation_utc=datetime(2026, 12, 25, tzinfo=UTC),
        tool_id=None,
        freshness_rules=None,
        tags=[Tag.for_agent_id(t).id for t in (tags or [])],
    )


def _val(data: Any, vid: str = "val") -> ContextVariableValue:
    return ContextVariableValue(
        id=ContextVariableValueId(vid),
        last_modified=datetime(2026, 12, 25, tzinfo=UTC),
        data=data,
    )


class FakeLogger:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.warnings: list[str] = []

    def info(self, msg: str) -> None:
        self.infos.append(msg)

    def warning(self, msg: str) -> None:
        self.warnings.append(msg)


class FakeStore:
    def __init__(
        self,
        variables: list[ContextVariable],
        values: dict[str, dict[str, ContextVariableValue]] | None = None,
        *,
        fail: bool = False,
    ) -> None:
        self.variables = variables
        self.values = values or {}
        self.fail = fail
        self.list_variables_calls: list[Any] = []
        self.list_values_calls: list[str] = []

    async def list_variables(self, tags: Any = None) -> list[ContextVariable]:
        self.list_variables_calls.append(tags)
        if self.fail:
            raise RuntimeError("mongo down")
        if tags is None:
            return list(self.variables)
        if len(tags) == 0:
            return [v for v in self.variables if not v.tags]
        return [v for v in self.variables if any(t in v.tags for t in tags)]

    async def list_values(self, variable_id: Any) -> list[tuple[str, ContextVariableValue]]:
        self.list_values_calls.append(str(variable_id))
        if self.fail:
            raise RuntimeError("mongo down")
        return list(self.values.get(str(variable_id), {}).items())


def _context(
    initial: list[tuple[ContextVariable, ContextVariableValue]] | None = None,
    *,
    executed: bool = True,
    agent_tags: list[str] | None = None,
    customer_tags: list[str] | None = None,
) -> Any:
    return SimpleNamespace(
        agent=SimpleNamespace(id="a1@draft", tags=list(agent_tags or [])),
        customer=SimpleNamespace(id="cus_001", tags=list(customer_tags or ["vip"])),
        state=SimpleNamespace(
            context_variables=list(initial or []),
            iterations=[
                SimpleNamespace(executed_tools=["built-in:get_customer_profile"] if executed else [])
            ],
        ),
        info=SimpleNamespace(session_id="sess-1"),
        tracer=SimpleNamespace(trace_id="trace-1"),
        logger=FakeLogger(),
    )


def _install(monkeypatch: pytest.MonkeyPatch, store: FakeStore) -> None:
    container = {ContextVariableStore: store}
    monkeypatch.setattr(
        vr, "get_runtime", lambda: SimpleNamespace(server=SimpleNamespace(container=container))
    )


@pytest.mark.asyncio
async def test_refresh_after_tool_uses_new_store_values__AC_VARF_01(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v = _var("risk_assessed", "v1", tags=["a1@draft"])
    store = FakeStore([v], {"v1": {"cus_001": _val(True)}})
    _install(monkeypatch, store)
    old = _val(False)
    ctx = _context(initial=[(v, old)])

    result = await vr.on_preparation_iteration_end(ctx)

    assert result is EngineHookResult.CALL_NEXT
    snapshot = {var.name: val.data for var, val in ctx.state.context_variables}
    assert snapshot == {"risk_assessed": True}
    assert any("refreshed after tools" in m and "risk_assessed" in m for m in ctx.logger.infos)
    # 只读既有 store 值，不调用 freshness/外部工具
    assert store.list_values_calls == ["v1"]
    assert store.list_variables_calls == [[Tag.for_agent_id("a1@draft").id], []]


@pytest.mark.asyncio
async def test_skip_when_no_tool_executed__AC_VARF_02(monkeypatch: pytest.MonkeyPatch) -> None:
    v = _var("risk_assessed", "v1", tags=["a1@draft"])
    store = FakeStore([v], {"v1": {"cus_001": _val(True)}})
    _install(monkeypatch, store)
    ctx = _context(initial=[(v, _val(False))], executed=False)

    result = await vr.on_preparation_iteration_end(ctx)

    assert result is EngineHookResult.CALL_NEXT
    assert store.list_variables_calls == []
    assert store.list_values_calls == []
    assert ctx.state.context_variables[0][1].data is False


@pytest.mark.asyncio
async def test_priority_and_scope_match_engine__AC_VARF_03(monkeypatch: pytest.MonkeyPatch) -> None:
    agent_tag = Tag.for_agent_id("a1@draft").id
    v_customer = _var("risk_level", "v1", tags=["a1@draft"])
    v_cust_tag = _var("tier", "v2", tags=["a1@draft"])
    v_global = _var("pref", "v3", tags=[])
    v_agent = _var("agent_only", "v4", tags=["a1@draft"])
    v_shared = ContextVariable(
        id=ContextVariableId("v5"),
        name="shared_var",
        description=None,
        creation_utc=datetime(2026, 12, 25, tzinfo=UTC),
        tool_id=None,
        freshness_rules=None,
        tags=[TagId("shared")],
    )
    v_other = _var("other_agent", "v6", tags=["agent:other"])
    v_missing = _var("no_value", "v7", tags=["a1@draft"])

    store = FakeStore(
        [v_customer, v_cust_tag, v_global, v_agent, v_shared, v_other, v_missing],
        {
            "v1": {
                "agent:a1@draft": _val("C2"),
                "cus_001": _val("C3"),
            },
            "v2": {
                "DEFAULT": _val("DEFAULT"),
                "agent:a1@draft": _val("AGENT"),
                "tag:vip": _val("VIP"),
            },
            "v3": {"DEFAULT": _val("global")},
            "v4": {"agent:a1@draft": _val("A")},
            "v5": {"cus_001": _val("S")},
            "v6": {"cus_001": _val("SHOULD_NOT_APPEAR")},
        },
    )
    _install(monkeypatch, store)
    ctx = _context(executed=True, agent_tags=["shared"], customer_tags=["vip"])

    changed = await vr.refresh_context_variables(ctx)

    snapshot = {var.name: val.data for var, val in ctx.state.context_variables}
    assert snapshot == {
        "agent_only": "A",
        "pref": "global",
        "risk_level": "C3",
        "shared_var": "S",
        "tier": "VIP",
    }
    assert set(changed) == set(snapshot)
    # 作用域：查询了 agent tag、无标签、agent.tags；其它 agent 的变量不出现
    assert store.list_variables_calls == [[agent_tag], [], ["shared"]]
    assert "other_agent" not in snapshot and "no_value" not in snapshot


@pytest.mark.asyncio
async def test_store_failure_keeps_old_snapshot_and_warns__AC_VARF_04(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v = _var("risk_assessed", "v1", tags=["a1@draft"])
    store = FakeStore([v], fail=True)
    _install(monkeypatch, store)
    ctx = _context(initial=[(v, _val(False))])

    result = await vr.on_preparation_iteration_end(ctx)

    assert result is EngineHookResult.CALL_NEXT
    assert len(ctx.state.context_variables) == 1
    assert ctx.state.context_variables[0][1].data is False
    assert any("refresh failed" in m and "mongo down" in m for m in ctx.logger.warnings)


@pytest.mark.asyncio
async def test_configure_engine_hooks_registers_variable_refresh__AC_VARF_05() -> None:
    from app.extensions.observability.hooks import configure_engine_hooks

    hooks = await configure_engine_hooks(EngineHooks())
    assert vr.on_preparation_iteration_end in hooks.on_preparation_iteration_end
    # 刷新 hook 必须在其它 iteration_end 观测 hook 之前运行
    assert hooks.on_preparation_iteration_end[0] is vr.on_preparation_iteration_end
