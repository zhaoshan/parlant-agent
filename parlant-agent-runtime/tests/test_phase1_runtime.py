"""Phase 1 版本化实例/按需加载/共享变量覆盖验收测试（docs/specs/runtime-multi-pod.md）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.agent_registry import AgentRegistry
from app.services.instance_definitions import FetchedInstance
from app.services.variable_overrides import apply_variable_overrides


class _FakeLoader:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []

    async def load(
        self, definition: Any, *, wait_eval: bool = False, cache_namespace: str = ""
    ) -> SimpleNamespace:
        self.calls.append((definition.agent.id, cache_namespace, wait_eval))
        return SimpleNamespace(id=definition.agent.id)


def _registry(fetcher: Any, *, max_instances: int | None = 100) -> tuple[AgentRegistry, _FakeLoader]:
    loader = _FakeLoader()
    reg = AgentRegistry.__new__(AgentRegistry)
    reg._server = SimpleNamespace()  # type: ignore[assignment]
    reg._loader = loader  # type: ignore[assignment]
    reg._agents = {}
    reg._definitions = {}
    reg._fetcher = fetcher
    reg._max_instances = max_instances
    reg._ensure_locks = {}
    return reg, loader


@pytest.mark.asyncio
async def test_registry_ensure_singleflight_and_capacity__AC_MPOD_13() -> None:
    fetched: list[str] = []

    async def fetcher(instance_id: str) -> FetchedInstance:
        fetched.append(instance_id)
        await asyncio.sleep(0.01)
        return FetchedInstance(
            definition={"agent": {"id": "logical", "name": "A", "version": "1.0.0"}}
        )

    reg, loader = _registry(fetcher, max_instances=1)
    a1, a2 = await asyncio.gather(reg.ensure("a1@1.0.0"), reg.ensure("a1@1.0.0"))
    assert a1.id == a2.id == "a1@1.0.0"
    assert fetched == ["a1@1.0.0"]  # 单飞：并发只拉取/加载一次
    assert len(loader.calls) == 1
    info = reg.loaded_info()
    assert info == [{"agent_id": "a1@1.0.0", "version": "1.0.0", "loaded": True}]

    # 实例数硬上限：超限拒绝加载
    with pytest.raises(RuntimeError, match="上限"):
        await reg.ensure("a2@1.0.0")

    # 草稿 fingerprint 进入评估缓存命名空间（阶段2 本地 L1 隔离）
    draft_fetched: list[str] = []

    async def draft_fetcher(instance_id: str) -> FetchedInstance:
        draft_fetched.append(instance_id)
        return FetchedInstance(
            definition={"agent": {"id": "logical", "name": "A", "version": "draft"}},
            draft_fingerprint="fp123",
        )

    reg2, loader2 = _registry(draft_fetcher)
    await reg2.ensure("a1@draft")
    assert draft_fetched == ["a1@draft"]
    assert loader2.calls == [("a1@draft", "draft:a1:fp123", False)]


class _FakeVariableStore:
    def __init__(self, vars_: list[SimpleNamespace]) -> None:
        self.vars = vars_
        self.updated: list[tuple[str, str, Any]] = []
        self.list_calls: list[list[str]] = []

    async def list_variables(self, tags: list[str] | None = None) -> list[SimpleNamespace]:
        self.list_calls.append(list(tags or []))
        return list(self.vars)

    async def update_value(self, *, variable_id: Any, key: str, data: Any) -> None:
        self.updated.append((str(variable_id), key, data))


@pytest.mark.asyncio
async def test_variable_override_direct_shared_store__AC_MPOD_14() -> None:
    store = _FakeVariableStore([SimpleNamespace(id="det_city", name="city")])
    res = await apply_variable_overrides(
        store,  # type: ignore[arg-type]
        "a1@1.0.0",
        "cust-1",
        {"city": "北京", "missing_var": 1},
    )
    assert res["applied"] == {"city": "det_city"}
    assert res["missing"] == ["missing_var"]
    assert store.updated == [("det_city", "cust-1", "北京")]
    assert store.list_calls == [["agent:a1@1.0.0"]]

    # 共享 store 尚无变量时：调用 ensure 加载一次后重查
    empty = _FakeVariableStore([])
    ensured: list[str] = []

    async def ensure(instance_id: str) -> None:
        ensured.append(instance_id)
        empty.vars = [SimpleNamespace(id="det_city", name="city")]

    res2 = await apply_variable_overrides(
        empty,  # type: ignore[arg-type]
        "a2@2.0.0",
        "cust-2",
        {"city": "上海"},
        ensure=ensure,
    )
    assert ensured == ["a2@2.0.0"]
    assert res2["applied"] == {"city": "det_city"}
    assert empty.updated == [("det_city", "cust-2", "上海")]
