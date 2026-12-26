"""Phase 0 多 pod 正确性前置验收测试（docs/specs/runtime-multi-pod.md）。"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - 固定解释器导入回归测试
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from parlant.adapters.db.transient import TransientDocumentDatabase
from parlant.core.agents import AgentStore
from parlant.core.canned_responses import CannedResponseStore
from parlant.core.common import IdGenerator
from parlant.core.context_variables import ContextVariableDocumentStore, ContextVariableStore
from parlant.core.glossary import GlossaryStore
from parlant.core.guidelines import GuidelineStore
from parlant.core.journeys import JourneyStore
from parlant.core.relationships import RelationshipStore
from parlant.core.tags import TagId

import app.services  # noqa: F401  先加载 services 包（避免 app.core ↔ app.services 循环导入）
from app.core.loader import AgentLoader
from app.core.unloader import AgentUnloader
from app.models.definition import ToolDef, parse_definition
from app.patches.deterministic_variables import install_deterministic_variable_ids
from app.services import eval_status
from app.services.builtin_tools import resolve_tool
from app.services.http_tools import register_remote_tools
from app.services.runtime_health import build_health_payload
from app.utils.startup_policy import should_load_sample_fallback

# 保存安装 patch 前的原始创建函数，供“存量随机 id 变量”夹具使用
_ORIGINAL_CREATE_VARIABLE = ContextVariableDocumentStore.create_variable


async def _store() -> ContextVariableDocumentStore:
    store = ContextVariableDocumentStore(IdGenerator(), TransientDocumentDatabase())
    await store.__aenter__()
    return store


@pytest.mark.asyncio
async def test_eval_status_unknown_vs_loaded__AC_MPOD_02() -> None:
    eval_status.drop_instance("missing-instance")
    unknown = eval_status.get_status("missing-instance")
    assert unknown["loaded"] is False
    assert unknown["ready"] is False
    assert unknown["detail"] == "instance_not_loaded"

    eval_status.mark_all_pending("empty-instance", [])
    empty = eval_status.get_status("empty-instance")
    assert empty["loaded"] is True
    assert empty["ready"] is True

    eval_status.mark_all_pending("pending-instance", ["jny_1"])
    pending = eval_status.get_status("pending-instance")
    assert pending["loaded"] is True
    assert pending["ready"] is False

    eval_status.mark("pending-instance", "jny_1", "completed")
    completed = eval_status.get_status("pending-instance")
    assert completed["ready"] is True

    eval_status.drop_instance("empty-instance")
    eval_status.drop_instance("pending-instance")


@pytest.mark.asyncio
async def test_variable_deterministic_id_and_value_preserved__AC_MPOD_03() -> None:
    install_deterministic_variable_ids()
    store = await _store()
    tags: list[TagId] = [TagId("agent:a1@1.0.2")]
    try:
        v1 = await store.create_variable(
            name="risk_assessed",
            description="old description",
            tags=tags,
        )
        await store.update_value(v1.id, "cus_001", {"assessed": True})

        # 同名同 tags 再次创建：同 id、不重复、元数据更新、客户值保留
        v2 = await store.create_variable(
            name="risk_assessed",
            description="new description",
            tags=tags,
        )
        assert str(v2.id) == str(v1.id)
        assert v2.description == "new description"
        variables = await store.list_variables(tags=tags)
        assert len(variables) == 1
        value = await store.read_value(v1.id, "cus_001")
        assert value is not None and value.data == {"assessed": True}

        # 不同 store 对同一 name+tags 生成相同确定性 id（跨 pod 一致）
        store2 = await _store()
        try:
            v3 = await store2.create_variable(name="risk_assessed", tags=tags)
            assert str(v3.id) == str(v1.id)
        finally:
            await store2.__aexit__(None, None, None)
    finally:
        await store.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_legacy_variable_reused_and_tag_scoped__AC_MPOD_04() -> None:
    install_deterministic_variable_ids()
    store = await _store()
    tags: list[TagId] = [TagId("agent:a1@1.0.1")]
    try:
        # 模拟存量变量：用未安装 patch 的原始实现创建随机 id
        legacy = await _ORIGINAL_CREATE_VARIABLE(
            store,
            name="legacy_var",
            description="legacy",
            tags=tags,
        )
        await store.update_value(legacy.id, "cus_002", {"kept": True})

        reused = await store.create_variable(
            name="legacy_var",
            description="updated",
            tags=tags,
        )
        assert str(reused.id) == str(legacy.id)
        value = await store.read_value(reused.id, "cus_002")
        assert value is not None and value.data == {"kept": True}

        # 不同 tag 集合（版本实例）不复用旧 id，且 ID 不同
        other = await store.create_variable(
            name="legacy_var",
            description="other version",
            tags=[TagId("agent:a1@1.0.2")],
        )
        assert str(other.id) != str(legacy.id)
    finally:
        await store.__aexit__(None, None, None)


class _EmptyStore:
    async def list_guidelines(self, tags: Any = None) -> list[Any]:
        return []

    async def list_journeys(self, tags: Any = None) -> list[Any]:
        return []

    async def list_terms(self, tags: Any = None) -> list[Any]:
        return []

    async def list_canned_responses(self, tags: Any = None) -> list[Any]:
        return []


class _Relationships:
    async def list_relationships(self) -> list[Any]:
        return []

    async def delete_relationship(self, rel_id: Any) -> None:
        return None


class _Agents:
    async def delete_agent(self, agent_id: Any) -> None:
        return None


class _Variables:
    def __init__(self) -> None:
        self.list_calls: list[Any] = []
        self.delete_calls: list[Any] = []

    async def list_variables(self, tags: Any = None) -> list[Any]:
        self.list_calls.append(tags)
        return []

    async def delete_variable(self, variable_id: Any) -> None:
        self.delete_calls.append(variable_id)


@pytest.mark.asyncio
async def test_loader_reload_keeps_shared_variables__AC_MPOD_05() -> None:
    # 1) AgentUnloader.delete_entities(delete_variables=False) 不触碰变量 store
    variables = _Variables()
    container = {
        GuidelineStore: _EmptyStore(),
        JourneyStore: _EmptyStore(),
        GlossaryStore: _EmptyStore(),
        CannedResponseStore: _EmptyStore(),
        ContextVariableStore: variables,
        RelationshipStore: _Relationships(),
        AgentStore: _Agents(),
    }
    server = SimpleNamespace(container=container)
    unloader = AgentUnloader(server)  # type: ignore[arg-type]

    await unloader.delete_entities("a1@1.0.2", delete_variables=False)
    assert variables.list_calls == []
    assert variables.delete_calls == []

    await unloader.delete_entities("a1@1.0.2", delete_variables=True)
    assert variables.list_calls == [[TagId("agent:a1@1.0.2")]]

    # 2) AgentLoader.load 在重载路径传 delete_variables=False
    calls: list[tuple[str, bool]] = []

    class _FakeUnloader:
        async def delete_entities(self, agent_id: str, *, delete_variables: bool = True) -> None:
            calls.append((agent_id, delete_variables))

    class _FakeBuilder:
        async def build(self, definition: Any) -> tuple[Any, dict[str, Any]]:
            return SimpleNamespace(id=definition.agent.id), {}

    class _FakeEvaluator:
        def evaluate_journeys_now(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        def evaluate_guidelines_now(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

    loader = AgentLoader.__new__(AgentLoader)
    loader._server = SimpleNamespace(find_agent=lambda **kwargs: None)  # type: ignore[assignment]
    loader._unloader = _FakeUnloader()  # type: ignore[assignment]
    loader._builder = _FakeBuilder()  # type: ignore[assignment]
    loader._evaluator = _FakeEvaluator()  # type: ignore[assignment]

    definition = parse_definition({"agent": {"id": "a1@1.0.2", "name": "A"}})
    await loader.load(definition)
    assert calls == [("a1@1.0.2", False)]


def test_remote_tools_instance_isolated__AC_MPOD_06() -> None:
    t1 = ToolDef(
        id="tool_lookup",
        name="lookup",
        type="remote",
        source="remote",
        method="GET",
        url="http://127.0.0.1:8300/v1/lookup/{customer_id}",
    )
    t2 = ToolDef(
        id="tool_lookup",
        name="lookup",
        type="remote",
        source="remote",
        method="GET",
        url="http://127.0.0.1:8300/v2/lookup/{customer_id}",
    )
    register_remote_tools([t1], instance_id="agent@1.0.1")
    register_remote_tools([t2], instance_id="agent@1.0.2")
    # canonical 引用 = ToolDef.id；不同实例不互相覆盖
    e1 = resolve_tool("tool_lookup", instance_id="agent@1.0.1")
    e2 = resolve_tool("tool_lookup", instance_id="agent@1.0.2")
    assert e1 is not e2
    assert e1.tool.name != e2.tool.name
    assert e2.tool.name.endswith("__" + __import__("hashlib").sha256(b"agent@1.0.2").hexdigest()[:8])
    # 旧定义按 name 引用兼容解析到同实例 entry
    assert resolve_tool("lookup", instance_id="agent@1.0.1") is e1


@pytest.mark.asyncio
async def test_loader_wait_eval_awaits_tasks__AC_MPOD_07() -> None:
    import asyncio

    done = False

    async def _task() -> None:
        nonlocal done
        await asyncio.sleep(0.01)
        done = True

    class _Eval:
        def evaluate_journeys_now(
            self,
            instance_id: str,
            journeys: list[Any],
            *,
            status_key: str | None = None,
        ) -> list[Any]:
            return [asyncio.create_task(_task())]

        def evaluate_guidelines_now(self) -> list[Any]:
            return []

    class _B:
        async def build(self, definition: Any) -> tuple[Any, dict[str, Any]]:
            return SimpleNamespace(id=definition.agent.id), {}

    class _U:
        async def delete_entities(self, agent_id: str, *, delete_variables: bool = True) -> None:
            return None

    loader = AgentLoader.__new__(AgentLoader)
    loader._server = SimpleNamespace(find_agent=lambda **kwargs: None)  # type: ignore[assignment]
    loader._unloader = _U()  # type: ignore[assignment]
    loader._builder = _B()  # type: ignore[assignment]
    loader._evaluator = _Eval()  # type: ignore[assignment]
    definition = parse_definition({"agent": {"id": "a1@1.0.2", "name": "A"}})
    await loader.load(definition, wait_eval=True)
    assert done is True


def test_health_payload_and_sample_fallback_policy__AC_MPOD_10() -> None:
    class _Reg:
        def loaded_info(self) -> list[dict[str, Any]]:
            return [{"agent_id": "a1@1.0.1", "version": "1.0.1", "loaded": True}]

    settings = SimpleNamespace(pod_id="pod-a")
    payload = build_health_payload(_Reg(), settings, detailed=True)
    assert payload["pod_id"] == "pod-a"
    assert payload["loaded_count"] == 1
    assert payload["loaded"][0]["version"] == "1.0.1"
    assert "mongo" not in payload and "qdrant" not in payload

    assert should_load_sample_fallback(fetch_failed=False, published_count=0, allow_sample_fallback=True) is False
    assert should_load_sample_fallback(fetch_failed=True, published_count=0, allow_sample_fallback=False) is False
    assert should_load_sample_fallback(fetch_failed=True, published_count=1, allow_sample_fallback=True) is False
    assert should_load_sample_fallback(fetch_failed=True, published_count=0, allow_sample_fallback=True) is True


def test_runtime_entry_imports_without_cycle__AC_MPOD_11() -> None:
    """回归：app.main 曾在顶层 import app.core.* 触发 app.core ↔ app.services 循环导入。"""
    runtime_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"  # 离线导入，跳过 litellm 远程 cost map 拉取
    proc = subprocess.run(  # nosec B603 - 固定解释器/代码，不拼接外部输入，shell=False
        [sys.executable, "-c", "import app.core; import app.main; print('ok')"],
        cwd=runtime_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr[-1000:]} stdout={proc.stdout[-500:]}"
    assert "ok" in proc.stdout
