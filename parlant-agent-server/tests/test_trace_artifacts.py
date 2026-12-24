"""链路 artifact 归档验收测试（docs/specs/trace-artifacts.md AC-ART-01 ~ 05）。"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.trace_artifacts import (
    ERR_INVALID,
    ERR_NOT_FOUND,
    ERR_STORAGE,
    ERR_TOO_LARGE,
    TraceArtifactError,
    TraceArtifactService,
)


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def create(self, data: dict[str, Any]) -> dict[str, Any]:
        row = dict(data)
        self.rows[row["artifact_id"]] = row
        return row

    async def get(self, artifact_id: str):
        return self.rows.get(artifact_id)

    async def list_by_trace(self, trace_id: str):
        return sorted(
            [r for r in self.rows.values() if r["trace_id"] == trace_id],
            key=lambda r: r["created_at"],
            reverse=True,
        )

    async def list_expired(self, now: datetime | None = None, limit: int = 200):
        cutoff = now or datetime.now(UTC).replace(tzinfo=None)
        return [r for r in self.rows.values() if r.get("expires_at") and r["expires_at"] < cutoff][:limit]

    async def delete(self, artifact_id: str) -> bool:
        return self.rows.pop(artifact_id, None) is not None


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.deleted: list[tuple[str, str]] = []
        self.fail_put = False
        self.fail_get = False

    def put_bytes(self, bucket: str, key: str, data: bytes, _ct: str = "") -> None:
        if self.fail_put:
            raise RuntimeError("minio down")
        self.objects[(bucket, key)] = data

    def get_bytes(self, bucket: str, key: str) -> bytes:
        if self.fail_get:
            raise RuntimeError("minio down")
        return self.objects[(bucket, key)]

    def delete_object(self, bucket: str, key: str) -> None:
        self.deleted.append((bucket, key))
        self.objects.pop((bucket, key), None)


def _service(**kw: Any):
    repo, storage = FakeRepo(), FakeStorage()
    svc = TraceArtifactService(repo, storage, "art-bucket", **kw)  # type: ignore[arg-type]
    return svc, repo, storage


@pytest.mark.asyncio
async def test_store_and_metadata_expiry__AC_ART_01() -> None:
    svc, repo, storage = _service(ttl_days=30)
    payload = {"status": "ok", "skill": "eastmoney_financial_search", "output": "中文结果" * 50}
    meta = await svc.store(
        payload,
        trace_id="trace-abc",
        kind="tool",
        name="invoke_skill",
        session_id="sess-1",
        agent_id="agent-1",
    )
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert meta["artifact_id"].startswith("art_")
    assert meta["trace_id"] == "trace-abc"
    assert meta["size"] == len(raw)
    assert meta["sha256"] == hashlib.sha256(raw).hexdigest()
    assert meta["raw_ref"] == f"/api/traces/trace-abc/artifacts/{meta['artifact_id']}"
    key = f"trace-artifacts/trace-abc/{meta['artifact_id']}.json"
    assert storage.objects[("art-bucket", key)] == raw
    row = repo.rows[meta["artifact_id"]]
    assert row["expires_at"] > row["created_at"]
    assert 29 < (row["expires_at"] - row["created_at"]).days <= 30


@pytest.mark.asyncio
async def test_store_validation_size_and_storage_failure__AC_ART_05() -> None:
    svc, repo, storage = _service(max_bytes=1024)
    with pytest.raises(TraceArtifactError) as exc:
        await svc.store({"x": "y" * 1500}, trace_id="t1", kind="tool", name="big")
    assert exc.value.status_code == 413 and exc.value.error_code == ERR_TOO_LARGE
    assert storage.objects == {} and repo.rows == {}

    for kwargs in (
        {"trace_id": "bad trace id", "kind": "tool", "name": "n"},
        {"trace_id": "t1", "kind": "other", "name": "n"},
        {"trace_id": "t1", "kind": "tool", "name": "  "},
    ):
        with pytest.raises(TraceArtifactError) as e:
            await svc.store({"a": 1}, **kwargs)
        assert e.value.status_code == 422 and e.value.error_code == ERR_INVALID

    svc2, repo2, storage2 = _service()
    storage2.fail_put = True
    with pytest.raises(TraceArtifactError) as e2:
        await svc2.store({"a": 1}, trace_id="t1", kind="tool", name="invoke_skill")
    assert e2.value.status_code == 503 and e2.value.error_code == ERR_STORAGE
    assert repo2.rows == {}


@pytest.mark.asyncio
async def test_list_get_cross_trace_and_purge__AC_ART_04() -> None:
    svc, repo, storage = _service(ttl_days=1)
    m1 = await svc.store({"a": 1}, trace_id="trace-1", kind="tool", name="invoke_skill")
    m2 = await svc.store({"b": 2}, trace_id="trace-1", kind="retriever", name="retriever:rtr_1")
    await svc.store({"c": 3}, trace_id="trace-2", kind="tool", name="tavily_search")

    listed = await svc.list("trace-1")
    assert {x["artifact_id"] for x in listed} == {m1["artifact_id"], m2["artifact_id"]}
    assert await svc.list("bad trace") == []

    meta, raw = await svc.get_content("trace-1", m1["artifact_id"])
    assert meta["name"] == "invoke_skill"
    assert json.loads(raw.decode("utf-8")) == {"a": 1}

    with pytest.raises(TraceArtifactError) as e:
        await svc.get_content("trace-2", m1["artifact_id"])
    assert e.value.status_code == 404 and e.value.error_code == ERR_NOT_FOUND

    # MinIO 读失败 → 503
    storage.fail_get = True
    with pytest.raises(TraceArtifactError) as e2:
        await svc.get_content("trace-1", m1["artifact_id"])
    assert e2.value.status_code == 503
    storage.fail_get = False

    # 过期清理：删对象 + 删行
    for row in repo.rows.values():
        row["expires_at"] = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    removed = await svc.purge_expired()
    assert removed == 3
    assert repo.rows == {}
    assert len(storage.deleted) == 3


def test_artifact_routes_auth_and_content__AC_ART_04(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers.internal import agents as internal_agents
    from app.routers.internal.artifacts import router as internal_artifacts_router
    from app.routers.traces import traces_router

    svc, _repo, _storage = _service()
    app = FastAPI()
    app.include_router(internal_artifacts_router)
    app.include_router(traces_router)
    app.state.trace_artifact_service = svc

    # 内部端点：未配置/缺失 token 拒绝
    monkeypatch.setattr(internal_agents, "get_settings", lambda: SimpleNamespace(internal_token=""))
    with TestClient(app) as client:
        body = {"trace_id": "trace-r1", "kind": "tool", "name": "invoke_skill", "payload": {"x": 1}}
        assert client.post("/api/internal/artifacts", json=body).status_code == 503
    monkeypatch.setattr(internal_agents, "get_settings", lambda: SimpleNamespace(internal_token="secret"))
    with TestClient(app) as client:
        assert client.post("/api/internal/artifacts", json=body).status_code == 401
        r = client.post(
            "/api/internal/artifacts",
            json=body,
            headers={"X-Internal-Token": "secret"},
        )
        assert r.status_code == 200
        created = r.json()
        assert created["raw_ref"].startswith("/api/traces/trace-r1/artifacts/")
        # 非法 payload 大小/trace_id 走结构化错误
        r_bad = client.post(
            "/api/internal/artifacts",
            json={**body, "trace_id": "bad trace"},
            headers={"X-Internal-Token": "secret"},
        )
        assert r_bad.status_code == 422
        assert r_bad.json()["error_code"] == ERR_INVALID

    # 外部端点：覆盖 TRACE_READ 依赖，验证列表/原文/跨 trace 404
    for route in traces_router.routes:
        if getattr(route, "path", "") in (
            "/api/traces/{trace_id}/artifacts",
            "/api/traces/{trace_id}/artifacts/{artifact_id}",
        ):
            for dep in route.dependant.dependencies:  # type: ignore[attr-defined]
                app.dependency_overrides[dep.call] = lambda: SimpleNamespace(user_id="u")
    with TestClient(app) as client:
        r_list = client.get("/api/traces/trace-r1/artifacts")
        assert r_list.status_code == 200
        assert len(r_list.json()["artifacts"]) == 1
        art_id = r_list.json()["artifacts"][0]["artifact_id"]
        r_raw = client.get(f"/api/traces/trace-r1/artifacts/{art_id}")
        assert r_raw.status_code == 200 and r_raw.json() == {"x": 1}
        assert r_raw.headers["X-Artifact-Sha256"]
        assert client.get(f"/api/traces/other/artifacts/{art_id}").status_code == 404
