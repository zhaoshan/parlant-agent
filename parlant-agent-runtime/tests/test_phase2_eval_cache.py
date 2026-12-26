"""Phase 2 共享评估缓存 / 草稿命名空间 / 共享 eval_status 验收测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.patches.eval_cache_namespace import eval_cache_namespace, scoped_cache_key
from app.services import eval_cache_sync, eval_status


class _FakeCollection:
    def __init__(self, docs: list[dict[str, Any]] | None = None) -> None:
        self.documents = list(docs or [])
        self.flushed = 0
        self._lock = SimpleNamespace(writer_lock=_AsyncNull())
        self._database = SimpleNamespace(flush=self._flush)

    async def _flush(self) -> None:
        self.flushed += 1


class _AsyncNull:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> None:
        return None


def _fake_server(gl: list[dict[str, Any]], jn: list[dict[str, Any]]) -> Any:
    return SimpleNamespace(
        _evaluator=SimpleNamespace(
            _guideline_collection=_FakeCollection(gl),
            _journey_collection=_FakeCollection(jn),
        )
    )


def test_draft_cache_namespace_and_redis_roundtrip__AC_MPOD_17() -> None:
    with eval_cache_namespace(""):
        assert scoped_cache_key("abc") == "abc"
    with eval_cache_namespace("draft:a1:fp1"):
        assert scoped_cache_key("abc") == "draft:a1:fp1:abc"
    with eval_cache_namespace("draft:a1:fp2"):
        assert scoped_cache_key("abc") == "draft:a1:fp2:abc"


@pytest.mark.asyncio
async def test_shared_cache_pull_and_upload__AC_MPOD_16(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _fake_server(
        [{"id": "g1", "properties": {"x": 1}}],
        [{"id": "j1", "node_properties": {}}],
    )
    snapshot = eval_cache_sync.collect_published_snapshot(server)
    assert [d["id"] for d in snapshot["guidelines"]] == ["g1"]

    # 草稿条目必须被上传快照过滤
    server._evaluator._guideline_collection.documents.append(
        {"id": "draft:a1:fp:g2", "properties": {}}
    )
    snapshot2 = eval_cache_sync.collect_published_snapshot(server)
    assert all(not d["id"].startswith("draft:") for d in snapshot2["guidelines"])

    # 拉取快照合并入本地（去重、幂等）
    result = await eval_cache_sync.apply_snapshot(
        server, {"guidelines": [{"id": "g1", "properties": {"x": 2}}, {"id": "g3"}], "journeys": []}
    )
    assert result["guidelines"] == 1
    ids = [d["id"] for d in server._evaluator._guideline_collection.documents]
    assert ids.count("g1") == 1
    assert "g3" in ids


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int = 0) -> None:
        self.store[key] = value

    async def delete(self, key: str) -> None:
        self.store.pop(key, None)


@pytest.mark.asyncio
async def test_draft_redis_cache_roundtrip__AC_MPOD_17(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(eval_cache_sync, "_get_redis", lambda: _async_return(fake))
    server = _fake_server([], [])
    server._evaluator._guideline_collection.documents.extend(
        [
            {"id": "draft:a1:fp1:g1", "properties": {"ok": True}},
            {"id": "published_g2", "properties": {}},
        ]
    )
    saved = await eval_cache_sync.save_draft_cache(server, "a1", "fp1")
    assert saved == 1
    key = "parlant:eval:draft:a1:fp1"
    assert key in fake.store
    payload = json.loads(fake.store[key])
    assert [d["id"] for d in payload["guidelines"]] == ["draft:a1:fp1:g1"]

    server2 = _fake_server([], [])
    loaded = await eval_cache_sync.load_draft_cache(server2, "a1", "fp1")
    assert loaded == {"guidelines": 1, "journeys": 0}
    assert server2._evaluator._guideline_collection.documents[0]["id"] == "draft:a1:fp1:g1"


async def _async_return(value: Any) -> Any:
    return value


@pytest.mark.asyncio
async def test_eval_status_shared_merge__AC_MPOD_18(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(eval_status, "_SHARED_REDIS", fake)
    instance = "a1@9.9.9"
    eval_status.drop_instance(instance)
    # 共享态（其他 pod 写入）：completed
    await fake.set(
        f"parlant:eval:status:{instance}",
        json.dumps(
            {
                "agent_id": instance,
                "loaded": True,
                "journeys": {"j1": {"status": "completed", "issues": [], "detail": ""}},
            }
        ),
    )
    # 本地未加载该实例 → 读取共享态应 ready=true / loaded=true
    st = await eval_status.get_status_shared(instance)
    assert st["loaded"] is True and st["ready"] is True

    # 本地处于 pending（评估中）不应覆盖共享 completed
    eval_status.mark_all_pending(instance, ["j1"])
    await eval_status.persist_instance(instance)
    st2 = await eval_status.get_status_shared(instance)
    assert st2["journeys"]["j1"]["status"] == "completed"
    assert st2["ready"] is True

    # 卸载清理共享状态
    await eval_status.drop_instance_shared(instance)
    eval_status.drop_instance(instance)
    st3 = await eval_status.get_status_shared(instance)
    assert st3["loaded"] is False and st3["ready"] is False
    monkeypatch.setattr(eval_status, "_SHARED_REDIS", None)
