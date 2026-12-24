"""证据归一化（docs/specs/evidence-fusion.md §3）——纯函数、确定性、无 LLM/网络。

把三类数据源统一为 canonical EvidenceItem：
- tavily_search（results[]）
- RAGFlow retriever（chunks → results[]）
- invoke_skill（output 字符串；优先按 output_contract 映射，无契约走通用 JSON 探测/文本切块）

解析/转换失败逐级降级（contract → generic → text → raw_fallback），任何输入都不抛异常。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

MAX_SAFE_FIELD_CHARS = 4000
TEXT_CHUNK_CHARS = 500

_TITLE_KEYS = ("title", "name", "headline", "report_name", "stock_name", "sec_name", "title_name")
_CONTENT_KEYS = (
    "content", "summary", "description", "text", "abstract", "digest", "info",
    "content_text", "remark", "body", "snippet",
)
_URL_KEYS = ("url", "jumpUrl", "jump_url", "link", "href", "pdf_url", "source_url")
_SCORE_KEYS = ("score", "similarity", "relevance", "rank_score", "confidence")
_DATE_KEYS = (
    "published_at", "publish_date", "publishTime", "publish_time", "date",
    "datetime", "time", "trade_date", "report_date", "notice_date",
)
_SOURCE_KEYS = ("source", "site", "media", "from", "document_keyword", "provider")
_NUMERIC_KEY_RE = re.compile(
    r"(price|close|open|high|low|pct|change|volume|amount|rate|yield|pe|pb|value|val|涨|跌|价|额|幅|量)",
    re.IGNORECASE,
)
_DATE_KEY_RE = re.compile(r"(date|time|day|dt)$", re.IGNORECASE)
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")


@dataclass
class EvidenceItem:
    source: str
    title: str = ""
    content: str = ""
    url: str = ""
    score: float | None = None
    published_at: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    uid: str = ""
    final_score: float = 0.0
    sources: list[str] = field(default_factory=list)
    multi_source_count: int = 1

    def to_public_dict(self, max_chars: int = 600) -> dict[str, Any]:
        text = self.content or ""
        content_truncated = len(text) > max_chars
        if content_truncated:
            text = text[:max_chars] + "…"
        out: dict[str, Any] = {
            "title": self.title,
            "content": text,
            "source": self.source,
            "score": round(float(self.final_score), 4),
        }
        if self.url:
            out["url"] = self.url
        if self.published_at:
            out["published_at"] = self.published_at
        if self.sources and len(self.sources) > 1:
            out["sources"] = list(self.sources)
        if content_truncated:
            out["truncated"] = True
        return out


@dataclass
class NormalizeResult:
    items: list[EvidenceItem] = field(default_factory=list)
    parse_mode: str = ""
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)
    rejected_count: int = 0


def normalize_text(text: str) -> str:
    """去重用的规范文本：NFKC、去零宽/控制字符、空白折叠、去首尾标点、ASCII 小写。"""
    s = unicodedata.normalize("NFKC", text or "")
    s = _ZERO_WIDTH_RE.sub("", s)
    s = "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in s)
    s = re.sub(r"\s+", " ", s).strip()
    # 中文之间无意义空格不影响去重（"北交所 修订发布" 与 "北交所修订发布" 等价）
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    s = s.strip(" \t\r\n,.;:!?，。；：！？、")
    return s.lower()


def normalize_url(url: str) -> str:
    """URL 归一化：去协议差异/大小写 host/尾斜杠/常见追踪参数。"""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.lower()
    if not parts.scheme or not parts.netloc:
        return raw.lower().rstrip("/")
    host = parts.netloc.lower()
    host = host.removeprefix("www.")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in ("spm", "from", "share_token")
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https", host, path, urlencode(sorted(query)), ""))


def parse_json_output(text: str) -> Any | None:
    """尽量从输出字符串解析 JSON（容忍前后日志行/代码围栏）。失败返回 None。"""
    s = (text or "").strip()
    if not s:
        return None
    try:
        loaded = json.loads(s)
    except Exception:  # noqa: BLE001 - 继续尝试提取
        loaded = None
    if loaded is not None:
        return loaded
    # 去代码围栏
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL | re.IGNORECASE)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except Exception:  # noqa: BLE001
            s = fence.group(1).strip()
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(s):
        if ch not in "{[":
            continue
        try:
            obj, _end = decoder.raw_decode(s[idx:])
        except Exception:  # noqa: BLE001 - 尝试下一个起点
            obj = None
        if obj is not None:
            return obj
    return None


def _as_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    return ""


def _clip(val: Any, max_chars: int = MAX_SAFE_FIELD_CHARS) -> str:
    s = _as_text(val)
    return s if len(s) <= max_chars else s[:max_chars] + "…"


def _as_score(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(f):
        return None
    return max(0.0, min(1.0, f))


def _first_key(d: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            return d[k]
    lower_map = {str(k).lower(): k for k in d}
    for k in keys:
        actual = lower_map.get(k.lower())
        if actual is not None and d[actual] not in (None, ""):
            return d[actual]
    return None


def _render_content(item: dict[str, Any]) -> str:
    content = _clip(_first_key(item, _CONTENT_KEYS))
    extras: list[str] = []
    for k, v in item.items():
        if k in _CONTENT_KEYS or k in _TITLE_KEYS or k in _URL_KEYS or k in _DATE_KEYS:
            continue
        if isinstance(v, (str, int, float, bool)):
            sv = _as_text(v)
            if sv and len(sv) <= 200:
                extras.append(f"{k}: {sv}")
        elif isinstance(v, list) and all(isinstance(x, (str, int, float, bool)) for x in v) and v:
            joined = ",".join(_as_text(x) for x in v[:10])
            if joined:
                extras.append(f"{k}: {joined}")
    if content:
        if extras:
            joined_extras = "；".join(extras[:8])
            if len(content) + len(joined_extras) + 3 <= MAX_SAFE_FIELD_CHARS:
                content = f"{content}（{joined_extras}）"
        return content[:MAX_SAFE_FIELD_CHARS]
    return "；".join(extras[:20])[:MAX_SAFE_FIELD_CHARS]


def _item_from_object(
    obj: dict[str, Any],
    *,
    source: str,
    uid_prefix: str,
    idx: int,
    field_map: dict[str, Any] | None = None,
) -> EvidenceItem | None:
    title = ""
    content = ""
    url = ""
    raw_score: Any = None
    published_at: Any = None
    src = ""
    if field_map:
        def _mapped(name: str) -> Any:
            aliases = field_map.get(name)
            if isinstance(aliases, str):
                aliases = [aliases]
            if not isinstance(aliases, list):
                return None
            for alias in aliases:
                val = _get_path(obj, str(alias))
                if val not in (None, ""):
                    return val
            return None

        title = _clip(_mapped("title"))
        content = _clip(_mapped("content"))
        url = _as_text(_mapped("url"))
        raw_score = _mapped("score")
        published_at = _as_text(_mapped("published_at")) or None
        src = _as_text(_mapped("source"))
    if not title:
        title = _clip(_first_key(obj, _TITLE_KEYS))
    if not content:
        content = _render_content(obj)
    if not url:
        url = _as_text(_first_key(obj, _URL_KEYS))
    if raw_score is None:
        raw_score = _first_key(obj, _SCORE_KEYS)
    if not published_at:
        published_at = _as_text(_first_key(obj, _DATE_KEYS)) or None
    if not src:
        src = _as_text(_first_key(obj, _SOURCE_KEYS))
    if not title and not content:
        return None
    return EvidenceItem(
        source=source,
        title=title[:500],
        content=content,
        url=url[:1000],
        score=_as_score(raw_score),
        published_at=published_at[:64] if published_at else None,
        meta={"origin": src} if src else {},
        uid=f"{uid_prefix}:{idx}",
        sources=[source],
    )


def _get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            if part in cur:
                cur = cur[part]
            else:
                return None
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            return None
    return cur


def _resolve_json_pointer(obj: Any, pointer: str) -> Any:
    if not pointer:
        return obj
    cur = obj
    for raw in pointer.lstrip("/").split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            cur = cur[int(token)]
        elif isinstance(cur, dict):
            if token not in cur:
                raise KeyError(token)
            cur = cur[token]
        else:
            raise KeyError(token)
    return cur


def _basic_schema_violation(obj: Any, schema: dict[str, Any] | None) -> bool:
    """轻量顶层 schema 检查（type/required），用于发现明显违约；复杂校验交给映射后检查。"""
    if not isinstance(schema, dict):
        return False
    stype = schema.get("type")
    if stype == "object" and not isinstance(obj, dict):
        return True
    if stype == "array" and not isinstance(obj, list):
        return True
    required = schema.get("required")
    return bool(
        isinstance(required, list)
        and isinstance(obj, dict)
        and any(k not in obj for k in required if isinstance(k, str))
    )


def _is_numeric_series(records: list[dict[str, Any]]) -> bool:
    if len(records) < 4:
        return False
    has_num = False
    for rec in records:
        if not isinstance(rec, dict) or not rec:
            return False
        for k, val in rec.items():
            if isinstance(val, bool):
                return False
            if isinstance(val, (int, float)):
                has_num = True
                continue
            if isinstance(val, str):
                if _NUMERIC_KEY_RE.search(str(k)) and re.fullmatch(r"-?\d+(?:\.\d+)?%?", val.strip()):
                    has_num = True
                    continue
                if _DATE_KEY_RE.search(str(k)) or re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", val.strip()):
                    continue
                return False
            return False
    return has_num


def _aggregate_series(records: list[dict[str, Any]], *, source: str, uid_prefix: str) -> EvidenceItem:
    def _short(rec: dict[str, Any]) -> str:
        return json.dumps(rec, ensure_ascii=False, separators=(",", ":"))[:400]

    content = (
        f"共 {len(records)} 条数值/时间序列记录；首条：{_short(records[0])}；末条：{_short(records[-1])}"
    )
    return EvidenceItem(
        source=source,
        title=f"数值序列（{len(records)} 条）",
        content=content,
        uid=f"{uid_prefix}:series",
        sources=[source],
        meta={"series_rows": len(records)},
    )


def _find_record_arrays(obj: Any) -> list[tuple[list[Any], list[Any]]]:
    """递归查找候选记录数组，返回 [(list, path)]。"""
    found: list[tuple[list[Any], list[Any]]] = []
    priority = {"results": 5, "items": 4, "records": 4, "rows": 4, "data": 3, "list": 3, "chunks": 2}
    queue: list[tuple[Any, list[Any], int]] = [(obj, [], 0)]
    while queue:
        cur, path, depth = queue.pop(0)
        if depth > 8:
            continue
        if isinstance(cur, list):
            if cur and any(isinstance(x, dict) for x in cur):
                found.append((cur, path))
            continue
        if isinstance(cur, dict):
            for key, val in cur.items():
                if isinstance(val, list) and val and any(isinstance(x, dict) for x in val):
                    # 优先常见包装键：把优先键排在前面（通过排序后取）
                    found.append((val, path + [key]))
                elif isinstance(val, (dict, list)):
                    queue.append((val, path + [key], depth + 1))
    found.sort(key=lambda entry: (priority.get(str(entry[1][-1]) if entry[1] else "", 0), len(entry[0])), reverse=True)
    return found


def _generic_items(
    obj: Any,
    *,
    source: str,
    uid_prefix: str,
    max_items: int,
) -> NormalizeResult:
    res = NormalizeResult(parse_mode="generic")
    arrays = _find_record_arrays(obj)
    if arrays:
        records = arrays[0][0]
        dict_records = [r for r in records if isinstance(r, dict)]
        res.rejected_count = len(records) - len(dict_records)
        if len(dict_records) >= 4 and _is_numeric_series(dict_records):
            res.items = [_aggregate_series(dict_records, source=source, uid_prefix=uid_prefix)]
            res.parse_mode = "generic:series"
            return res
        for idx, rec in enumerate(dict_records):
            item = _item_from_object(rec, source=source, uid_prefix=uid_prefix, idx=idx)
            if item is None:
                res.rejected_count += 1
                continue
            res.items.append(item)
            if len(res.items) >= max_items:
                if len(dict_records) > len(res.items):
                    res.truncated = True
                    res.warnings.append("max_items_truncated")
                break
        return res
    if isinstance(obj, dict):
        item = _item_from_object(obj, source=source, uid_prefix=uid_prefix, idx=0)
        if item:
            res.items = [item]
        return res
    if isinstance(obj, list):
        texts = [str(x).strip() for x in obj if isinstance(x, str) and str(x).strip()]
        if texts:
            content = "\n".join(texts)
            res.items = [
                EvidenceItem(
                    source=source,
                    content=content[:MAX_SAFE_FIELD_CHARS],
                    uid=f"{uid_prefix}:0",
                    sources=[source],
                )
            ]
        return res
    return res


def _contract_items(
    obj: Any,
    contract: dict[str, Any],
    *,
    source: str,
    uid_prefix: str,
    max_items: int,
) -> tuple[NormalizeResult | None, list[str]]:
    warnings: list[str] = []
    res = NormalizeResult(parse_mode="contract")
    raw_schema = contract.get("schema")
    schema: dict[str, Any] | None = raw_schema if isinstance(raw_schema, dict) else None
    if _basic_schema_violation(obj, schema):
        warnings.append("schema_violation")
    raw_adapter = contract.get("adapter")
    adapter: dict[str, Any] = raw_adapter if isinstance(raw_adapter, dict) else {}
    raw_fields = adapter.get("fields")
    fields: dict[str, Any] | None = raw_fields if isinstance(raw_fields, dict) else None
    pointer = str(adapter.get("items_pointer") or "")
    items_raw: Any
    if pointer:
        try:
            items_raw = _resolve_json_pointer(obj, pointer)
        except (KeyError, ValueError, IndexError):
            warnings.append("pointer_not_found")
            return None, warnings
    else:
        arrays = _find_record_arrays(obj)
        if isinstance(obj, list):
            items_raw = obj
        elif arrays:
            items_raw = arrays[0][0]
        else:
            # 单对象（契约可能描述单个结果）
            items_raw = [obj] if isinstance(obj, dict) else None
    if not isinstance(items_raw, list):
        warnings.append("items_not_list")
        return None, warnings
    for idx, raw in enumerate(items_raw):
        if not isinstance(raw, dict):
            res.rejected_count += 1
            continue
        item = _item_from_object(
            raw,
            source=source,
            uid_prefix=uid_prefix,
            idx=idx,
            field_map=fields if isinstance(fields, dict) else None,
        )
        if item is None:
            res.rejected_count += 1
            continue
        res.items.append(item)
        if len(res.items) >= max_items:
            if len(items_raw) > len(res.items):
                res.truncated = True
            break
    if items_raw and not res.items:
        warnings.append("all_items_rejected")
        return None, warnings
    res.warnings.extend(warnings)
    return res, warnings


def _text_chunks(text: str, *, source: str, uid_prefix: str, max_items: int) -> NormalizeResult:
    s = (text or "").strip()
    if not s:
        return NormalizeResult(parse_mode="text")
    # 按空行/标题切块（每块 ≤ TEXT_CHUNK_CHARS），不合并跨段
    parts = [p.strip() for p in re.split(r"\n\s*\n+|(?=^#{1,6}\s)", s, flags=re.MULTILINE) if p.strip()]
    chunks: list[str] = []
    for part in parts:
        while len(part) > TEXT_CHUNK_CHARS:
            chunks.append(part[:TEXT_CHUNK_CHARS])
            part = part[TEXT_CHUNK_CHARS:]
        if part.strip():
            chunks.append(part.strip())
    items = [
        EvidenceItem(
            source=source,
            content=chunk[:MAX_SAFE_FIELD_CHARS],
            uid=f"{uid_prefix}:t{i}",
            sources=[source],
        )
        for i, chunk in enumerate(chunks[:max_items])
    ]
    res = NormalizeResult(items=items, parse_mode="text")
    if len(chunks) > max_items:
        res.truncated = True
    return res


def normalize_tavily(data: Any, *, source: str = "tavily_search") -> NormalizeResult:
    """tavily_search 结果适配：{results:[{title,url,content,score,published_date}]}。"""
    records: list[Any] = []
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        records = data["results"]
    elif isinstance(data, list):
        records = data
    res = NormalizeResult(parse_mode="tavily")
    for idx, raw in enumerate(records):
        if not isinstance(raw, dict):
            res.rejected_count += 1
            continue
        content = _clip(raw.get("content") or raw.get("snippet") or raw.get("raw_content"))
        title = _clip(raw.get("title") or raw.get("name"))
        url = _as_text(raw.get("url") or raw.get("link"))
        published = _as_text(
            raw.get("published_date") or raw.get("published_at") or raw.get("publishedTime")
        ) or None
        if not title and not content:
            res.rejected_count += 1
            continue
        res.items.append(
            EvidenceItem(
                source=source,
                title=title[:500],
                content=content,
                url=url[:1000],
                score=_as_score(raw.get("score")),
                published_at=published[:64] if published else None,
                meta={"origin": _as_text(raw.get("source"))} if raw.get("source") else {},
                uid=f"{source}:{idx}",
                sources=[source],
            )
        )
    return res


def normalize_retriever(
    data: Any,
    *,
    retriever_id: str = "",
    title: str = "",
    source: str | None = None,
) -> NormalizeResult:
    """RAGFlow retriever 结果适配：{results:[{content,source,score}]}。"""
    label = source or f"retriever:{title or retriever_id or 'unknown'}"
    records: list[Any] = []
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        records = data["results"]
    elif isinstance(data, list):
        records = data
    res = NormalizeResult(parse_mode="retriever")
    for idx, raw in enumerate(records):
        if not isinstance(raw, dict):
            res.rejected_count += 1
            continue
        content = _clip(raw.get("content") or raw.get("text") or raw.get("snippet"))
        src = _as_text(raw.get("source") or raw.get("document_keyword") or raw.get("title"))
        if not content:
            res.rejected_count += 1
            continue
        res.items.append(
            EvidenceItem(
                source=label,
                title=_clip(raw.get("title") or src)[:500],
                content=content,
                url=_as_text(raw.get("url")),
                score=_as_score(raw.get("score") if raw.get("score") is not None else raw.get("similarity")),
                published_at=_as_text(raw.get("published_at") or raw.get("date")) or None,
                meta={"retriever_id": retriever_id, "origin": src},
                uid=f"{label}:{idx}",
                sources=[label],
            )
        )
    return res


def normalize_generic_tool(data: Any, *, source: str, max_items: int = 30) -> NormalizeResult:
    """remote/自定义工具结果适配：尝试结构化 JSON 拆条，否则文本切块/raw fallback。"""
    if data is None:
        return NormalizeResult(parse_mode="remote_tool")
    uid_prefix = hashlib.blake2b(source.encode("utf-8"), digest_size=3).hexdigest()
    uid_prefix = f"{source}:{uid_prefix}"
    if isinstance(data, str):
        parsed = parse_json_output(data)
        if parsed is None:
            res = _text_chunks(data, source=source, uid_prefix=uid_prefix, max_items=max_items)
            res.parse_mode = "remote_tool"
            return res
        data = parsed
    res = _generic_items(data, source=source, uid_prefix=uid_prefix, max_items=max_items)
    res.parse_mode = "remote_tool"
    if not res.items:
        text = serialize_for_fallback(data)
        res = NormalizeResult(
            items=[
                EvidenceItem(
                    source=source,
                    content=text[:MAX_SAFE_FIELD_CHARS],
                    uid=f"{uid_prefix}:raw",
                    sources=[source],
                )
            ]
            if text
            else [],
            parse_mode="remote_tool",
            truncated=True,
            warnings=["raw_fallback"],
        )
    return res


def serialize_for_fallback(data: Any) -> str:
    try:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:  # noqa: BLE001
        return str(data)


def normalize_skill(data: Any, *, max_items: int = 30, source: str | None = None) -> NormalizeResult:
    """invoke_skill ToolResult.data 适配（仅 status=ok 参与；失败返回 skipped）。"""
    if not isinstance(data, dict):
        return NormalizeResult(parse_mode="skipped", warnings=["skill_not_dict"])
    status = str(data.get("status") or "")
    if status in ("failed", "error") or (data.get("error") and status != "ok"):
        return NormalizeResult(parse_mode="skipped", warnings=["skill_failed"])
    if status and status != "ok":
        return NormalizeResult(parse_mode="skipped", warnings=[f"skill_status:{status}"])
    skill_name = str(data.get("skill") or "unknown")
    src = source or f"skill:{skill_name}"
    uid_prefix = f"{src}:{hashlib.blake2b(skill_name.encode('utf-8'), digest_size=3).hexdigest()}"
    raw_contract = data.get("output_contract")
    contract: dict[str, Any] | None = raw_contract if isinstance(raw_contract, dict) else None
    raw_output = data.get("output")
    structured = data.get("structured")
    truncated_input = bool(data.get("truncated"))
    obj: Any = None

    # LLM/文本型技能 / 契约声明 text
    if isinstance(raw_output, str) or raw_output is None:
        text = raw_output if isinstance(raw_output, str) else ""
        if isinstance(structured, (dict, list)):
            obj = structured
        else:
            obj = parse_json_output(text)
        if obj is None:
            if not text.strip():
                res = NormalizeResult(parse_mode="text")
                res.truncated = truncated_input
                return res
            res = _text_chunks(text, source=src, uid_prefix=uid_prefix, max_items=max_items)
            res.truncated = res.truncated or truncated_input
            if contract and str(contract.get("format") or "json") == "json":
                res.warnings.append("json_parse_failed")
            return res
    elif isinstance(raw_output, (dict, list)):
        obj = raw_output
    else:
        return NormalizeResult(parse_mode="raw_fallback", warnings=["unsupported_output"])

    if contract and str(contract.get("format") or "json") == "json":
        contract_res, warnings = _contract_items(
            obj, contract, source=src, uid_prefix=uid_prefix, max_items=max_items
        )
        if contract_res is not None:
            contract_res.truncated = contract_res.truncated or truncated_input
            return contract_res
        # 契约失败 → 通用探测兜底
        generic = _generic_items(obj, source=src, uid_prefix=uid_prefix, max_items=max_items)
        generic.warnings = warnings + ["contract_fallback_generic"] + generic.warnings
        generic.parse_mode = "generic"
        generic.truncated = generic.truncated or truncated_input
        return generic

    res = _generic_items(obj, source=src, uid_prefix=uid_prefix, max_items=max_items)
    res.truncated = res.truncated or truncated_input
    if not res.items:
        # 全部解析失败 → raw_fallback 保留截断原文
        text = raw_output if isinstance(raw_output, str) else json.dumps(obj, ensure_ascii=False)
        res = NormalizeResult(
            items=[
                EvidenceItem(
                    source=src,
                    content=text.strip()[:MAX_SAFE_FIELD_CHARS],
                    uid=f"{uid_prefix}:raw",
                    sources=[src],
                )
            ]
            if text.strip()
            else [],
            parse_mode="raw_fallback",
            truncated=True,
            warnings=["raw_fallback"],
        )
    return res
