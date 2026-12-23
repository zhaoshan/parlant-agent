"""技能输出契约（output_contract）解析/校验/样本契约测试（docs/specs/evidence-fusion.md）。

技能可在 SKILL.md frontmatter 的 ``output_contract`` 或包内 ``output_contract.json`` 声明输出契约：
- format: json | text
- schema: 可选 JSON Schema（描述技能 output JSON；推荐直接返回 canonical ``results[]``）
- adapter: 可选旧格式映射（items_pointer JSON Pointer + fields 字段别名）

本模块只做确定性校验/轻量样本测试（不调用 LLM）；运行期归一化在 runtime
app/services/evidence_normalize.py。为兼容旧技能，契约完全可选。
"""

from __future__ import annotations

import json
import re
from typing import Any

ALLOWED_FORMATS = ("json", "text")
_JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
_POINTER_ESCAPE_RE = re.compile(r"~1|~0")


class ContractError(ValueError):
    """契约本身非法（调用方映射为 SKILL_INVALID_SPEC）。"""


def resolve_output_contract(
    frontmatter: dict[str, Any] | None,
    files: dict[str, bytes] | None = None,
) -> dict[str, Any] | None:
    """从 frontmatter 或 output_contract.json 解析契约；非法抛 ContractError。"""
    fm = frontmatter or {}
    contract: Any = fm.get("output_contract")
    if contract is None:
        raw = (files or {}).get("output_contract.json")
        if raw is not None:
            try:
                contract = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception as exc:
                raise ContractError(f"output_contract.json 不是合法 JSON：{exc}") from exc
    if contract is None:
        return None
    errors = validate_output_contract(contract)
    if errors:
        raise ContractError("；".join(errors))
    return contract


def _validate_schema_node(node: Any, path: str, errors: list[str]) -> None:
    if isinstance(node, bool):
        return
    if not isinstance(node, dict):
        errors.append(f"{path} 必须是 JSON Schema 对象或布尔值")
        return
    t = node.get("type")
    if t is not None:
        if isinstance(t, str):
            if t not in _JSON_TYPES:
                errors.append(f"{path}.type 非法：{t!r}")
        elif isinstance(t, list):
            if not t or any(not isinstance(x, str) or x not in _JSON_TYPES for x in t):
                errors.append(f"{path}.type 列表非法")
        else:
            errors.append(f"{path}.type 必须是字符串或字符串列表")
    required = node.get("required")
    if required is not None and (
        not isinstance(required, list) or any(not isinstance(x, str) for x in required)
    ):
        errors.append(f"{path}.required 必须是字符串列表")
    props = node.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            errors.append(f"{path}.properties 必须是对象")
        else:
            for k, v in props.items():
                if not isinstance(k, str):
                    errors.append(f"{path}.properties 的键必须是字符串")
                else:
                    _validate_schema_node(v, f"{path}.properties.{k}", errors)
    items = node.get("items")
    if items is not None:
        _validate_schema_node(items, f"{path}.items", errors)
    ref = node.get("$ref")
    if ref is not None and not isinstance(ref, str):
        errors.append(f"{path}.$ref 必须是字符串")


def validate_output_contract(contract: Any) -> list[str]:
    """校验契约结构；返回错误列表（空=合法）。"""
    errors: list[str] = []
    if not isinstance(contract, dict):
        return ["output_contract 必须是对象"]
    fmt = contract.get("format", "json")
    if not isinstance(fmt, str) or fmt not in ALLOWED_FORMATS:
        errors.append(f"output_contract.format 非法：{fmt!r}（只支持 json / text）")
    cv = contract.get("contract_version")
    if cv is not None and not isinstance(cv, str):
        errors.append("output_contract.contract_version 必须是字符串")
    schema = contract.get("schema")
    if schema is not None:
        _validate_schema_node(schema, "output_contract.schema", errors)
    adapter = contract.get("adapter")
    if adapter is not None:
        if not isinstance(adapter, dict):
            errors.append("output_contract.adapter 必须是对象")
        else:
            ptr = adapter.get("items_pointer")
            if ptr is not None and (not isinstance(ptr, str) or (ptr != "" and not ptr.startswith("/"))):
                errors.append("output_contract.adapter.items_pointer 必须是 JSON Pointer（以 / 开头）或空")
            fields = adapter.get("fields")
            if fields is not None:
                if not isinstance(fields, dict):
                    errors.append("output_contract.adapter.fields 必须是对象")
                else:
                    for k, v in fields.items():
                        if not isinstance(k, str):
                            errors.append("adapter.fields 的键必须是字符串")
                        elif isinstance(v, str):
                            if not v.strip():
                                errors.append(f"adapter.fields.{k} 不能为空")
                        elif isinstance(v, list):
                            if not v or any(not isinstance(x, str) or not x.strip() for x in v):
                                errors.append(f"adapter.fields.{k} 必须是非空字符串列表")
                        else:
                            errors.append(f"adapter.fields.{k} 必须是字符串或字符串列表")
    return errors


