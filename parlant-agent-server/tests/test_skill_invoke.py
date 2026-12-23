"""技能执行（invoke_skill）契约/错误码/输出处理/预检验收测试（docs/specs/skill-invoke-execution.md）。"""

import io
import time
import zipfile
from typing import Any, cast

import pytest

from app.services.skills import (
    ERR_DISABLED,
    ERR_EXIT_NONZERO,
    ERR_INTERNAL,
    ERR_INVALID_REQUEST,
    ERR_INVALID_SPEC,
    ERR_MISSING_ENV,
    ERR_NO_ENTRY,
    ERR_NO_INSTRUCTIONS,
    ERR_NOT_FOUND,
    ERR_PREFLIGHT_FAILED,
    ERR_STORAGE_UNAVAILABLE,
    ERR_TIMEOUT,
    WARN_EMPTY_OUTPUT,
    WARN_OUTPUT_TRUNCATED,
    SkillError,
    SkillService,
    _resolve_skill_spec,
    skill_preflight,
)


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _skill_zip(
    name: str,
    script: str,
    *,
    fm_extra: str = "",
    script_path: str = "scripts/query.py",
) -> bytes:
    md = f"---\nname: {name}\ndescription: 测试技能\n{fm_extra}---\n\n# {name}\n"
    return _make_zip({"SKILL.md": md.encode("utf-8"), script_path: script.encode("utf-8")})


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self._seq = 0

    async def get_by_name(self, name: str):
        return next((r for r in self.rows.values() if r.get("name") == name), None)

    async def get(self, skill_id: str):
        return self.rows.get(skill_id)

    async def list(self, *, limit: int = 100, **_kwargs):
        return list(self.rows.values())[:limit]

    async def create(self, data: dict):
        row = dict(data)
        if not row.get("id"):
            self._seq += 1
            row["id"] = f"skl_test_{self._seq}"
        self.rows[row["id"]] = row
        return row

    async def replace(self, skill_id: str, data: dict):
        row = self.rows.get(skill_id)
        if not row:
            return None
        row.update(data)
        return row


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_bytes(self, bucket: str, key: str, data: bytes, content_type: str = "") -> None:
        self.objects[(bucket, key)] = data

    def get_bytes(self, bucket: str, key: str) -> bytes:
        if (bucket, key) not in self.objects:
            raise RuntimeError(f"NoSuchKey: {key}")
        return self.objects[(bucket, key)]

    def delete_prefix(self, bucket: str, prefix: str) -> int:
        keys = [k for k in self.objects if k[0] == bucket and k[1].startswith(prefix)]
        for k in keys:
            del self.objects[k]
        return len(keys)

    def list_objects(self, bucket: str, prefix: str = "") -> list[dict]:
        return [
            {"key": k[1], "size": len(v)}
            for k, v in self.objects.items()
            if k[0] == bucket and k[1].startswith(prefix)
        ]


def _service() -> tuple[SkillService, FakeRepo, FakeStorage]:
    repo, storage = FakeRepo(), FakeStorage()
    return SkillService(cast(Any, repo), cast(Any, storage), "test-bucket"), repo, storage


def test_resolve_entry_fallback__AC_SKILLEXEC_01() -> None:
    spec = _resolve_skill_spec(["SKILL.md", "scripts/only.py"], {})
    assert spec == {
        "mode": "script",
        "entry": "scripts/only.py",
        "input_mode": "argv",
        "timeout_seconds": 30.0,
    }

    spec2 = _resolve_skill_spec(
        ["SKILL.md", "scripts/a.py", "scripts/b.py", "scripts/query.py"], {}
    )
    assert spec2["entry"] == "scripts/query.py"

    spec3 = _resolve_skill_spec(["SKILL.md", "scripts/a.py", "scripts/main.py"], {})
    assert spec3["entry"] == "scripts/main.py"

    with pytest.raises(SkillError) as exc:
        _resolve_skill_spec(["SKILL.md", "scripts/a.py", "scripts/b.py"], {})
    assert exc.value.status_code == 422 and exc.value.error_code == ERR_NO_ENTRY

    # 无脚本且无 entry 声明 → LLM 模式（合法，不抛错）
    assert _resolve_skill_spec(["SKILL.md"], {}) == {
        "mode": "llm",
        "entry": None,
        "input_mode": "argv",
        "timeout_seconds": 60.0,
    }


def test_resolve_explicit_entry_and_invalid__AC_SKILLEXEC_02() -> None:
    spec = _resolve_skill_spec(["SKILL.md", "scripts/run.py"], {"entry": "./scripts/run.py"})
    assert spec["entry"] == "scripts/run.py"

    with pytest.raises(SkillError) as exc:
        _resolve_skill_spec(["SKILL.md", "scripts/run.py"], {"entry": "scripts/missing.py"})
    assert exc.value.error_code == ERR_INVALID_SPEC and exc.value.status_code == 422

    with pytest.raises(SkillError) as exc2:
        _resolve_skill_spec(["SKILL.md", "run.txt"], {"entry": "SKILL.md"})
    assert exc2.value.error_code == ERR_INVALID_SPEC


