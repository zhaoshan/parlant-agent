"""技能市场技能包解析与 zip 安全验收测试（规格：docs/specs/skills-package-parsing.md）。"""

import io
import json
import zipfile

import pytest

from app.services.skills import (
    MAX_EXTRACTED_BYTES,
    MAX_FILES,
    MAX_ZIP_BYTES,
    SkillError,
    _compact_and_truncate,
    extract_skill_zip,
    parse_skill_md,
    render_skill_md,
)


def _make_zip(entries: dict[str, bytes], *, compress: bool = False) -> bytes:
    buf = io.BytesIO()
    mode = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    with zipfile.ZipFile(buf, "w", mode) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_parse_skill_md_frontmatter_and_body__AC_SKILL_01() -> None:
    text = "---\nname: demo\ndescription: 描述\n---\n\n# 标题\n正文内容\n"
    fm, body = parse_skill_md(text)
    assert fm["name"] == "demo"
    assert fm["description"] == "描述"
    assert "# 标题" in body and "正文内容" in body
    assert "name: demo" not in body

    # 无 frontmatter → 返回 ({}, 全文)
    plain = "# 仅是 Markdown\nhello"
    fm2, body2 = parse_skill_md(plain)
    assert fm2 == {}
    assert body2 == plain

    # UTF-8 BOM 被剥离
    fm3, _ = parse_skill_md("﻿---\nname: bom\n---\nbody")
    assert fm3["name"] == "bom"


def test_parse_skill_md_invalid_and_empty_frontmatter__AC_SKILL_02() -> None:
    with pytest.raises(SkillError) as exc:
        parse_skill_md("---\nname: [unclosed\n---\nbody")
    assert exc.value.status_code == 422

    with pytest.raises(SkillError) as exc2:
        parse_skill_md("---\n- a\n- b\n---\nbody")
    assert exc2.value.status_code == 422

    fm, body = parse_skill_md("---\n\n---\nbody")
    assert fm == {}
    assert "body" in body


def test_extract_root_and_wrapped_layouts__AC_SKILL_03() -> None:
    # 根目录布局：保留全部文件
    root_zip = _make_zip({"SKILL.md": b"# md", "scripts/run.py": b"print(1)"})
    files = extract_skill_zip(root_zip)
    assert set(files) == {"SKILL.md", "scripts/run.py"}
    assert files["SKILL.md"] == b"# md"

    # 单一顶层目录包裹：剥掉前缀，包裹外的文件丢弃
    wrapped = _make_zip(
        {
            "my-skill/SKILL.md": b"# md",
            "my-skill/scripts/run.py": b"print(1)",
            "outside.txt": b"drop me",
        }
    )
    files2 = extract_skill_zip(wrapped)
    assert set(files2) == {"SKILL.md", "scripts/run.py"}
    assert files2["scripts/run.py"] == b"print(1)"

    # SKILL.md 不区分大小写；多候选时取最浅路径
    ci = _make_zip({"my-skill/skill.md": b"# md", "my-skill/a.txt": b"x"})
    files3 = extract_skill_zip(ci)
    assert set(files3) == {"skill.md", "a.txt"}

    shallow = _make_zip({"SKILL.md": b"root", "sub/SKILL.md": b"nested"})
    files4 = extract_skill_zip(shallow)
    assert files4["SKILL.md"] == b"root"


def test_extract_invalid_inputs__AC_SKILL_04() -> None:
    with pytest.raises(SkillError) as exc:
        extract_skill_zip(b"")
    assert exc.value.status_code == 400

    with pytest.raises(SkillError) as exc2:
        extract_skill_zip(b"this is not a zip file")
    assert exc2.value.status_code == 422

    no_md = _make_zip({"README.md": b"no skill here"})
    with pytest.raises(SkillError) as exc3:
        extract_skill_zip(no_md)
    assert exc3.value.status_code == 422


