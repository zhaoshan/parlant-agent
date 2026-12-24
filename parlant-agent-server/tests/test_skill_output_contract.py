"""技能输出契约与采集层结构化截断验收测试（docs/specs/evidence-fusion.md AC-EVID-05 / AC-EVID-17）。"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any, cast

import pytest

from app.services.skill_contract import (
    ContractError,
    check_sample_output,
    resolve_output_contract,
    validate_output_contract,
)
from app.services.skills import (
    ERR_INVALID_SPEC,
    ERR_PREFLIGHT_FAILED,
    SkillError,
    SkillService,
    _compact_and_truncate,
)


def _zip(entries: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return buf.getvalue()


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get_by_name(self, name: str):
        return next((r for r in self.rows.values() if r.get("name") == name), None)

    async def get(self, sid: str):
        return self.rows.get(sid)

    async def list(self, *, limit: int = 100, **_kw):
        return list(self.rows.values())[:limit]

    async def create(self, data: dict[str, Any]):
        row = dict(data)
        if not row.get("id"):
            row["id"] = f"skl_{len(self.rows) + 1}"
        self.rows[row["id"]] = row
        return row

    async def replace(self, sid: str, data: dict[str, Any]):
        self.rows[sid].update(data)
        return self.rows[sid]

    async def set_output_contract(self, sid: str, contract: dict[str, Any] | None):
        if sid not in self.rows:
            return None
        self.rows[sid]["output_contract"] = contract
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


def _contract_yaml() -> str:
    return (
        "output_contract:\n"
        "  contract_version: '1.0'\n"
        "  format: json\n"
        "  adapter:\n"
        "    items_pointer: /data/list\n"
        "    fields:\n"
        "      title: [title, stockName]\n"
        "      content: [content, summary]\n"
        "      url: [url, jumpUrl]\n"
        "      published_at: publishTime\n"
        "  output_sample:\n"
        "    data:\n"
        "      list:\n"
        "        - title: 公告A\n"
        "          content: 内容A\n"
        "          stockName: 平安银行\n"
        "          publishTime: '2026-04-24'\n"
    )


def test_contract_validation_and_sample_check__AC_EVID_05() -> None:
    good = {
        "contract_version": "1.0",
        "format": "json",
        "schema": {"type": "object", "properties": {"results": {"type": "array"}}, "required": ["results"]},
        "adapter": {"items_pointer": "/data/list", "fields": {"content": ["content", "summary"]}},
    }
    assert validate_output_contract(good) == []

    bad_cases = [
        "not-a-dict",
        {"format": "xml"},
        {"schema": {"type": 3}},
        {"schema": {"type": "object", "required": "results"}},
        {"adapter": "x"},
        {"adapter": {"items_pointer": "data/list"}},
        {"adapter": {"fields": {"content": ""}}},
        {"adapter": {"fields": {"content": []}}},
    ]
    for bad in bad_cases:
        assert validate_output_contract(bad), f"应拒绝非法契约: {bad}"

    with pytest.raises(ContractError):
        resolve_output_contract({"output_contract": {"format": "bad"}}, {})
    assert resolve_output_contract({}, {}) is None

    # 样本契约测试：合法 / 非法 JSON / 指针缺失 / 字段别名
    sample_ok = json.dumps(
        {"data": {"list": [{"stockName": "A", "summary": "摘要", "publishTime": "2026-04-24"}]}}
    )
    chk = check_sample_output(good, sample_ok)
    assert chk["ok"] is True and chk["item_count"] == 1

    chk_bad_json = check_sample_output(good, "{not json")
    assert chk_bad_json["ok"] is False and "合法 JSON" in chk_bad_json["error"]

    no_pointer = check_sample_output(good, json.dumps({"data": {"other": []}}))
    assert no_pointer["ok"] is False

    text_contract = {"format": "text"}
    assert check_sample_output(text_contract, "任意文本")["ok"] is True
    assert check_sample_output(text_contract, "  ")["item_count"] == 0


@pytest.mark.asyncio
async def test_contract_import_preflight_and_invoke__AC_EVID_05() -> None:
    svc, _repo, _storage = _service()
    script = (
        "import json\n"
        "print(json.dumps({'data': {'list': ["
        "{'title': '新闻1', 'content': '内容1', 'url': 'https://x/1', 'score': 0.9},"
        "{'title': '新闻2', 'content': '内容2', 'url': 'https://x/2'}"
        "]}}, ensure_ascii=False))\n"
    )
    md = (
        "---\nname: contract_skill\ndescription: 契约技能\n"
        "output_contract:\n"
        "  format: json\n"
        "  adapter:\n"
        "    items_pointer: /data/list\n"
        "    fields:\n"
        "      title: title\n"
        "      content: content\n"
        "      url: url\n"
        "output_sample:\n"
        "  data:\n"
        "    list:\n"
        "      - {title: t, content: c}\n"
        "---\n\n# 说明\n"
    )
    row = await svc.import_zip(
        _zip({"SKILL.md": md, "scripts/query.py": script, "samples/sample.json": json.dumps({"data": {"list": [{"title": "t", "content": "c"}]}})})
    )
    assert row["output_contract"]["format"] == "json"
    res = await svc.invoke("contract_skill", "x")
    assert res["status"] == "ok"
    assert res["output_contract"]["adapter"]["items_pointer"] == "/data/list"
    pf = await svc.preflight(row["id"])
    assert pf["ok"] is True
    assert pf["output_contract"] is not None
    assert len(pf["contract_checks"]) >= 2
    assert all(c["ok"] for c in pf["contract_checks"])

    # 无契约老技能：向后兼容（不返回 output_contract）
    old_md = "---\nname: legacy_no_contract\ndescription: 老技能\n---\nbody\n"
    await svc.import_zip(_zip({"SKILL.md": old_md, "scripts/query.py": "print('hello')\n"}))
    old_res = await svc.invoke("legacy_no_contract", "x")
    assert old_res["status"] == "ok"
    assert "output_contract" not in old_res
    old_row = await _repo.get_by_name("legacy_no_contract")
    assert old_row["output_contract"] is None


@pytest.mark.asyncio
async def test_invalid_contract_and_failed_sample_block_import__AC_EVID_05() -> None:
    svc, _repo, storage = _service()
    bad_md = (
        "---\nname: bad_contract\ndescription: 非法契约\n"
        "output_contract:\n  format: xml\n---\nbody\n"
    )
    with pytest.raises(SkillError) as exc:
        await svc.import_zip(_zip({"SKILL.md": bad_md, "scripts/q.py": "print('ok')\n"}))
    assert exc.value.status_code == 422
    assert exc.value.error_code == ERR_PREFLIGHT_FAILED
    assert ERR_INVALID_SPEC in exc.value.detail
    assert storage.objects == {}

    bad_sample_md = (
        "---\nname: bad_sample\ndescription: 样本不符\n"
        "output_contract:\n  format: json\n  adapter: {items_pointer: /data/list}\n"
        "output_sample: \"{not json\"\n---\nbody\n"
    )
    with pytest.raises(SkillError) as exc2:
        await svc.import_zip(_zip({"SKILL.md": bad_sample_md, "scripts/q.py": "print('ok')\n"}))
    assert exc2.value.status_code == 422
    assert ERR_INVALID_SPEC in exc2.value.detail


@pytest.mark.asyncio
async def test_llm_plan_carries_output_contract__AC_EVID_05() -> None:
    svc, _repo, _storage = _service()
    md = (
        "---\nname: text_contract_skill\ndescription: 文本契约\n"
        "output_contract:\n  format: text\n---\n\n按步骤输出文本\n"
    )
    await svc.import_zip(_zip({"SKILL.md": md}))
    res = await svc.invoke("text_contract_skill", "问题")
    assert res["status"] == "requires_llm"
    assert res["output_contract"] == {"format": "text"}


@pytest.mark.asyncio
async def test_large_json_structural_truncation_preserves_items__AC_EVID_17() -> None:
    # 采集层：合法大 JSON（>8KB）不应被换成 preview 文本，保留对象数组；超 256KB 才结构化截断
    items = [{"title": f"t{i}", "content": "内容" * 40, "url": f"https://x/{i}"} for i in range(500)]
    payload = json.dumps({"results": items}, ensure_ascii=False)
    assert len(payload) > 8000
    out, truncated = _compact_and_truncate(payload)
    assert truncated is False
    parsed = json.loads(out)
    assert len(parsed["results"]) == 500

    out2, truncated2 = _compact_and_truncate(payload, max_chars=2000)
    assert truncated2 is True
    parsed2 = json.loads(out2)
    assert parsed2["_truncated"] is True
    assert parsed2["_omitted_count"] > 0
    assert 0 < len(parsed2["results"]) < 500
    assert parsed2["results"][0]["title"] == "t0"
    assert "_preview" not in parsed2 and "preview" not in parsed2

    # 顶层数组也能结构化截断
    out3, truncated3 = _compact_and_truncate(json.dumps(items, ensure_ascii=False), max_chars=1500)
    assert truncated3 is True
    parsed3 = json.loads(out3)
    assert parsed3["_truncated"] is True and isinstance(parsed3["items"], list)

    # 执行器：长 JSON 注入结果完整保留，不被 8KB 截断
    svc, _repo, _storage = _service()
    script = f"print({payload!r})\n"
    await svc.import_zip(_zip({"SKILL.md": "---\nname: big_json\ndescription: 大JSON\n---\n", "scripts/query.py": script}))
    res = await svc.invoke("big_json", "x")
    assert res["status"] == "ok"
    assert res["truncated"] is False
    parsed_res = json.loads(res["output"])
    assert len(parsed_res["results"]) == 500


@pytest.mark.asyncio
async def test_update_contract_and_preview__AC_EVID_24() -> None:
    from app.services.skill_contract import preview_skill_output

    svc, repo, _storage = _service()
    md = "---\nname: edit_contract\ndescription: 可编辑契约\n---\n"
    await svc.import_zip(
        _zip({"SKILL.md": md, "scripts/query.py": "import json; print(json.dumps({'results':[{'title':'t','content':'c'}]}))\n"})
    )
    row = await repo.get_by_name("edit_contract")
    contract = {
        "contract_version": "1.0",
        "format": "json",
        "adapter": {"items_pointer": "/results", "fields": {"title": "title", "content": "content"}},
    }
    updated = await svc.update_output_contract(row["id"], contract)
    assert updated["output_contract"] == contract
    inv = await svc.invoke("edit_contract", "x")
    assert inv["output_contract"] == contract

    preview = await svc.preview_output(row["id"], inv["output"])
    assert preview["ok"] is True
    assert preview["parse_mode"] == "contract"
    assert preview["item_count"] == 1
    assert preview["items"][0]["title"] == "t"
    assert preview["items"][0]["content_preview"] == "c"

    # 清除契约
    cleared = await svc.update_output_contract(row["id"], None)
    assert cleared["output_contract"] is None

    # 预置技能禁止修改
    preset = await svc.import_zip(
        _zip({"SKILL.md": "---\nname: preset_contract_writer\ndescription: p\n---\n", "scripts/q.py": "print('{}')\n"}),
        source="preset",
        preset=True,
    )
    with pytest.raises(SkillError) as exc:
        await svc.update_output_contract(preset["id"], contract)
    assert exc.value.status_code == 403

    # 非法契约
    with pytest.raises(SkillError) as exc2:
        await svc.update_output_contract(row["id"], {"format": "xml"})
    assert exc2.value.status_code == 422 and exc2.value.error_code == ERR_INVALID_SPEC

    # 预览函数：通用 JSON / 文本 / 非法 JSON / 缺 content 拒绝
    gen = preview_skill_output(None, json.dumps({"data": [{"title": "a", "content": "b"}, None, {"only": {"x": 1}}]}))
    assert gen["ok"] is True and gen["parse_mode"] == "generic"
    assert gen["item_count"] == 3 and gen["rejected_count"] == 2
    assert len(gen["items"]) == 1
    txt = preview_skill_output({"format": "text"}, "第一段\n\n第二段")
    assert txt["parse_mode"] == "text" and txt["item_count"] == 2
    bad = preview_skill_output(None, "not json")
    assert bad["ok"] is False and bad["parse_mode"] == "raw"
