"""技能作用域（agent / system）验收测试（docs/specs/skill-scope-system.md）。"""

import io
import zipfile
from typing import Any, cast

import pytest

from app.services.skills import (
    ERR_INVALID_REQUEST,
    ERR_NOT_AGENT_ACCESSIBLE,
    SkillError,
    SkillService,
)


def _zip(name: str, script: str = "print('ok')\n") -> bytes:
    md = f"---\nname: {name}\ndescription: scope 测试\n---\n\n# {name}\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SKILL.md", md.encode("utf-8"))
        zf.writestr("scripts/query.py", script.encode("utf-8"))
    return buf.getvalue()


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get_by_name(self, name: str):
        return next((r for r in self.rows.values() if r.get("name") == name), None)

    async def get(self, sid: str):
        return self.rows.get(sid)

    async def list(self, *, limit: int = 100, scope: str | None = None, **_kw):
        rows = list(self.rows.values())
        if scope:
            rows = [r for r in rows if r.get("scope") == scope]
        return rows[:limit]

    async def create(self, data: dict):
        row = {**data, "id": data.get("id") or f"skl_{len(self.rows) + 1}"}
        self.rows[row["id"]] = row
        return row

    async def replace(self, sid: str, data: dict):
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


def _service():
    repo, storage = FakeRepo(), FakeStorage()
    return SkillService(cast(Any, repo), cast(Any, storage), "b"), repo, storage


@pytest.mark.asyncio
async def test_default_scope_is_agent__AC_SCOPE_01() -> None:
    svc, _repo, _storage = _service()
    row = await svc.import_zip(_zip("agent_skill"))
    assert row["scope"] == "agent"
    manual = await svc.create_manual(name="manual_skill", description="d", instructions="i")
    assert manual["scope"] == "agent"


@pytest.mark.asyncio
async def test_system_scope_stored_and_filterable__AC_SCOPE_02() -> None:
    svc, _repo, _storage = _service()
    row = await svc.import_zip(_zip("sys_skill"), scope="system", source="preset", preset=True)
    assert row["scope"] == "system"
    await svc.import_zip(_zip("normal_skill"))
    detail = await svc.get(row["id"])
    assert detail["scope"] == "system"
    only_sys = await svc.list(scope="system")
    only_agent = await svc.list(scope="agent")
    assert {s["name"] for s in only_sys["skills"]} == {"sys_skill"}
    assert {s["name"] for s in only_agent["skills"]} == {"normal_skill"}


@pytest.mark.asyncio
async def test_system_skill_not_callable_by_agent_tool__AC_SCOPE_03() -> None:
    svc, _repo, _storage = _service()
    await svc.import_zip(_zip("sys_skill"), scope="system", source="preset", preset=True)
    with pytest.raises(SkillError) as exc:
        await svc.invoke("sys_skill", "hello")
    assert exc.value.status_code == 403
    assert exc.value.error_code == ERR_NOT_AGENT_ACCESSIBLE

    await svc.import_zip(_zip("agent_skill", "import sys\nprint('arg:' + sys.argv[1])\n"))
    res = await svc.invoke("agent_skill", "hi")
    assert res["status"] == "ok" and res["output"] == "arg:hi"


@pytest.mark.asyncio
async def test_invalid_scope_rejected__AC_SCOPE_04() -> None:
    svc, _repo, _storage = _service()
    with pytest.raises(SkillError) as exc:
        await svc.import_zip(_zip("bad_scope_skill"), scope="global")
    assert exc.value.status_code == 422 and exc.value.error_code == ERR_INVALID_REQUEST
    with pytest.raises(SkillError) as exc2:
        await svc.create_manual(name="bad_manual_scope", scope="tenant")
    assert exc2.value.status_code == 422 and exc2.value.error_code == ERR_INVALID_REQUEST


@pytest.mark.asyncio
async def test_get_system_skill_text_only_system__AC_SCOPE_05() -> None:
    svc, _repo, _storage = _service()
    await svc.import_zip(
        _zip("sys_skill"),
        scope="system",
        source="preset",
        preset=True,
    )
    text = await svc.get_system_skill_text("sys_skill")
    assert text is not None and "scope 测试" in text
    await svc.import_zip(_zip("agent_skill"))
    assert await svc.get_system_skill_text("agent_skill") is None
    assert await svc.get_system_skill_text("missing_skill") is None