def _resolve_pointer(obj: Any, pointer: str) -> Any:
    if not pointer:
        return obj
    cur = obj
    for raw in pointer.lstrip("/").split("/"):
        token = _POINTER_ESCAPE_RE.sub(lambda m: "~" if m.group(0) == "~0" else "/", raw)
        if isinstance(cur, list):
            try:
                cur = cur[int(token)]
            except (ValueError, IndexError) as exc:
                raise KeyError(f"pointer 数组下标无效：{token}") from exc
        elif isinstance(cur, dict):
            if token not in cur:
                raise KeyError(f"pointer 段不存在：{token}")
            cur = cur[token]
        else:
            raise KeyError(f"pointer 无法继续解析：{token}")
    return cur


def _get_field(item: Any, path: str) -> Any:
    cur = item
    for part in path.split("."):
        if isinstance(cur, dict):
            if part in cur:
                cur = cur[part]
            else:
                return None
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return None
    return cur


def _find_items(obj: Any, contract: dict[str, Any]) -> list[Any] | None:
    raw_adapter = contract.get("adapter")
    adapter: dict[str, Any] = raw_adapter if isinstance(raw_adapter, dict) else {}
    ptr = str(adapter.get("items_pointer") or "")
    if ptr:
        try:
            found = _resolve_pointer(obj, ptr)
        except KeyError:
            return None
        return found if isinstance(found, list) else None
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for key in ("results", "items", "records", "rows", "data", "list"):
            val = obj.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for k2 in ("results", "items", "records", "rows", "list", "chunks"):
                    v2 = val.get(k2)
                    if isinstance(v2, list):
                        return v2
    return None


def check_sample_output(contract: dict[str, Any], sample_text: str) -> dict[str, Any]:
    """对一份样本输出跑契约解析（轻量确定性检查，供预检/契约测试）。"""
    fmt = str(contract.get("format") or "json")
    if fmt == "text":
        return {"ok": True, "item_count": 1 if sample_text.strip() else 0, "error": ""}
    try:
        parsed = json.loads(sample_text)
    except Exception as exc:  # noqa: BLE001 - 样本非法 JSON
        return {"ok": False, "item_count": 0, "error": f"样本不是合法 JSON：{exc}"}

    raw_adapter = contract.get("adapter")
    adapter: dict[str, Any] = raw_adapter if isinstance(raw_adapter, dict) else {}
    raw_fields = adapter.get("fields")
    fields: dict[str, Any] = raw_fields if isinstance(raw_fields, dict) else {}
    items = _find_items(parsed, contract)
    if items is None:
        return {"ok": False, "item_count": 0, "error": "未找到条目数组（可配置 adapter.items_pointer）"}
    valid = 0
    rejected = 0
    for raw in items:
        if not isinstance(raw, dict):
            rejected += 1
            continue
        content = ""
        title = ""
        if fields:
            content_val = _get_field(raw, _first_alias(fields.get("content")))
            title_val = _get_field(raw, _first_alias(fields.get("title")))
            content = _as_text(content_val)
            title = _as_text(title_val)
        else:
            title = _as_text(raw.get("title") or raw.get("name"))
            content = _as_text(raw.get("content") or raw.get("summary") or raw.get("text"))
        if not content and not title:
            # 通用兜底：对象有任意标量字段即可渲染
            scalars = [v for v in raw.values() if isinstance(v, (str, int, float, bool))]
            if not scalars:
                rejected += 1
                continue
        valid += 1
    if items and valid == 0:
        return {"ok": False, "item_count": 0, "error": f"全部 {len(items)} 条无法解析为条目"}
    return {"ok": True, "item_count": valid, "rejected_count": rejected, "error": ""}


def _first_alias(val: Any) -> str:
    if isinstance(val, list) and val:
        return str(val[0])
    return str(val or "")


def _as_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (int, float, bool)):
        return str(val)
    return ""


def run_contract_samples(
    contract: dict[str, Any] | None,
    frontmatter: dict[str, Any] | None,
    files: dict[str, bytes] | None,
) -> list[dict[str, Any]]:
    """收集样本（frontmatter.output_sample 或 samples/*）并跑契约测试。"""
    if not contract:
        return []
    fm = frontmatter or {}
    samples: list[tuple[str, str]] = []
    raw_sample = fm.get("output_sample")
    if raw_sample is not None:
        if isinstance(raw_sample, str):
            samples.append(("frontmatter.output_sample", raw_sample))
        else:
            samples.append(("frontmatter.output_sample", json.dumps(raw_sample, ensure_ascii=False)))
    for path in sorted((files or {}).keys()):
        if not path.startswith("samples/"):
            continue
        if path.endswith(("/.DS_Store", "Thumbs.db")):
            continue
        raw = (files or {})[path].decode("utf-8", errors="replace")
        samples.append((path, raw))
    checks: list[dict[str, Any]] = []
    for label, text in samples:
        res = check_sample_output(contract, text)
        checks.append({"sample": label, **res})
    return checks
