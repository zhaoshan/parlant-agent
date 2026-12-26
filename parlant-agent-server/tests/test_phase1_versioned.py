"""Phase 1 版本化实例 / 发布指针 / 按需加载 / server 清理验收测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.repository import STATUS_ARCHIVED, STATUS_DRAFT, STATUS_PUBLISHED
from app.routers.internal.agents import get_instance_definition
from app.services.agents import AgentDefinitionService, PublishError
from app.services.instance_ids import definition_fingerprint
from app.services.publish_lock import PublishLock
from app.services.sessions import SessionService


class FakeRepo:
    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.pointer: dict[str, str] = {}
        self.deleted: list[tuple[str, str]] = []
        self.switch_calls: list[tuple[str, str | None, str]] = []
        self.force_conflict = False

    async def get(self, agent_id: str, version: str) -> dict[str, Any] | None:
        return self.docs.get((agent_id, version))

    async def get_published(self, agent_id: str) -> dict[str, Any] | None:
        v = self.pointer.get(agent_id)
        if v:
            return self.docs.get((agent_id, v))
        for (aid, _v), doc in self.docs.items():
            if aid == agent_id and doc.get("status") == STATUS_PUBLISHED:
                return doc
        return None

    async def save(self, agent_id: str, data: dict[str, Any], version: str, **kw: Any) -> dict[str, Any]:
        doc = {
            "agent_id": agent_id,
            "version": version,
            "status": kw.get("status", STATUS_DRAFT),
            "definition": data,
        }
        self.docs[(agent_id, version)] = doc
        return doc

    async def delete_version(self, agent_id: str, version: str) -> bool:
        self.deleted.append((agent_id, version))
        return self.docs.pop((agent_id, version), None) is not None

    async def list_versions(self, agent_id: str) -> list[dict[str, Any]]:
        return [
            {"version": v, "status": d.get("status")}
            for (aid, v), d in self.docs.items()
            if aid == agent_id
        ]

    async def switch_published_pointer(
        self, agent_id: str, expected_version: str | None, target_version: str
    ) -> bool:
        self.switch_calls.append((agent_id, expected_version, target_version))
        if self.force_conflict:
            return False
        current = self.pointer.get(agent_id)
        if current is None:
            current = (await self.get_published(agent_id) or {}).get("version")
        if current != expected_version:
            return False
        self.pointer[agent_id] = target_version
        for (aid, _v), d in self.docs.items():
            if aid == agent_id and d.get("status") == STATUS_PUBLISHED:
                d["status"] = STATUS_ARCHIVED
        self.docs[(agent_id, target_version)]["status"] = STATUS_PUBLISHED
        return True


class FakeRuntime:
    def __init__(self) -> None:
        self.loads: list[tuple[str, dict[str, Any], bool]] = []
        self.ensures: list[str] = []
        self.created: list[tuple[str, str, str | None]] = []
        self.overrides: list[tuple[str, str, dict[str, Any]]] = []
        self.eval_status_calls: list[tuple[str, str | None]] = []
        self.eval_status_value: dict[str, Any] = {"ready": True, "journeys": {}}

    async def load_agent(
        self, agent_id: str, definition: dict[str, Any], *, wait_eval: bool = False
    ) -> dict[str, Any]:
        self.loads.append((agent_id, definition, wait_eval))
        return {
            "agent_id": agent_id,
            "loaded_agent": definition["agent"]["id"],
            "eval_status": self.eval_status_value,
        }

    async def ensure_agent(self, instance_id: str) -> dict[str, Any]:
        self.ensures.append(instance_id)
        return {"agent_id": instance_id, "loaded": True}

    async def eval_status(
        self, instance_id: str, *, draft_fingerprint: str | None = None
    ) -> dict[str, Any]:
        self.eval_status_calls.append((instance_id, draft_fingerprint))
        return self.eval_status_value

    async def create_session(
        self, instance_id: str, customer_id: str, title: str | None = None
    ) -> dict[str, Any]:
        self.created.append((instance_id, customer_id, title))
        return {"id": "sess-1", "agent_id": instance_id, "customer_id": customer_id}

    async def override_variables(
        self, instance_id: str, customer_id: str, variables: dict[str, Any]
    ) -> dict[str, Any]:
        self.overrides.append((instance_id, customer_id, variables))
        return {"applied": {k: "var_id" for k in variables}, "missing": []}


@pytest.mark.asyncio
async def test_publish_versioned_pointer_and_lock__AC_MPOD_12() -> None:
    repo = FakeRepo()
    await repo.save("a1", {"agent": {"id": "a1", "name": "A", "version": "draft"}}, "draft")
    rt = FakeRuntime()
    lock = PublishLock()  # 内存锁（单副本/测试）
    svc = AgentDefinitionService(repo, rt, publish_lock=lock)  # type: ignore[arg-type]

    out = await svc.publish("a1")
    assert out["version"] == "1.0.0"
    assert out["instance_id"] == "a1@1.0.0"
    # runtime 收到版本化实例定义（定义层存储仍保留逻辑 agent.id）
    inst, defn, wait_eval = rt.loads[-1]
    assert inst == "a1@1.0.0"
    assert defn["agent"]["id"] == "a1@1.0.0"
    assert defn["agent"]["version"] == "1.0.0"
    assert wait_eval is True
    assert repo.docs[("a1", "1.0.0")]["definition"]["agent"]["id"] == "a1"
    assert repo.docs[("a1", "1.0.0")]["status"] == STATUS_PUBLISHED
    assert ("a1", "draft") not in repo.docs
    assert ("a1", "draft") in repo.deleted

    # 同 agent 发布锁生效：持有锁期间发布返回 409
    async with lock.hold("a1"):
        with pytest.raises(PublishError) as exc:
            await svc.publish("a1")
        assert exc.value.status == 409

    # 指针条件更新冲突：409 且不切指针、不清空草稿、清理未落盘的目标版本
    await repo.save("a1", {"agent": {"id": "a1", "name": "A", "version": "draft"}}, "draft")
    repo.force_conflict = True
    with pytest.raises(PublishError) as exc2:
        await svc.publish("a1")
    assert exc2.value.status == 409
    assert ("a1", "draft") in repo.docs
    assert ("a1", "1.0.1") not in repo.docs

    # 评估未就绪：阻断发布不切指针
    repo.force_conflict = False
    rt.eval_status_value = {"ready": False, "journeys": {"jny_1": {"status": "failed"}}}
    with pytest.raises(PublishError) as exc3:
        await svc.publish("a1")
    assert exc3.value.status == 422
    assert repo.pointer.get("a1") == "1.0.0"
    assert ("a1", "draft") in repo.docs


@pytest.mark.asyncio
async def test_session_uses_versioned_instance_without_list_loaded__AC_MPOD_13() -> None:
    rt = FakeRuntime()  # 无 list_loaded 方法：若代码仍调用会 AttributeError
    agent_repo = FakeRepo()
    await agent_repo.save(
        "a1",
        {"agent": {"id": "a1", "name": "A", "version": "2.0.0"}},
        "2.0.0",
        status=STATUS_PUBLISHED,
    )
    agent_repo.pointer["a1"] = "2.0.0"

    class _SessionRepo:
        def __init__(self) -> None:
            self.created: list[dict[str, Any]] = []

        async def create(self, **kw: Any) -> dict[str, Any]:
            self.created.append(kw)
            return {"session_id": kw["session_id"], **kw}

    session_repo = _SessionRepo()
    svc = SessionService(rt, session_repo, agent_repo=agent_repo)  # type: ignore[arg-type]

    out = await svc.create_session(
        "a1",
        "cust-1",
        user_id="u1",
        source="simulate",
        mode="published",
        variables={"city": "北京"},
    )
    assert rt.ensures == ["a1@2.0.0"]  # simulate 门禁前 ensure
    assert rt.created == [("a1@2.0.0", "cust-1", None)]  # 不传逻辑 id
    assert rt.overrides == [("a1@2.0.0", "cust-1", {"city": "北京"})]  # 建会话后覆盖
    ledger = out["ledger"]
    assert ledger["agent_id"] == "a1"
    assert ledger["agent_instance_id"] == "a1@2.0.0"
    assert ledger["agent_version"] == "2.0.0"


@pytest.mark.asyncio
async def test_internal_instance_definition_endpoint__AC_MPOD_15() -> None:
    repo = FakeRepo()
    await repo.save("a1", {"agent": {"id": "a1", "version": "1.0.0"}}, "1.0.0", status=STATUS_ARCHIVED)
    await repo.save("a1", {"agent": {"id": "a1", "version": "1.0.1"}}, "1.0.1", status=STATUS_PUBLISHED)
    repo.pointer["a1"] = "1.0.1"
    await repo.save("a1", {"agent": {"id": "a1", "version": "draft"}}, "draft", status=STATUS_DRAFT)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(agent_repository=repo)))

    r_ver = await get_instance_definition("a1@1.0.0", req)  # type: ignore[arg-type]
    assert r_ver["version"] == "1.0.0" and r_ver["definition"]["agent"]["version"] == "1.0.0"
    r_draft = await get_instance_definition("a1@draft", req)  # type: ignore[arg-type]
    assert r_draft["version"] == "draft"
    r_bare = await get_instance_definition("a1", req)  # type: ignore[arg-type]
    assert r_bare["version"] == "1.0.1"
    with pytest.raises(HTTPException) as exc:
        await get_instance_definition("a1@9.9.9", req)  # type: ignore[arg-type]
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_draft_session_gate_uses_draft_fingerprint__AC_MPOD_27() -> None:
    draft_def = {"agent": {"id": "a1", "name": "Draft", "version": "draft"}}
    repo = FakeRepo()
    await repo.save("a1", draft_def, "draft")
    rt = FakeRuntime()

    class _SessionRepo:
        async def create(self, **kw: Any) -> dict[str, Any]:
            return {"session_id": kw["session_id"], **kw}

    svc = SessionService(rt, _SessionRepo(), agent_repo=repo)  # type: ignore[arg-type]
    out = await svc.create_session(
        "a1", "cust-1", user_id="u1", source="simulate", mode="draft"
    )
    fp = definition_fingerprint(draft_def)
    assert rt.ensures == ["a1@draft"]
    assert rt.eval_status_calls == [("a1@draft", fp)]
    assert rt.created == [("a1@draft", "cust-1", None)]
    assert out["ledger"]["agent_instance_id"] == "a1@draft"
    assert out["ledger"]["agent_status"] == "draft"

    # eval_status 轮询也带最新指纹
    rt.eval_status_calls.clear()
    await svc.eval_status("a1", mode="draft")
    assert rt.eval_status_calls == [("a1@draft", fp)]
