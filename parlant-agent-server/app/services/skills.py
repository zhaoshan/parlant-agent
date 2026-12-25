"""技能市场服务（SkillService）：技能包解析/校验 + zip 导入 + 手动创建 + MinIO 文件存取。

技能包 = Agent Skills 格式（SKILL.md + 可选 scripts/ references/ assets/ _meta.json）：
- SKILL.md：YAML frontmatter（name/description/...）+ Markdown 正文
- _meta.json：可选（东方财富包：ownerId/slug/version/publishedAt）
- zip 导入容忍「根目录 SKILL.md」与「单一顶层目录包裹 SKILL.md」两种打包方式

存储：
- 元数据 → MySQL `skills`（SkillRepository）
- 文件内容 → MinIO bucket（settings.minio_skills_bucket，默认 parlant-skills）
  key = `{skill_id}/{version}/{path}`（每个技能一个目录，版本分子目录；同版本重导清前缀重写）
- 同名技能重导：默认 409；overwrite=True 覆盖（version 变化保留旧版本目录）
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import signal
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from app.boundary.minio_client import MinioClient
from app.models.skill import (
    SCOPE_AGENT,
    SCOPE_SYSTEM,
    SCOPES,
    SOURCE_MANUAL,
    SOURCE_PRESET,
    SOURCE_ZIP,
)
from app.repository.skill_repository import SkillRepository
from app.services.skill_contract import (
    ContractError,
    preview_skill_output,
    resolve_output_contract,
    run_contract_samples,
    validate_output_contract,
)
from app.utils.log_format import log_warning

# zip 安全上限
MAX_ZIP_BYTES = 10 * 1024 * 1024  # 上传 zip 原始大小
MAX_EXTRACTED_BYTES = 20 * 1024 * 1024  # 解压后总大小（防 zip bomb）
MAX_FILES = 200

# 技能执行（invoke_skill）：子进程超时 + 输出截断（放进 LLM 上下文的 stdout 上限）
INVOKE_TIMEOUT_SECONDS = 30.0
LLM_INVOKE_TIMEOUT_SECONDS = 60.0
MAX_INVOKE_TIMEOUT_SECONDS = 300.0
# 采集层抓取上限：JSON 结构化输出需要更高上限（先解析/结构截断，再交给 runtime 过滤/融合）
MAX_JSON_OUTPUT_CHARS = 256 * 1024
MAX_TEXT_OUTPUT_CHARS = 32 * 1024
MAX_OUTPUT_CHARS = MAX_TEXT_OUTPUT_CHARS
INPUT_MODES = ("argv", "stdin")

# 结构化错误码（LLM/调用方可判别；与 detail 文案并存）
ERR_NOT_FOUND = "SKILL_NOT_FOUND"
ERR_DISABLED = "SKILL_DISABLED"
ERR_INVALID_REQUEST = "SKILL_INVALID_REQUEST"
ERR_NO_ENTRY = "SKILL_NO_ENTRY"
ERR_NO_INSTRUCTIONS = "SKILL_NO_INSTRUCTIONS"
ERR_NOT_AGENT_ACCESSIBLE = "SKILL_NOT_AGENT_ACCESSIBLE"
ERR_INVALID_SPEC = "SKILL_INVALID_SPEC"
ERR_MISSING_ENV = "SKILL_MISSING_ENV"
ERR_STORAGE_UNAVAILABLE = "SKILL_STORAGE_UNAVAILABLE"
ERR_LAUNCH_FAILED = "SKILL_LAUNCH_FAILED"
ERR_TIMEOUT = "SKILL_TIMEOUT"
ERR_EXIT_NONZERO = "SKILL_EXIT_NONZERO"
ERR_PREFLIGHT_FAILED = "SKILL_PREFLIGHT_FAILED"
ERR_INTERNAL = "SKILL_INTERNAL_ERROR"
# 警告码（status=ok 时的非致命提示）
WARN_EMPTY_OUTPUT = "SKILL_EMPTY_OUTPUT"
WARN_OUTPUT_TRUNCATED = "SKILL_OUTPUT_TRUNCATED"

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)

_EXTRA_CONTENT_TYPES = {
    ".md": "text/markdown",
    ".py": "text/x-python",
    ".json": "application/json",
    ".txt": "text/plain",
    ".sh": "text/x-sh",
    ".yaml": "application/x-yaml",
    ".yml": "application/x-yaml",
    ".js": "text/javascript",
    ".ts": "text/typescript",
    ".csv": "text/csv",
    ".toml": "application/toml",
}


class SkillError(Exception):
    """技能市场业务错误（router 转 HTTPException / 内部端点返回结构化 error_code）。"""

    def __init__(self, status_code: int, detail: str, error_code: str = "SKILL_ERROR") -> None:
        self.status_code = status_code
        self.detail = detail
        self.error_code = error_code
        super().__init__(detail)



def _content_type(path: str) -> str:
    ext = ("." + path.rsplit(".", 1)[-1].lower()) if "." in path else ""
    if ext in _EXTRA_CONTENT_TYPES:
        return _EXTRA_CONTENT_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def parse_skill_md(text: str) -> tuple[dict[str, Any], str]:
    """解析 SKILL.md：返回 (frontmatter dict, markdown 正文)。无 frontmatter 返回 ({}, 全文)。"""
    text = (text or "").lstrip("﻿")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    import yaml

    try:
        fm = yaml.safe_load(m.group(1))
    except Exception as exc:
        raise SkillError(422, f"SKILL.md frontmatter 不是合法 YAML：{exc}") from exc
    if fm is None:
        fm = {}
    if not isinstance(fm, dict):
        raise SkillError(422, "SKILL.md frontmatter 必须是 YAML 映射")
    return fm, text[m.end():]


def render_skill_md(name: str, description: str, instructions: str = "") -> str:
    """手动创建技能时按其字段生成 SKILL.md（frontmatter + 正文）。"""
    import yaml

    fm = yaml.safe_dump(
        {"name": name, "description": description},
        allow_unicode=True,
        sort_keys=False,
    )
    body = (instructions or "").strip()
    return f"---\n{fm}---\n\n{body}\n" if body else f"---\n{fm}---\n"


def extract_skill_zip(data: bytes) -> dict[str, bytes]:
    """解压技能 zip → {相对路径: bytes}（去掉单一顶层包裹目录；校验路径/大小安全）。"""
    if not data:
        raise SkillError(400, "zip 文件为空")
    if len(data) > MAX_ZIP_BYTES:
        raise SkillError(413, f"zip 过大（上限 {MAX_ZIP_BYTES // (1024 * 1024)}MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SkillError(422, "不是合法的 zip 文件") from exc

    files: dict[str, bytes] = {}
    total = 0
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise SkillError(413, f"zip 内文件数过多（上限 {MAX_FILES}）")
        for info in infos:
            path = info.filename.replace("\\", "/")
            while path.startswith("./"):
                path = path[2:]
            # 跳过打包工具产生的元数据
            if path.startswith("__MACOSX/") or path.split("/")[-1] in (".DS_Store", "Thumbs.db"):
                continue
            parts = path.split("/")
            if not path or path.startswith("/") or any(p == ".." for p in parts):
                raise SkillError(422, f"zip 内含非法路径：{info.filename}")
            if info.file_size > MAX_EXTRACTED_BYTES:
                raise SkillError(413, f"zip 内单文件过大：{info.filename}")
            content = zf.read(info)
            total += len(content)
            if total > MAX_EXTRACTED_BYTES:
                raise SkillError(413, f"zip 解压后总大小超限（上限 {MAX_EXTRACTED_BYTES // (1024 * 1024)}MB）")
            files[path] = content

    # 找 SKILL.md（不区分大小写），优先最浅的
    candidates = [p for p in files if p.split("/")[-1].lower() == "skill.md"]
    if not candidates:
        raise SkillError(422, "zip 中未找到 SKILL.md（需位于 zip 根目录或单一顶层目录内）")
    md_path = min(candidates, key=lambda p: p.count("/"))
    prefix = md_path.rsplit("/", 1)[0] + "/" if "/" in md_path else ""
    if prefix:
        # 单一顶层包裹目录：剥掉该前缀（只保留其内文件）
        files = {p[len(prefix):]: b for p, b in files.items() if p.startswith(prefix)}
    return files


def _normalize_skill_md_key(files: dict[str, bytes]) -> str:
    """返回 files 里 SKILL.md 的 key（尽量用规范大小写 'SKILL.md'）。"""
    for key in files:
        if key.lower() == "skill.md":
            return key
    return "SKILL.md"


def _truncate_json_structurally(obj: Any, max_chars: int) -> tuple[str, bool]:
    """JSON 超长时结构化截断：优先截断记录数组并保留合法 JSON 信封（不换成 preview 文本）。

    找不到可截断的数组时退回 ``{"_truncated": true, "preview": ...}``（旧行为，保持合法 JSON）。
    """
    import copy

    def _dump(v: Any) -> str:
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))

    # 找记录数组：优先常见包装键，其次任意 dict 列表
    priority = ("results", "items", "records", "rows", "data", "list", "chunks")
    best_path: list[Any] | None = None
    best_score: tuple[int, int] = (-1, -1)  # (priority_better, length)
    queue: list[tuple[Any, list[Any], int]] = [(obj, [], 0)]
    while queue:
        cur, path, depth = queue.pop(0)
        if depth > 8:
            continue
        if isinstance(cur, list):
            if cur and all(isinstance(x, dict) for x in cur):
                prio = 1 if not path else 0
                score = (prio, len(cur))
                if score > best_score:
                    best_score, best_path = score, path
            continue
        if isinstance(cur, dict):
            for key, val in cur.items():
                if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                    prio = 2 if key in priority else 0
                    score = (prio, len(val))
                    if score > best_score:
                        best_score, best_path = score, path + [key]
                elif isinstance(val, dict) or isinstance(val, list) and depth < 8:
                    queue.append((val, path + [key], depth + 1))
            # 也检查根/中间 dict 本身的列表键已在上面覆盖；顶层 list 情况单独处理
            continue
        if isinstance(cur, list):
            for idx, val in enumerate(cur):
                if isinstance(val, dict):
                    queue.append((val, path + [idx], depth + 1))

    if best_path is not None:
        target: Any = obj
        for seg in best_path:
            target = target[seg]
        target = cast("list[Any]", target)

        def _build(n: int) -> Any:
            arr = copy.deepcopy(target[:n])
            if not best_path:
                return {
                    "items": arr,
                    "_truncated": True,
                    "_omitted_count": len(target) - n,
                }
            root = copy.deepcopy(obj)
            cur = root
            for seg in best_path[:-1]:
                cur = cur[seg]
            cur[best_path[-1]] = arr
            if isinstance(root, dict):
                root["_truncated"] = True
                root["_omitted_count"] = len(target) - n
                return root
            return {"items": root, "_truncated": True, "_omitted_count": len(target) - n}

        lo, hi = 0, len(target)
        best: Any = None
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = _build(mid)
            if len(_dump(cand)) <= max_chars:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        if best is not None:
            return _dump(best), True

    compact = _dump(obj)
    wrapped = {"_truncated": True, "preview": compact[:max_chars]}
    return _dump(wrapped), True


def _compact_and_truncate(text: str, max_chars: int | None = None) -> tuple[str, bool]:
    """压缩 JSON（去缩进/空白省 token）并按上限截断；返回 (text, truncated)。

    - JSON 超长：结构化截断记录数组（保留信封 + `_truncated`/`_omitted_count`）；
      无数组可截时退回合法 JSON `{"_truncated":true,"preview":"..."}`。
    - 非 JSON 超长：截断并追加 `…(truncated)` 后缀。
    - JSON 默认上限 256KB、文本 32KB；显式传 max_chars 时按 max_chars。
    """
    s = (text or "").strip()
    parsed: Any = None
    is_json = False
    try:
        parsed = json.loads(s)
        s = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        is_json = True
    except Exception:  # noqa: BLE001 - 非 JSON 输出原样处理
        parsed = None
    limit = max_chars if max_chars is not None else (MAX_JSON_OUTPUT_CHARS if is_json else MAX_TEXT_OUTPUT_CHARS)
    if len(s) > limit:
        if is_json:
            return _truncate_json_structurally(parsed, limit)
        return s[:limit] + "…(truncated)", True
    return s, False


def _kill_process_group(proc: asyncio.subprocess.Process | None) -> None:
    """超时强杀整个进程组（start_new_session=True 后子进程及其孙进程一并清理）。"""
    if proc is None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def _resolve_skill_spec(
    file_paths: list[str] | tuple[str, ...],
    frontmatter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """解析技能执行契约（SKILL.md frontmatter 可声明，全部可选、向后兼容）：

    - ``entry``: 入口 .py 路径（相对技能根目录）；缺省按既有约定：唯一 scripts/*.py，
      或多脚本时优先 scripts/query.py | main.py | run.py
    - ``input_mode``: ``argv``（默认，input 作为 argv[1]）| ``stdin``（input 写到标准输入）
    - ``timeout_seconds``: 单次执行超时秒数，默认 script=30 / llm=60，范围 (0, 300]

    执行模式自动判定（不暴露配置项）：
    - 有显式 entry 或 scripts/*.py → ``mode="script"``（子进程执行脚本）
    - 无脚本且无 entry 声明 → ``mode="llm"``（按 SKILL.md 指令由 runtime LLM runner 执行）

    非法配置抛 SkillError（ERR_INVALID_SPEC / ERR_NO_ENTRY）。
    """
    fm = frontmatter or {}
    paths = list(file_paths)
    scripts = sorted(p for p in paths if p.startswith("scripts/") and p.endswith(".py"))

    raw_entry = fm.get("entry")
    entry: str | None = None
    mode = "script"
    if raw_entry is not None and str(raw_entry).strip():
        entry = str(raw_entry).strip()
        while entry.startswith("./"):
            entry = entry[2:]
        if entry not in paths:
            raise SkillError(422, f"frontmatter entry 指向的文件不存在：{entry}", ERR_INVALID_SPEC)
        if not entry.endswith(".py"):
            raise SkillError(422, f"entry 必须是 .py 文件：{entry}", ERR_INVALID_SPEC)
    elif not scripts:
        mode = "llm"
        entry = None
    else:
        entry = scripts[0]
        if len(scripts) > 1:
            for pref in ("scripts/query.py", "scripts/main.py", "scripts/run.py"):
                if pref in scripts:
                    entry = pref
                    break
            else:
                raise SkillError(
                    422,
                    f"技能有多个脚本，无法确定入口：{scripts}（可在 SKILL.md frontmatter 声明 entry）",
                    ERR_NO_ENTRY,
                )

    if mode == "script":
        input_mode = str(fm.get("input_mode") or "argv").strip().lower()
        if input_mode not in INPUT_MODES:
            raise SkillError(
                422,
                f"SKILL.md frontmatter input_mode 非法：{input_mode!r}（只支持 argv / stdin）",
                ERR_INVALID_SPEC,
            )
        default_timeout = INVOKE_TIMEOUT_SECONDS
    else:
        input_mode = "argv"
        default_timeout = LLM_INVOKE_TIMEOUT_SECONDS

    raw_timeout = fm.get("timeout_seconds", default_timeout)
    try:
        timeout_seconds = float(raw_timeout)
    except (TypeError, ValueError) as exc:
        raise SkillError(422, f"timeout_seconds 非法：{raw_timeout!r}", ERR_INVALID_SPEC) from exc
    if not (0 < timeout_seconds <= MAX_INVOKE_TIMEOUT_SECONDS):
        raise SkillError(
            422,
            f"timeout_seconds 必须在 (0, {int(MAX_INVOKE_TIMEOUT_SECONDS)}] 秒内：{raw_timeout!r}",
            ERR_INVALID_SPEC,
        )

    return {
        "mode": mode,
        "entry": entry,
        "input_mode": input_mode,
        "timeout_seconds": timeout_seconds,
    }


def skill_preflight(
    files: dict[str, bytes],
    frontmatter: dict[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """技能预检（导入时 / 详情页按需执行）：返回 {ok, errors, warnings, mode, entry, input_mode, timeout_seconds, scripts}。

    - errors（阻断导入）：entry 非法/不存在、多脚本无法定入口、input_mode/timeout 非法、Python 语法错误
    - warnings（不阻断）：required_env_vars 未配置
    - 无脚本技能自动判定为 mode="llm"（按 SKILL.md 指令执行），属于合法可执行技能
    """
    fm = frontmatter or {}
    paths = sorted(files)
    scripts = [p for p in paths if p.startswith("scripts/") and p.endswith(".py")]
    errors: list[str] = []
    warnings: list[str] = []
    entry: str | None = None
    input_mode = "argv"
    timeout_seconds = INVOKE_TIMEOUT_SECONDS
    mode = "script"

    try:
        spec = _resolve_skill_spec(paths, fm)
        mode = spec["mode"]
        entry = spec["entry"]
        input_mode = spec["input_mode"]
        timeout_seconds = spec["timeout_seconds"]
    except SkillError as exc:
        errors.append(f"[{exc.error_code}] {exc.detail}")

    # Python 语法检查（仅 script 模式：scripts 下全部 .py + 显式 entry）
    if mode == "script":
        py_paths = sorted(set(scripts + ([entry] if entry else [])))
        for path in py_paths:
            source = files.get(path, b"").decode("utf-8", errors="replace")
            try:
                compile(source, path, "exec")
            except SyntaxError as exc:
                errors.append(f"Python 语法错误（{path}:{exc.lineno}）：{exc.msg}")

    required_env_vars = fm.get("required_env_vars") or []
    if isinstance(required_env_vars, str):
        required_env_vars = [required_env_vars]
    env_map = os.environ if env is None else env
    missing = [str(v) for v in required_env_vars if not str(env_map.get(str(v), "")).strip()]
    if missing:
        warnings.append(f"缺少环境变量：{', '.join(missing)}（请配置到 server .env）")

    # 输出契约校验 + 样本契约测试（AC-EVID-05 / AC-EVID-17）
    output_contract: dict[str, Any] | None = None
    contract_checks: list[dict[str, Any]] = []
    try:
        output_contract = resolve_output_contract(fm, files)
    except ContractError as exc:
        errors.append(f"[{ERR_INVALID_SPEC}] output_contract 非法：{exc}")
    if output_contract is not None:
        contract_checks = run_contract_samples(output_contract, fm, files)
        for chk in contract_checks:
            if not chk.get("ok"):
                errors.append(
                    f"[{ERR_INVALID_SPEC}] output_contract 样本校验失败（{chk.get('sample')}）：{chk.get('error')}"
                )

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "mode": mode,
        "entry": entry,
        "input_mode": input_mode,
        "timeout_seconds": timeout_seconds,
        "scripts": scripts,
        "output_contract": output_contract,
        "contract_checks": contract_checks,
    }


class SkillService:
    def __init__(self, repo: SkillRepository, storage: MinioClient, bucket: str) -> None:
        self._repo = repo
        self._storage = storage
        self._bucket = bucket

    # ------------------------------------------------------------ MinIO helpers（boto3 同步 → to_thread）
    @staticmethod
    def _new_id() -> str:
        return f"skl_{uuid.uuid4().hex[:12]}"

    @staticmethod
    def _prefix(skill_id: str, version: str) -> str:
        return f"{skill_id}/{version}"

    @staticmethod
    def _key(row: dict[str, Any], path: str) -> str:
        prefix = row.get("storage_prefix") or f"{row['id']}/{row.get('version', '1.0.0')}"
        return f"{prefix}/{path.lstrip('/')}"

    async def _put(self, key: str, data: bytes, content_type: str) -> None:
        try:
            await asyncio.to_thread(self._storage.put_bytes, self._bucket, key, data, content_type)
        except Exception as exc:
            raise SkillError(503, f"MinIO 不可用：{type(exc).__name__}: {exc}", ERR_STORAGE_UNAVAILABLE) from exc

    async def _get(self, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._storage.get_bytes, self._bucket, key)
        except Exception as exc:
            raise SkillError(503, f"MinIO 不可用：{type(exc).__name__}: {exc}", ERR_STORAGE_UNAVAILABLE) from exc

    async def _delete_prefix(self, prefix: str) -> None:
        try:
            await asyncio.to_thread(self._storage.delete_prefix, self._bucket, prefix)
        except Exception as exc:
            raise SkillError(503, f"MinIO 不可用：{type(exc).__name__}: {exc}", ERR_STORAGE_UNAVAILABLE) from exc

    async def _write_files(self, prefix: str, files: dict[str, bytes]) -> list[dict[str, Any]]:
        """把文件写入 MinIO 并返回清单；先清理同前缀旧对象（同版本重导时删除已不存在的文件）。"""
        await self._delete_prefix(prefix + "/")
        manifest: list[dict[str, Any]] = []
        for path, content in files.items():
            ctype = _content_type(path)
            await self._put(f"{prefix}/{path}", content, ctype)
            manifest.append(
                {
                    "path": path,
                    "size": len(content),
                    "content_type": ctype,
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        manifest.sort(key=lambda f: (f["path"] != "SKILL.md", f["path"]))
        return manifest

    # ------------------------------------------------------------ 读
    async def list(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        source: str | None = None,
        scope: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        rows = await self._repo.list(
            q=q, category=category, source=source, scope=scope, status=status, limit=limit, offset=offset
        )
        return {"skills": rows, "count": len(rows)}

    async def get(self, skill_id: str) -> dict[str, Any]:
        """技能详情：元数据 + SKILL.md 全文（MinIO 不可用时 skill_md=null + file_error）。"""
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        row["skill_md"] = None
        md_path = next(
            (f["path"] for f in row["files"] if f["path"].split("/")[-1].lower() == "skill.md"),
            "SKILL.md",
        )
        try:
            raw = await self._get(self._key(row, md_path))
            row["skill_md"] = raw.decode("utf-8", errors="replace")
        except SkillError as exc:
            row["file_error"] = exc.detail
        except Exception as exc:  # noqa: BLE001
            row["file_error"] = f"{type(exc).__name__}: {exc}"
        return row

    async def get_system_skill_text(self, name: str) -> str | None:
        """读取系统级技能的 SKILL.md 全文（供平台内部流程如会话诊断加载 SOP；不面向 Agent 工具）。"""
        row = await self._repo.get_by_name(name)
        if not row or row.get("scope") != SCOPE_SYSTEM:
            return None
        md_path = next(
            (f["path"] for f in (row.get("files") or []) if f["path"].rsplit("/", 1)[-1].lower() == "skill.md"),
            None,
        )
        if not md_path:
            return None
        raw = await self._get(self._key(row, md_path))
        return raw.decode("utf-8", errors="replace")

    async def get_file(self, skill_id: str, path: str) -> dict[str, Any]:
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        entry = next((f for f in row["files"] if f["path"] == path), None)
        if not entry:
            raise SkillError(404, f"文件不存在：{path}")
        raw = await self._get(self._key(row, path))
        return {
            "path": path,
            "content": raw.decode("utf-8", errors="replace"),
            "content_type": entry.get("content_type", ""),
            "size": len(raw),
        }

    async def build_zip(self, skill_id: str) -> tuple[str, bytes]:
        """把技能全部文件打包成 zip（下载用）；解压即得技能目录（SKILL.md 位于根）。"""
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for entry in row["files"]:
                raw = await self._get(self._key(row, entry["path"]))
                zf.writestr(entry["path"], raw)
        filename = f"{row['name']}-{row['version']}.zip"
        return filename, buf.getvalue()

    # ------------------------------------------------------------ 写：手动创建
    async def create_manual(
        self,
        *,
        name: str,
        description: str = "",
        instructions: str = "",
        category: str = "",
        tags: list[str] | None = None,
        version: str = "1.0.0",
        scope: str = SCOPE_AGENT,
        evidence_fusion: bool = False,
        operator: str | None = None,
    ) -> dict[str, Any]:
        if scope not in SCOPES:
            raise SkillError(422, f"scope 只能是 agent / system（收到 {scope!r}）", ERR_INVALID_REQUEST)
        name = (name or "").strip()
        if not _NAME_RE.match(name):
            raise SkillError(422, "技能名称非法（字母/数字开头，字母数字 . _ - 共 1-64 字符）")
        if await self._repo.get_by_name(name):
            raise SkillError(409, f"技能「{name}」已存在")
        version = (version or "1.0.0").strip() or "1.0.0"

        skill_md = render_skill_md(name, description, instructions)
        files = {"SKILL.md": skill_md.encode("utf-8")}
        skill_id = self._new_id()
        prefix = self._prefix(skill_id, version)
        manifest = await self._write_files(prefix, files)

        row = await self._repo.create(
            {
                "id": skill_id,
                "name": name,
                "description": description,
                "version": version,
                "category": category,
                "tags": tags or [],
                "source": SOURCE_MANUAL,
                "scope": scope,
                "required_env_vars": [],
                "frontmatter": {"name": name, "description": description},
                "evidence_fusion": bool(evidence_fusion),
                "files": manifest,
                "file_count": len(manifest),
                "total_size": sum(f["size"] for f in manifest),
                "storage_prefix": prefix,
                "status": "active",
                "created_by": operator,
                "updated_by": operator,
            }
        )
        return row

    # ------------------------------------------------------------ 写：zip 导入
    async def import_zip(
        self,
        data: bytes,
        *,
        category: str = "",
        tags: list[str] | None = None,
        overwrite: bool = False,
        source: str = SOURCE_ZIP,
        scope: str = SCOPE_AGENT,
        preset: bool | None = None,
        evidence_fusion: bool | None = None,
        operator: str | None = None,
    ) -> dict[str, Any]:
        if scope not in SCOPES:
            raise SkillError(422, f"scope 只能是 agent / system（收到 {scope!r}）", ERR_INVALID_REQUEST)
        files = extract_skill_zip(data)
        md_key = _normalize_skill_md_key(files)
        md_text = files[md_key].decode("utf-8", errors="replace")
        fm, _body = parse_skill_md(md_text)

        name = str(fm.get("name") or "").strip()
        if not name:
            raise SkillError(422, "SKILL.md frontmatter 缺少 name")
        if not _NAME_RE.match(name):
            raise SkillError(422, f"技能名称非法（{name!r}）：需字母/数字开头，字母数字 . _ - 共 1-64 字符")
        description = str(fm.get("description") or "")

        meta: dict[str, Any] = {}
        if "_meta.json" in files:
            try:
                parsed = json.loads(files["_meta.json"].decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    meta = parsed
            except Exception:  # noqa: BLE001 - _meta.json 坏了不致命
                meta = {}
        fm_meta = fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {}
        version = str(meta.get("version") or fm_meta.get("version") or "1.0.0").strip() or "1.0.0"

        required_env_vars: list[str] = []
        if isinstance(fm.get("required_env_vars"), list):
            required_env_vars = [str(v) for v in fm["required_env_vars"]]
        elif isinstance(fm.get("required_env_vars"), str):
            required_env_vars = [fm["required_env_vars"]]

        preflight = skill_preflight(files, fm)
        if not preflight["ok"]:
            raise SkillError(
                422,
                "技能预检失败：" + "；".join(preflight["errors"]),
                ERR_PREFLIGHT_FAILED,
            )
        if preflight["warnings"]:
            log_warning(logging.getLogger(__name__), "skill-service", f"预检告警 {name}: {'；'.join(preflight['warnings'])}")

        existing = await self._repo.get_by_name(name)
        if existing and existing.get("is_preset") and source != SOURCE_PRESET:
            raise SkillError(403, f"技能「{name}」为预置技能，不允许通过导入覆盖")
        if existing and not overwrite:
            raise SkillError(409, f"技能「{name}」已存在（如需覆盖请传 overwrite=true）")

        skill_id = existing["id"] if existing else self._new_id()
        prefix = self._prefix(skill_id, version)
        manifest = await self._write_files(prefix, files)

        payload = {
            "description": description,
            "version": version,
            "category": category or str(fm.get("category") or ""),
            "tags": tags or [],
            "source": source,
            "scope": scope,
            "is_preset": bool(preset) if preset is not None else (source == "preset"),
            "owner": meta.get("ownerId"),
            "slug": meta.get("slug"),
            "required_env_vars": required_env_vars,
            "frontmatter": fm,
            "evidence_fusion": (
                bool(evidence_fusion)
                if evidence_fusion is not None
                else bool(existing.get("evidence_fusion", False)) if existing else False
            ),
            "output_contract": preflight.get("output_contract"),
            "files": manifest,
            "file_count": len(manifest),
            "total_size": sum(f["size"] for f in manifest),
            "storage_prefix": prefix,
            "status": "active",
            "updated_by": operator,
        }
        if existing:
            updated = await self._repo.replace(skill_id, payload)
            if not updated:
                raise SkillError(404, f"技能不存在：{skill_id}")
            return updated
        return await self._repo.create(
            {**payload, "id": skill_id, "name": name, "created_by": operator}
        )

    # ------------------------------------------------------------ 写：更新 / 删除
    async def update_output_contract(
        self, skill_id: str, output_contract: dict[str, Any] | None
    ) -> dict[str, Any]:
        """更新技能输出契约（预置技能禁止；非法契约返回 SKILL_INVALID_SPEC）。"""
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        if row.get("is_preset"):
            raise SkillError(403, "预置技能不允许修改")
        if output_contract is not None:
            errors = validate_output_contract(output_contract)
            if errors:
                raise SkillError(422, "output_contract 非法：" + "；".join(errors), ERR_INVALID_SPEC)
        updated = await self._repo.set_output_contract(skill_id, output_contract)
        if not updated:
            raise SkillError(404, f"技能不存在：{skill_id}")
        return updated

    async def preview_output(self, skill_id: str, output: str) -> dict[str, Any]:
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        return preview_skill_output(row.get("output_contract"), output)

    async def update(
        self,
        skill_id: str,
        *,
        description: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
        status: str | None = None,
        evidence_fusion: bool | None = None,
        operator: str | None = None,
    ) -> dict[str, Any]:
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        if row.get("is_preset"):
            raise SkillError(403, "预置技能不允许修改")
        if status is not None and status not in ("active", "disabled"):
            raise SkillError(422, "status 只能是 active / disabled")
        data: dict[str, Any] = {}
        if description is not None:
            data["description"] = description
        if category is not None:
            data["category"] = category
        if tags is not None:
            data["tags"] = tags
        if status is not None:
            data["status"] = status
        if evidence_fusion is not None:
            data["evidence_fusion"] = bool(evidence_fusion)
        if operator is not None:
            data["updated_by"] = operator
        updated = await self._repo.update(skill_id, data)
        if not updated:
            raise SkillError(404, f"技能不存在：{skill_id}")
        return updated

    # ------------------------------------------------------------ 执行（invoke_skill 内置工具经 server 内部端点调用）
    async def invoke(self, skill: str, input: str) -> dict[str, Any]:
        """执行技能：按 name（或 id）找 active 技能 → 解析执行契约 → 子进程运行入口脚本。

        执行契约见 ``_resolve_skill_spec``（frontmatter 可选 entry / input_mode / timeout_seconds；
        全部缺省时兼容既有约定：唯一 scripts/*.py，或优先 scripts/query.py|main.py|run.py；
        input 作为唯一位置参数 argv[1]）。
        返回：
        - 无脚本技能（mode=llm）：返回执行计划 {status:"requires_llm", mode:"llm", skill, instructions, input, timeout_seconds}
          （由 runtime LLM runner 按 SKILL.md 执行）
        - script 成功: {status:"ok", skill, exit_code:0, output, truncated, output_empty, warnings[]}
        - script 失败: {status:"failed", skill, error_code, exit_code?, stdout?, stderr?, error}
        失败不抛异常（LLM 可见）；预执行校验错误抛 SkillError（带 error_code，内部端点转结构化 JSON）。
        """
        skill_name = (skill or "").strip()
        if not skill_name:
            raise SkillError(422, "skill 参数不能为空", ERR_INVALID_REQUEST)
        row = await self._repo.get_by_name(skill_name) or await self._repo.get(skill_name)
        if not row:
            names = [s["name"] for s in await self._repo.list(limit=100)]
            raise SkillError(
                404,
                f"技能不存在：{skill_name}（可用：{', '.join(names) or '无'}）",
                ERR_NOT_FOUND,
            )
        if row.get("scope") == SCOPE_SYSTEM:
            raise SkillError(
                403,
                f"技能「{row['name']}」为系统级技能，不允许 Agent 工具调用",
                ERR_NOT_AGENT_ACCESSIBLE,
            )
        if row.get("status") != "active":
            raise SkillError(409, f"技能已停用：{row['name']}", ERR_DISABLED)

        files = row.get("files") or []
        spec = _resolve_skill_spec(
            [f["path"] for f in files], row.get("frontmatter") or None
        )
        if spec["mode"] == "llm":
            return await self._build_llm_plan(row, input or "", spec)
        entry: str = spec["entry"]
        input_mode: str = spec["input_mode"]
        timeout_seconds: float = spec["timeout_seconds"]

        required = [str(v) for v in (row.get("required_env_vars") or [])]
        missing = [v for v in required if not os.environ.get(v)]
        if missing:
            raise SkillError(
                422,
                f"技能 {row['name']} 缺少环境变量：{', '.join(missing)}（请配置到 server .env）",
                ERR_MISSING_ENV,
            )
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        for v in required:
            env[v] = os.environ[v]

        with tempfile.TemporaryDirectory(prefix="skill_") as tmp:
            root = Path(tmp).resolve()
            for f in files:
                data = await self._get(self._key(row, f["path"]))
                target = (root / f["path"]).resolve()
                if target != root and root not in target.parents:
                    continue  # 防路径穿越
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

            proc: asyncio.subprocess.Process | None = None
            try:
                if input_mode == "stdin":
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable,
                        str(root / entry),
                        cwd=str(root),
                        env=env,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        start_new_session=True,
                    )
                    comm = proc.communicate((input or "").encode("utf-8"))
                else:
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable,
                        str(root / entry),
                        input or "",
                        cwd=str(root),
                        env=env,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        start_new_session=True,
                    )
                    comm = proc.communicate()
            except Exception as exc:  # noqa: BLE001
                return {
                    "status": "failed",
                    "skill": row["name"],
                    "error_code": ERR_LAUNCH_FAILED,
                    "error": f"启动技能失败：{type(exc).__name__}: {exc}",
                }
            try:
                out_b, err_b = await asyncio.wait_for(comm, timeout=timeout_seconds)
            except TimeoutError:
                _kill_process_group(proc)
                await proc.wait()
                return {
                    "status": "failed",
                    "skill": row["name"],
                    "error_code": ERR_TIMEOUT,
                    "error": f"技能执行超时（{timeout_seconds:.0f}s）",
                }

        stdout = out_b.decode("utf-8", errors="replace").strip()
        stderr = err_b.decode("utf-8", errors="replace").strip()
        rc = proc.returncode
        if rc != 0:
            stdout_tail = stdout[-2000:]
            stderr_tail = stderr[-2000:]
            parts: list[str] = []
            if stderr_tail:
                parts.append(f"stderr: {stderr_tail}")
            if stdout_tail:
                parts.append(f"stdout: {stdout_tail}")
            return {
                "status": "failed",
                "skill": row["name"],
                "error_code": ERR_EXIT_NONZERO,
                "exit_code": rc,
                "stdout": stdout_tail,
                "stderr": stderr_tail,
                "error": "\n".join(parts) if parts else f"退出码 {rc}",
            }
        output, truncated = _compact_and_truncate(stdout)
        output_empty = output == ""
        warnings: list[str] = []
        if output_empty:
            warnings.append(WARN_EMPTY_OUTPUT)
        if truncated:
            warnings.append(WARN_OUTPUT_TRUNCATED)
        result: dict[str, Any] = {
            "status": "ok",
            "skill": row["name"],
            "exit_code": 0,
            "output": output,
            "truncated": truncated,
            "output_empty": output_empty,
            "warnings": warnings,
            "evidence_fusion": bool(row.get("evidence_fusion", False)),
        }
        if row.get("output_contract"):
            result["output_contract"] = row["output_contract"]
        return result

    async def _build_llm_plan(
        self, row: dict[str, Any], input_text: str, spec: dict[str, Any]
    ) -> dict[str, Any]:
        """文本型技能（无脚本）返回 LLM 执行计划：由 runtime 按 SKILL.md 指令调用 LLM 执行。"""
        files = row.get("files") or []
        md_path = next(
            (
                f["path"]
                for f in files
                if f["path"].rsplit("/", 1)[-1].lower() == "skill.md"
            ),
            None,
        )
        if not md_path:
            raise SkillError(422, "技能缺少 SKILL.md，无法按指令执行", ERR_NO_INSTRUCTIONS)
        md_text = (await self._get(self._key(row, md_path))).decode("utf-8", errors="replace")
        _fm, body = parse_skill_md(md_text)
        instructions = body.strip() or md_text.strip()
        plan: dict[str, Any] = {
            "status": "requires_llm",
            "mode": "llm",
            "skill": row["name"],
            "instructions": instructions,
            "input": input_text,
            "timeout_seconds": spec["timeout_seconds"],
            "evidence_fusion": bool(row.get("evidence_fusion", False)),
        }
        if row.get("output_contract"):
            plan["output_contract"] = row["output_contract"]
        return plan

    async def preflight(self, skill_id: str) -> dict[str, Any]:
        """对已存技能做预检（下载 .py 文件做语法检查 + 执行契约/环境变量校验）。"""
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}", ERR_NOT_FOUND)
        files: dict[str, bytes] = {}
        for f in row.get("files") or []:
            path = f["path"]
            if (
                path.endswith((".py", ".json", ".txt"))
                or path.startswith("samples/")
            ):
                files[path] = await self._get(self._key(row, path))
        result = skill_preflight(files, row.get("frontmatter") or {}, env=os.environ)
        result["skill"] = row["name"]
        result["skill_id"] = row["id"]
        result["status"] = row.get("status")
        return result

    async def delete(self, skill_id: str) -> dict[str, Any]:
        row = await self._repo.get(skill_id)
        if not row:
            raise SkillError(404, f"技能不存在：{skill_id}")
        if row.get("is_preset"):
            raise SkillError(403, "预置技能不允许删除")
        try:
            await self._delete_prefix(f"{skill_id}/")
        except SkillError as exc:
            # 对象存储暂时不可用不阻止删元数据（MinIO 恢复后可清孤儿对象）
            log_warning(logging.getLogger(__name__), "skill-service", f"删除 MinIO 对象失败（继续删元数据）{skill_id}: {exc.detail}")
        await self._repo.delete(skill_id)
        return {"deleted": True, "skill_id": skill_id}