@pytest.mark.asyncio
async def test_input_mode_argv_and_stdin__AC_SKILLEXEC_03() -> None:
    assert _resolve_skill_spec(["scripts/a.py"], {})["input_mode"] == "argv"
    assert _resolve_skill_spec(["scripts/a.py"], {"input_mode": "stdin"})["input_mode"] == "stdin"
    with pytest.raises(SkillError) as exc:
        _resolve_skill_spec(["scripts/a.py"], {"input_mode": "http"})
    assert exc.value.error_code == ERR_INVALID_SPEC

    svc, _repo, _storage = _service()
    argv_script = 'import sys\nprint("arg:" + (sys.argv[1] if len(sys.argv) > 1 else "NONE"))\n'
    await svc.import_zip(_skill_zip("argv_skill", argv_script))
    res = await svc.invoke("argv_skill", "hello world")
    assert res["status"] == "ok" and res["output"] == "arg:hello world"

    stdin_script = 'import sys\nprint("stdin:" + sys.stdin.read().strip())\n'
    await svc.import_zip(
        _skill_zip("stdin_skill", stdin_script, fm_extra="input_mode: stdin\n")
    )
    res2 = await svc.invoke("stdin_skill", "中文输入")
    assert res2["status"] == "ok" and res2["output"] == "stdin:中文输入"


@pytest.mark.asyncio
async def test_timeout_spec_and_enforcement__AC_SKILLEXEC_04() -> None:
    assert _resolve_skill_spec(["scripts/a.py"], {})["timeout_seconds"] == 30.0
    assert _resolve_skill_spec(["scripts/a.py"], {"timeout_seconds": 12})["timeout_seconds"] == 12.0
    for bad in (0, -1, 301, "abc"):
        with pytest.raises(SkillError) as exc:
            _resolve_skill_spec(["scripts/a.py"], {"timeout_seconds": bad})
        assert exc.value.error_code == ERR_INVALID_SPEC

    svc, _repo, _storage = _service()
    slow_script = 'import time\ntime.sleep(5)\nprint("late")\n'
    await svc.import_zip(
        _skill_zip("slow_skill", slow_script, fm_extra="timeout_seconds: 0.2\n")
    )
    started = time.monotonic()
    res = await svc.invoke("slow_skill", "x")
    elapsed = time.monotonic() - started
    assert res["status"] == "failed"
    assert res["error_code"] == ERR_TIMEOUT
    assert "超时" in res["error"]
    assert elapsed < 3.0


