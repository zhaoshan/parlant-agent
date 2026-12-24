"""平台配置（platform_settings）验收测试（docs/specs/evidence-fusion.md AC-EVID-14/16）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.authz.permissions import ALL_PERMISSIONS, SETTINGS_READ, SETTINGS_WRITE
from app.services.platform_settings import (
    ERR_CONFLICT,
    ERR_INVALID,
    ERR_NOT_FOUND,
    PlatformSettingError,
    PlatformSettingsService,
    validate_platform_value,
)


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get(self, key: str):
        return self.rows.get(key)

    async def list_all(self):
        return list(self.rows.values())

    async def create(self, key: str, value: dict[str, Any], updated_by: str | None):
        row = {"key": key, "value": value, "version": 1, "updated_by": updated_by, "updated_at": None}
        self.rows[key] = row
        return row

    async def update_atomic(self, key: str, value: dict[str, Any], expected_version: int, updated_by: str | None):
        row = self.rows.get(key)
        if not row or row["version"] != expected_version:
            return None
        row["value"] = value
        row["version"] = expected_version + 1
        row["updated_by"] = updated_by
        return row


def _svc():
    repo = FakeRepo()
    return PlatformSettingsService(repo), repo  # type: ignore[arg-type]


def test_validation_rules__AC_EVID_14() -> None:
    assert SETTINGS_WRITE in ALL_PERMISSIONS
    validate_platform_value("evidence_fusion", {})
    validate_platform_value(
        "evidence_fusion",
        {"enabled": False, "top_k": 8, "weights": {"alpha": 0.4, "beta": 0.5, "gamma": 0.1, "delta": 0}},
    )
    bad_values: list[Any] = [
        "not-dict",
        {"unknown_field": 1},
        {"top_k": 0},
        {"top_k": 21},
        {"top_k": "5"},
        {"top_k": True},
        {"min_final_score": 2},
        {"enabled": "true"},
        {"weights": {"alpha": 0.5}},
        {"weights": {"alpha": 0.5, "beta": 0.5, "gamma": 0.5, "delta": 0}},
        {"weights": {"alpha": -0.1, "beta": 0.6, "gamma": 0.5, "delta": 0}},
    ]
    for bad in bad_values:
        with pytest.raises(PlatformSettingError) as exc:
            validate_platform_value("evidence_fusion", bad)
        assert exc.value.status_code == 422 and exc.value.error_code == ERR_INVALID
    with pytest.raises(PlatformSettingError) as e:
        validate_platform_value("other_key", {})
    assert e.value.status_code == 404 and e.value.error_code == ERR_NOT_FOUND


@pytest.mark.asyncio
async def test_update_versions_and_conflict__AC_EVID_14() -> None:
    svc, repo = _svc()
    row = await svc.update("evidence_fusion", {"top_k": 5}, operator="alice")
    assert row["version"] == 1 and row["updated_by"] == "alice" and row["value"] == {"top_k": 5}

    # 无 version 或错误 version → 409
    for wrong in (None, 0, 99):
        with pytest.raises(PlatformSettingError) as exc:
            await svc.update("evidence_fusion", {"top_k": 6}, expected_version=wrong)
        assert exc.value.status_code == 409 and exc.value.error_code == ERR_CONFLICT
    assert repo.rows["evidence_fusion"]["version"] == 1

    # 正确版本更新 → version+1
    updated = await svc.update("evidence_fusion", {"top_k": 6}, expected_version=1, operator="bob")
    assert updated["version"] == 2 and updated["updated_by"] == "bob"
    # 老版本再次提交 → 409
    with pytest.raises(PlatformSettingError) as e2:
        await svc.update("evidence_fusion", {"top_k": 7}, expected_version=1)
    assert e2.value.status_code == 409
    assert (await svc.get_value("evidence_fusion")) == {"top_k": 6}


@pytest.mark.asyncio
async def test_settings_router_authz_and_internal_endpoint__AC_EVID_16(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.authz import deps as authz_deps
    from app.routers.internal import agents as internal_agents
    from app.routers.internal.settings import router as internal_settings_router
    from app.routers.settings import router as settings_router

    svc, _repo = _svc()
    app = FastAPI()
    app.include_router(settings_router)
    app.include_router(internal_settings_router)
    app.state.platform_settings_service = svc

    current_ctx = {"ctx": SimpleNamespace(user_id="u1", permissions=frozenset({SETTINGS_READ}))}
    monkeypatch.setattr(authz_deps, "get_context", lambda request: current_ctx["ctx"])

    with TestClient(app) as client:
        body = {"value": {"enabled": False}}
        # 无 SETTINGS_WRITE → 403
        r = client.put("/api/settings/evidence_fusion", json=body)
        assert r.status_code == 403

        current_ctx["ctx"] = SimpleNamespace(user_id="u1", permissions=frozenset({SETTINGS_WRITE}))
        r_ok = client.put("/api/settings/evidence_fusion", json=body)
        assert r_ok.status_code == 200
        assert r_ok.json()["version"] == 1
        # 版本冲突 → 409
        r_conflict = client.put(
            "/api/settings/evidence_fusion", json={"value": {"enabled": True}, "version": 0}
        )
        assert r_conflict.status_code == 409
        # 非法配置 → 422
        r_bad = client.put(
            "/api/settings/evidence_fusion", json={"value": {"top_k": 999}, "version": 1}
        )
        assert r_bad.status_code == 422

    # 内部端点：内部 token 鉴权 + 返回平台值
    monkeypatch.setattr(internal_agents, "get_settings", lambda: SimpleNamespace(internal_token="secret"))
    with TestClient(app) as client:
        assert client.get("/api/internal/settings/evidence_fusion").status_code == 401
        r_int = client.get(
            "/api/internal/settings/evidence_fusion", headers={"X-Internal-Token": "secret"}
        )
        assert r_int.status_code == 200
        assert r_int.json()["value"] == {"enabled": False}
        assert r_int.json()["version"] == 1
