"""技能 evidence_fusion 配置验收测试（docs/specs/evidence-fusion.md AC-EVID-26）。"""

from __future__ import annotations

import io
import zipfile
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.authz.permissions import AGENT_BUILD
from app.services.skills import SkillError, SkillService


def _zip(name: str, script: str = "print('ok')\n", *, with_script: bool = True) -> bytes:
    md = f"---\nname: {name}\ndescription: evidence fusion 测试\n---\n\n# {name}\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SKILL.md", md.encode("utf-8"))
        if with_script:
            zf.writestr("scripts/query.py", script.encode("utf-8"))
    return buf.getvalue()


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self._seq = 0

    async def get_by_name(self, name: str):
        return next((r for r in self.rows.values() if r.get("name") == name), None)

    async def get(self, sid: str):
        return self.rows.get(sid)

    async def list(self, *, limit: int = 100, **_kw):
        return list(self.rows.values())[:limit]

    async def create(self, data: dict[str, Any]):
        self._seq += 1
        row = {"evidence_fusion": False, "files": [], "output_contract": None, **data}
        row.setdefault("id", f"skl_{self._seq}")
        self.rows[row["id"]] = row
        return row

    async def replace(self, sid: str, data: dict[str, Any]):
        self.rows[sid].update(data)
        return self.rows[sid]

    async def update(self, sid: str, data: dict[str, Any]):
        if sid not in self.rows:
            return None
        self.rows[sid].update(data)
        return self.rows[sid]


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_bytes(self, bucket: str, key: str, data: bytes, _ct: str = "") -> None:
        self.objects[(bucket, key)] = data

    def get_bytes(self, bucket: str, key: str) -> bytes:
        return self.objects[(bucket, key)]

    def delete_prefix(self, bucket: str, prefix: str) -> int:
        keys = [k for k in self.objects if k[0] == bucket and k[1].startswith(prefix)]
        for k in keys:
            del self.objects[k]
        return len(keys)


def _service() -> tuple[SkillService, FakeRepo]:
    repo, storage = FakeRepo(), FakeStorage()
    return SkillService(cast(Any, repo), cast(Any, storage), "b"), repo


@pytest.mark.asyncio
async def test_skill_evidence_fusion_flag_lifecycle__AC_EVID_26() -> None:
    svc, _repo = _service()
    # 默认完整保留（evidence_fusion=false）
    plain = await svc.import_zip(_zip("plain_skill"))
    assert plain["evidence_fusion"] is False
    res_plain = await svc.invoke("plain_skill", "x")
    assert res_plain["status"] == "ok" and res_plain["evidence_fusion"] is False

    # 显式开启：invoke 结果携带标志供 runtime 判定融合
    fused = await svc.import_zip(_zip("eastmoney_financial_search"), evidence_fusion=True)
    assert fused["evidence_fusion"] is True
    res_fused = await svc.invoke("eastmoney_financial_search", "x")
    assert res_fused["evidence_fusion"] is True
    assert "output" in res_fused

    # 文本型技能（LLM plan）同样透传标志
    plan_skill = await svc.import_zip(
        _zip("text_fused_skill", with_script=False), evidence_fusion=True
    )
    assert plan_skill["evidence_fusion"] is True
    plan = await svc.invoke("text_fused_skill", "问题")
    assert plan["status"] == "requires_llm" and plan["evidence_fusion"] is True

    # 元数据编辑可切换开关（非预置技能）
    updated = await svc.update(plain["id"], evidence_fusion=True)
    assert updated["evidence_fusion"] is True
    assert (await svc.invoke("plain_skill", "x"))["evidence_fusion"] is True
    updated2 = await svc.update(plain["id"], evidence_fusion=False)
    assert updated2["evidence_fusion"] is False

    # 预置技能只读：不允许通过元数据更新改配置
    preset = await svc.import_zip(
        _zip("preset_skill"), source="preset", preset=True, evidence_fusion=True
    )
    assert preset["evidence_fusion"] is True
    with pytest.raises(SkillError) as exc:
        await svc.update(preset["id"], evidence_fusion=False)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_overwrite_import_preserves_or_sets_evidence_fusion__AC_EVID_26() -> None:
    svc, _repo = _service()
    row = await svc.import_zip(_zip("reimport_skill"), evidence_fusion=True)
    assert row["evidence_fusion"] is True
    # overwrite 未显式指定时保留原值
    kept = await svc.import_zip(_zip("reimport_skill"), overwrite=True)
    assert kept["evidence_fusion"] is True
    # 显式 false 可关闭
    off = await svc.import_zip(_zip("reimport_skill"), overwrite=True, evidence_fusion=False)
    assert off["evidence_fusion"] is False


def test_skill_update_router_accepts_evidence_fusion__AC_EVID_26(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.authz import deps as authz_deps
    from app.routers.skills import skills_router

    captured: dict[str, Any] = {}

    class FakeSvc:
        async def update(self, skill_id: str, **kwargs: Any) -> dict[str, Any]:
            captured["skill_id"] = skill_id
            captured.update(kwargs)
            return {"id": skill_id, "evidence_fusion": kwargs.get("evidence_fusion")}

    app = FastAPI()
    app.include_router(skills_router)
    app.state.skill_service = FakeSvc()
    monkeypatch.setattr(
        authz_deps,
        "get_context",
        lambda request: SimpleNamespace(user_id="u1", permissions=frozenset({AGENT_BUILD})),
    )
    with TestClient(app) as client:
        r = client.put("/api/skills/skl_1", json={"evidence_fusion": True})
    assert r.status_code == 200
    assert captured["skill_id"] == "skl_1"
    assert captured["evidence_fusion"] is True
    assert r.json()["evidence_fusion"] is True