@pytest.mark.asyncio
async def test_pre_invoke_error_codes__AC_SKILLEXEC_05(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, repo, storage = _service()

    with pytest.raises(SkillError) as exc:
        await svc.invoke("  ", "x")
    assert exc.value.status_code == 422 and exc.value.error_code == ERR_INVALID_REQUEST

    with pytest.raises(SkillError) as exc2:
        await svc.invoke("no_such_skill", "x")
    assert exc2.value.status_code == 404 and exc2.value.error_code == ERR_NOT_FOUND

    await svc.import_zip(_skill_zip("disabled_skill", "print('ok')\n"))
    dis = await repo.get_by_name("disabled_skill")
    dis["status"] = "disabled"
    with pytest.raises(SkillError) as exc3:
        await svc.invoke("disabled_skill", "x")
    assert exc3.value.status_code == 409 and exc3.value.error_code == ERR_DISABLED

    env_script = "import os\nprint(os.environ.get('NEED_ENV_X', 'MISSING'))\n"
    await svc.import_zip(
        _skill_zip(
            "env_skill",
            env_script,
            fm_extra="required_env_vars:\n  - NEED_ENV_X\n",
        )
    )
    monkeypatch.delenv("NEED_ENV_X", raising=False)
    with pytest.raises(SkillError) as exc4:
        await svc.invoke("env_skill", "x")
    assert exc4.value.status_code == 422 and exc4.value.error_code == ERR_MISSING_ENV

    await svc.import_zip(_skill_zip("storage_skill", "print('ok')\n"))
    storage.objects.clear()
    with pytest.raises(SkillError) as exc5:
        await svc.invoke("storage_skill", "x")
    assert exc5.value.status_code == 503 and exc5.value.error_code == ERR_STORAGE_UNAVAILABLE


def test_internal_invoke_router_returns_error_code__AC_SKILLEXEC_05(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers.internal.agents import require_internal_token
    from app.routers.internal.skills import router as internal_skills_router

    class _RaisingSvc:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        async def invoke(self, skill: str, input: str):
            raise self._exc

    app = FastAPI()
    app.include_router(internal_skills_router)
    app.dependency_overrides[require_internal_token] = lambda: None

    app.state.skill_service = _RaisingSvc(SkillError(422, "技能缺少环境变量：X", ERR_MISSING_ENV))
    with TestClient(app) as client:
        r = client.post("/api/internal/skills/invoke", json={"skill": "a", "input": "x"})
    assert r.status_code == 422
    body = r.json()
    assert body["error_code"] == ERR_MISSING_ENV
    assert "缺少环境变量" in body["detail"]

    app.state.skill_service = _RaisingSvc(RuntimeError("boom"))
    with TestClient(app) as client:
        r2 = client.post("/api/internal/skills/invoke", json={"skill": "a", "input": "x"})
    assert r2.status_code == 500
    assert r2.json()["error_code"] == ERR_INTERNAL


@pytest.mark.asyncio
async def test_exit_nonzero_returns_stdout_and_stderr__AC_SKILLEXEC_06() -> None:
    svc, _repo, _storage = _service()
    script = (
        'import sys\n'
        'print("stdout-line")\n'
        'print("stderr-line", file=sys.stderr)\n'
        'sys.exit(3)\n'
    )
    await svc.import_zip(_skill_zip("fail_skill", script))
    res = await svc.invoke("fail_skill", "x")
    assert res["status"] == "failed"
    assert res["error_code"] == ERR_EXIT_NONZERO
    assert res["exit_code"] == 3
    assert "stdout-line" in res["stdout"]
    assert "stderr-line" in res["stderr"]
    assert "stderr: stderr-line" in res["error"]
    assert "stdout: stdout-line" in res["error"]
    assert res["error"].index("stderr:") < res["error"].index("stdout:")

    # 仅 stdout 也保留
    script2 = 'import sys\nprint("only-stdout")\nsys.exit(1)\n'
    await svc.import_zip(_skill_zip("fail_skill2", script2))
    res2 = await svc.invoke("fail_skill2", "x")
    assert res2["error_code"] == ERR_EXIT_NONZERO
    assert res2["stderr"] == ""
    assert "only-stdout" in res2["stdout"]
    assert "only-stdout" in res2["error"]


@pytest.mark.asyncio
async def test_empty_output_and_truncation_warnings__AC_SKILLEXEC_07() -> None:
    svc, _repo, _storage = _service()
    await svc.import_zip(_skill_zip("silent_skill", "pass\n"))
    res = await svc.invoke("silent_skill", "x")
    assert res["status"] == "ok"
    assert res["output"] == ""
    assert res["output_empty"] is True
    assert res["truncated"] is False
    assert WARN_EMPTY_OUTPUT in res["warnings"]

    await svc.import_zip(_skill_zip("loud_skill", 'print("x" * 33000)\n'))
    res2 = await svc.invoke("loud_skill", "x")
    assert res2["status"] == "ok"
    assert res2["truncated"] is True
    assert res2["output_empty"] is False
    assert res2["output"].endswith("…(truncated)")
    assert WARN_OUTPUT_TRUNCATED in res2["warnings"]


def test_skill_preflight_errors_and_warnings__AC_SKILLEXEC_08() -> None:
    ok_pf = skill_preflight(
        {"SKILL.md": b"---\nname: a\n---\n", "scripts/run.py": b"print(1)\n"},
        {"name": "a"},
        env={},
    )
    assert ok_pf["ok"] is True
    assert ok_pf["errors"] == []
    assert ok_pf["entry"] == "scripts/run.py"
    assert ok_pf["input_mode"] == "argv"
    assert ok_pf["timeout_seconds"] == 30.0
    assert ok_pf["scripts"] == ["scripts/run.py"]

    bad = skill_preflight(
        {
            "SKILL.md": b"",
            "scripts/a.py": b"print(1)\n",
            "scripts/b.py": b"print(2)\n",
        },
        {"input_mode": "http", "timeout_seconds": 0, "entry": "scripts/missing.py"},
        env={},
    )
    assert bad["ok"] is False
    assert any("SKILL_INVALID_SPEC" in e or "SKILL_NO_ENTRY" in e for e in bad["errors"])

    syntax = skill_preflight(
        {"SKILL.md": b"", "scripts/run.py": b"def broken(:\n"},
        {},
        env={},
    )
    assert syntax["ok"] is False
    assert any("SyntaxError" in e or "语法错误" in e for e in syntax["errors"])

    doc_only = skill_preflight({"SKILL.md": b"# doc\n"}, {}, env={})
    assert doc_only["ok"] is True
    assert doc_only["errors"] == []
    assert doc_only["warnings"] == []
    assert doc_only["mode"] == "llm"
    assert doc_only["entry"] is None
    assert doc_only["timeout_seconds"] == 60.0

    env_warn = skill_preflight(
        {"SKILL.md": b"", "scripts/run.py": b"print(1)\n"},
        {"required_env_vars": ["NEED_ENV_X"]},
        env={},
    )
    assert any("NEED_ENV_X" in w for w in env_warn["warnings"])
    env_ok = skill_preflight(
        {"SKILL.md": b"", "scripts/run.py": b"print(1)\n"},
        {"required_env_vars": ["NEED_ENV_X"]},
        env={"NEED_ENV_X": "val"},
    )
    assert not any("NEED_ENV_X" in w for w in env_ok["warnings"])


@pytest.mark.asyncio
async def test_import_zip_preflight_blocks_errors_allows_warnings__AC_SKILLEXEC_09(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, storage = FakeRepo(), FakeStorage()
    svc = SkillService(cast(Any, repo), cast(Any, storage), "test-bucket")

    broken = _skill_zip("broken_skill", "def broken(:\n")
    with pytest.raises(SkillError) as exc:
        await svc.import_zip(broken)
    assert exc.value.status_code == 422
    assert exc.value.error_code == ERR_PREFLIGHT_FAILED
    assert storage.objects == {}

    monkeypatch.delenv("NEED_ENV_Y", raising=False)
    doc_only = _make_zip(
        {
            "SKILL.md": (
                "---\nname: doc_only\ndescription: 文档型\nrequired_env_vars:\n  - NEED_ENV_Y\n---\nbody\n"
            ).encode()
        }
    )
    row = await svc.import_zip(doc_only)
    assert row["name"] == "doc_only" and row["status"] == "active"
    assert storage.objects  # 已写入

    compatible = _skill_zip("legacy_skill", 'import sys\nprint(sys.argv[1])\n')
    row2 = await svc.import_zip(compatible)
    assert row2["name"] == "legacy_skill"


@pytest.mark.asyncio
async def test_service_preflight_method__AC_SKILLEXEC_10(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEED_ENV_Z", raising=False)
    svc, _repo, _storage = _service()
    row = await svc.import_zip(
        _skill_zip(
            "pf_skill",
            'print("ok")\n',
            fm_extra="required_env_vars:\n  - NEED_ENV_Z\ninput_mode: stdin\n",
        )
    )
    res = await svc.preflight(row["id"])
    assert res["ok"] is True
    assert res["skill"] == "pf_skill"
    assert res["skill_id"] == row["id"]
    assert res["status"] == "active"
    assert res["entry"] == "scripts/query.py"
    assert res["input_mode"] == "stdin"
    assert any("NEED_ENV_Z" in w for w in res["warnings"])

    with pytest.raises(SkillError) as exc:
        await svc.preflight("skl_missing")
    assert exc.value.status_code == 404 and exc.value.error_code == ERR_NOT_FOUND


@pytest.mark.asyncio
async def test_no_script_skill_returns_llm_plan__AC_SKILLEXEC_13() -> None:
    svc, repo, _storage = _service()
    md = "---\nname: text_skill\ndescription: 文本型\n---\n\n# 流程\n1. 先分析\n2. 再输出结论\n"
    row = await svc.import_zip(_make_zip({"SKILL.md": md.encode()}))
    assert row["name"] == "text_skill"

    res = await svc.invoke("text_skill", "请分析一下")
    assert res["status"] == "requires_llm"
    assert res["mode"] == "llm"
    assert res["skill"] == "text_skill"
    assert "1. 先分析" in res["instructions"] and "2. 再输出结论" in res["instructions"]
    assert "name: text_skill" not in res["instructions"]
    assert res["input"] == "请分析一下"
    assert res["timeout_seconds"] == 60.0

    # frontmatter 可覆盖超时
    md2 = md.replace("name: text_skill", "name: text_skill2").replace(
        "description: 文本型\n", "description: 文本型\ntimeout_seconds: 45\n"
    )
    await svc.import_zip(_make_zip({"SKILL.md": md2.encode()}))
    res2 = await svc.invoke("text_skill2", "x")
    assert res2["timeout_seconds"] == 45.0

    # preflight 对无脚本技能返回 mode=llm
    pf = await svc.preflight(row["id"])
    assert pf["ok"] is True
    assert pf["mode"] == "llm"
    assert pf["entry"] is None

    # 清单里缺 SKILL.md → SKILL_NO_INSTRUCTIONS
    repo.rows["skl_bad_llm"] = {
        "id": "skl_bad_llm",
        "name": "bad_llm",
        "status": "active",
        "files": [],
        "frontmatter": {},
        "required_env_vars": [],
    }
    with pytest.raises(SkillError) as exc:
        await svc.invoke("bad_llm", "x")
    assert exc.value.status_code == 422
    assert exc.value.error_code == ERR_NO_INSTRUCTIONS
