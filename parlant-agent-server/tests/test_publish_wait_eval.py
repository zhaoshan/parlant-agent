"""发布 load(wait_eval) 评估门禁验收测试（docs/specs/runtime-multi-pod.md AC-MPOD-08）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.agents import STATUS_DRAFT, STATUS_PUBLISHED, AgentDefinitionService, PublishError


class FakeRepo:
    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.saved: list[tuple[str, str]] = []
        self.statuses: list[tuple[str, str, str]] = []
        self.deleted: list[tuple[str, str]] = []

    async def get(self, agent_id: str, version: str) -> dict[str, Any] | None:
        return self.docs.get((agent_id, version))

    async def get_published(self, agent_id: str) -> dict[str, Any] | None:
        for (aid, _v), doc in self.docs.items():
            if aid == agent_id and doc.get("status") == STATUS_PUBLISHED:
                return doc
        return None

    async def save(self, agent_id: str, data: dict[str, Any], version: str, **kw: Any) -> dict[str, Any]:
        self.saved.append((agent_id, version))
        self.docs[(agent_id, version)] = {
            "agent_id": agent_id,
            "version": version,
            "status": kw.get("status", STATUS_DRAFT),
            "definition": data,
        }
        return self.docs[(agent_id, version)]

    async def set_status(self, agent_id: str, version: str, status: str) -> None:
        self.statuses.append((agent_id, version, status))
        if (agent_id, version) in self.docs:
            self.docs[(agent_id, version)]["status"] = status

    async def delete_version(self, agent_id: str, version: str) -> bool:
        self.deleted.append((agent_id, version))
        return self.docs.pop((agent_id, version), None) is not None

    def _published_version(self, agent_id: str) -> str | None:
        doc = next(
            (d for (aid, _v), d in self.docs.items() if aid == agent_id and d.get("status") == STATUS_PUBLISHED),
            None,
        )
        return doc.get("version") if doc else None

    async def switch_published_pointer(
        self, agent_id: str, expected_version: str | None, target_version: str
    ) -> bool:
        if self._published_version(agent_id) != expected_version:
            return False
        for (aid, _v), d in self.docs.items():
            if aid == agent_id and d.get("status") == STATUS_PUBLISHED:
                d["status"] = "archived"
        self.docs[(agent_id, target_version)]["status"] = STATUS_PUBLISHED
        return True


class FakeRuntime:
    def __init__(self, *, ready: bool) -> None:
        self.ready = ready
        self.calls: list[tuple[str, bool]] = []

    async def load_agent(
        self, agent_id: str, definition: dict[str, Any], *, wait_eval: bool = False
    ) -> dict[str, Any]:
        self.calls.append((agent_id, wait_eval))
        return {
            "agent_id": agent_id,
            "loaded_agent": agent_id,
            "eval_status": {
                "ready": self.ready,
                "journeys": {} if self.ready else {"jny_1": {"status": "blocked"}},
            },
        }


@pytest.mark.asyncio
async def test_publish_requires_ready_eval__AC_MPOD_08() -> None:
    defn = {"agent": {"id": "a1", "name": "A", "version": "1.0.0"}}
    repo = FakeRepo()
    await repo.save("a1", defn, "draft", status=STATUS_DRAFT)
    repo.saved.clear()

    # 评估未就绪：拒绝发布、不落 published、不清草稿
    bad_rt = FakeRuntime(ready=False)
    svc = AgentDefinitionService(repo, bad_rt)  # type: ignore[arg-type]
    with pytest.raises(PublishError) as exc:
        await svc.publish("a1")
    assert "jny_1" in exc.value.detail
    assert bad_rt.calls == [("a1@1.0.0", True)]
    assert repo.saved == []
    assert repo.statuses == []
    assert ("a1", "draft") in repo.docs

    # 评估就绪：正常发布并清 draft
    good_rt = FakeRuntime(ready=True)
    svc2 = AgentDefinitionService(repo, good_rt)  # type: ignore[arg-type]
    out = await svc2.publish("a1")
    assert out["version"] == "1.0.0"
    assert good_rt.calls == [("a1@1.0.0", True)]
    assert repo.saved and repo.saved[-1] == ("a1", "1.0.0")
    assert ("a1", "draft") in repo.deleted
    assert out["instance_id"] == "a1@1.0.0"
