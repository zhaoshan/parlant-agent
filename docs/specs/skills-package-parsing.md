# 技能市场：技能包解析与 zip 安全校验（存量能力补规格）

- **需求范围**：功能主路径 / 边界条件 / 错误处理 / 安全（zip 路径穿越与 zip bomb）
- **规格来源**：`docs/03-production/09-技能市场设计.md`；`parlant-agent-server/app/services/skills.py`
- **被测对象**：`parse_skill_md`、`render_skill_md`、`extract_skill_zip`、`_compact_and_truncate`
- **说明**：追溯验收标准（characterization spec），不改变现有行为。

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-SKILL-01 | 功能主路径 | WHEN 输入含合法 YAML frontmatter 的 SKILL.md，THE SYSTEM SHALL 返回 `(frontmatter dict, 正文)`；无 frontmatter 时返回 `({}, 全文)`；输入带 UTF-8 BOM 时 SHALL 先剥离 BOM | `tests/test_skills_zip.py::test_parse_skill_md_frontmatter_and_body__AC_SKILL_01` |
| AC-SKILL-02 | 错误处理 / 输入边界 | IF frontmatter 不是合法 YAML 或不是 YAML 映射，THEN THE SYSTEM SHALL 抛出 `SkillError(status_code=422)`；IF frontmatter 为空（空文档），THEN THE SYSTEM SHALL 返回 `{}` | `tests/test_skills_zip.py::test_parse_skill_md_invalid_and_empty_frontmatter__AC_SKILL_02` |
| AC-SKILL-03 | 功能主路径 / 兼容 | WHEN 解压根目录含 SKILL.md 的 zip，THE SYSTEM SHALL 返回全部文件；WHEN zip 为单一顶层目录包裹（如 `skill-dir/SKILL.md`），THE SYSTEM SHALL 剥掉该前缀只保留其内文件；SKILL.md 匹配不区分大小写并优先最浅路径 | `tests/test_skills_zip.py::test_extract_root_and_wrapped_layouts__AC_SKILL_03` |
| AC-SKILL-04 | 错误处理 / 边界条件 | IF zip 为空字节，THEN THE SYSTEM SHALL 抛出 `SkillError(400)`；IF 数据不是合法 zip，THEN 抛出 `SkillError(422)`；IF zip 内找不到 SKILL.md，THEN 抛出 `SkillError(422)` | `tests/test_skills_zip.py::test_extract_invalid_inputs__AC_SKILL_04` |
| AC-SKILL-05 | 安全（路径穿越）/ 输入边界 | IF zip 条目路径为绝对路径或包含 `..` 段，THEN THE SYSTEM SHALL 抛出 `SkillError(422)` 拒绝整个 zip；反斜杠归一化为 `/`、前导 `./` 被剥离；`__MACOSX/`、`.DS_Store`、`Thumbs.db` 被跳过不进入结果 | `tests/test_skills_zip.py::test_extract_rejects_traversal_and_skips_metadata__AC_SKILL_05` |
| AC-SKILL-06 | 边界条件 / 安全（zip bomb） | IF 上传 zip > 10MB，或条目数 > 200，或单文件解压后 > 20MB，或解压后总大小 > 20MB，THEN THE SYSTEM SHALL 抛出 `SkillError(413)` 拒绝（值不超过上限时正常通过） | `tests/test_skills_zip.py::test_extract_size_and_count_limits__AC_SKILL_06` |
| AC-SKILL-07 | 功能主路径 / 边界条件 | WHEN `_compact_and_truncate` 输入合法 JSON 文本，THE SYSTEM SHALL 输出紧凑 JSON（去多余空白）；WHEN 紧凑结果超长，THE SYSTEM SHALL 返回合法 JSON `{"_truncated":true,"preview":"<前 max_chars 字>"}` 且 `truncated=True`；非 JSON 文本超长时 SHALL 截断并追加 `…(truncated)`；未超限返回 `truncated=False` | `tests/test_skills_zip.py::test_compact_and_truncate__AC_SKILL_07` |
| AC-SKILL-08 | 兼容性（往返一致） | WHEN 用 `render_skill_md` 生成 SKILL.md 再用 `parse_skill_md` 解析，THE SYSTEM SHALL 还原 `name`/`description` 与正文 instructions（无 instructions 时正文为空） | `tests/test_skills_zip.py::test_render_skill_md_roundtrip__AC_SKILL_08` |