def test_extract_rejects_traversal_and_skips_metadata__AC_SKILL_05() -> None:
    traversal = _make_zip({"SKILL.md": b"# md", "../evil.txt": b"x"})
    with pytest.raises(SkillError) as exc:
        extract_skill_zip(traversal)
    assert exc.value.status_code == 422

    absolute = _make_zip({"SKILL.md": b"# md", "/etc/passwd": b"x"})
    with pytest.raises(SkillError) as exc2:
        extract_skill_zip(absolute)
    assert exc2.value.status_code == 422

    # 反斜杠归一化、前导 ./ 剥离、打包元数据跳过
    meta = _make_zip(
        {
            "./SKILL.md": b"# md",
            "sub\\file.txt": b"content",
            "__MACOSX/._SKILL.md": b"junk",
            ".DS_Store": b"junk",
            "Thumbs.db": b"junk",
            "dir/.DS_Store": b"junk",
        }
    )
    files = extract_skill_zip(meta)
    assert set(files) == {"SKILL.md", "sub/file.txt"}
    assert files["sub/file.txt"] == b"content"


def test_extract_size_and_count_limits__AC_SKILL_06() -> None:
    # 上传 zip 原始大小超限
    with pytest.raises(SkillError) as exc:
        extract_skill_zip(b"0" * (MAX_ZIP_BYTES + 1))
    assert exc.value.status_code == 413

    # 文件数超限（SKILL.md + 其余 = MAX_FILES + 1）
    entries = {"SKILL.md": b"# md"}
    for i in range(MAX_FILES):
        entries[f"f{i}.txt"] = b"x"
    with pytest.raises(SkillError) as exc2:
        extract_skill_zip(_make_zip(entries))
    assert exc2.value.status_code == 413

    # 恰好 MAX_FILES 个文件应通过
    ok_entries = {"SKILL.md": b"# md"}
    for i in range(MAX_FILES - 1):
        ok_entries[f"f{i}.txt"] = b"x"
    assert len(extract_skill_zip(_make_zip(ok_entries))) == MAX_FILES

    # 单文件解压后超限（用零压缩，避免 zip 原始体积超限）
    big_single = _make_zip(
        {"SKILL.md": b"# md", "big.bin": b"\0" * (MAX_EXTRACTED_BYTES + 1)},
        compress=True,
    )
    assert len(big_single) <= MAX_ZIP_BYTES
    with pytest.raises(SkillError) as exc3:
        extract_skill_zip(big_single)
    assert exc3.value.status_code == 413

    # 解压后总大小超限（每文件未超单文件上限，总和超限）
    chunk = b"\0" * (MAX_EXTRACTED_BYTES // 2 + 1024)
    big_total = _make_zip({"SKILL.md": b"# md", "a.bin": chunk, "b.bin": chunk}, compress=True)
    assert len(big_total) <= MAX_ZIP_BYTES
    with pytest.raises(SkillError) as exc4:
        extract_skill_zip(big_total)
    assert exc4.value.status_code == 413


def test_compact_and_truncate__AC_SKILL_07() -> None:
    text, truncated = _compact_and_truncate('{\n  "a": 1,\n  "b": "中文"\n}')
    assert text == '{"a":1,"b":"中文"}'
    assert truncated is False

    # JSON 超长：返回合法 JSON（_truncated + preview），不截断成残缺 JSON
    json_text = json.dumps({"data": "x" * 50}, ensure_ascii=False)
    compact = json.dumps(json.loads(json_text), ensure_ascii=False, separators=(",", ":"))
    out, truncated2 = _compact_and_truncate(json_text, max_chars=20)
    assert truncated2 is True
    parsed = json.loads(out)
    assert parsed["_truncated"] is True
    assert parsed["preview"] == compact[:20]

    # 非 JSON 超长：截断并追加后缀
    long_text, truncated3 = _compact_and_truncate("x" * 30, max_chars=10)
    assert truncated3 is True
    assert long_text == "x" * 10 + "…(truncated)"

    raw, truncated4 = _compact_and_truncate("  not json at all  ", max_chars=100)
    assert raw == "not json at all"
    assert truncated4 is False


def test_render_skill_md_roundtrip__AC_SKILL_08() -> None:
    md = render_skill_md("demo_skill", "技能描述", "第一行说明\n第二行说明")
    fm, body = parse_skill_md(md)
    assert fm == {"name": "demo_skill", "description": "技能描述"}
    assert "第一行说明" in body and "第二行说明" in body

    md2 = render_skill_md("no_body", "无正文")
    fm2, body2 = parse_skill_md(md2)
    assert fm2 == {"name": "no_body", "description": "无正文"}
    assert body2.strip() == ""
