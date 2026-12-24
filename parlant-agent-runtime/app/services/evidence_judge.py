"""多信源语义冲突判定（阶段 2）：LLM 单次批量调用 + 代码回查校验。

当前默认 `use_llm_judge=false` 不启用；启用后仅当存活证据 ≥2 时调用一次批量 LLM（> llm_max_items 分片，
并发 ≤2），由代码强制校验：
- verdict 必须是 conflict；
- 每条冲突至少 2 个不同且存在的 item_id；
- 每个 value 必须能在对应 item 的 title/content 中回查（规范化后匹配）；
- 冲突总数 ≤ max_conflicts；任何超时/异常/非法 JSON → 不判冲突（fallback_reason），不抛异常。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from app.models.definition import EvidenceFusionConfig
from app.services.evidence_fusion import EvidenceItem
from app.services.evidence_normalize import normalize_text, parse_json_output
from app.utils.log_format import current_trace_id, log_warning

logger = structlog.get_logger()

LLMCaller = Callable[[list[dict[str, str]], float], Awaitable[str]]

_SYSTEM_PROMPT = """你是证据一致性校验器。只判断下面多条证据之间是否存在对同一事实、指标或事件的明确矛盾。
规则：
1. 只有主体相同、指标/事实相同、口径/期间一致，且取值或表述互相矛盾时才输出冲突；
2. 不同期间（如 2026H1 与 2026Q3）、不同指标、不同事件、单纯措辞差异、信息不足，都不得判为冲突；
3. 每条冲突必须涉及至少两个不同的 item_id，且 value 必须直接引用对应证据原文中的数值/日期/短语；
4. 不确定就不输出（宁缺毋滥）；
5. 只输出严格 JSON，不要 Markdown/解释：
{"conflicts":[{"claim":"简短事实描述","sources":[{"item_id":1,"source":"来源","value":"原文取值"},{"item_id":2,"source":"来源","value":"原文取值"}],"verdict":"conflict"}]}
无冲突时输出 {"conflicts":[]}。"""


@dataclass
class ConflictJudgeResult:
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    rejected_count: int = 0
    called: bool = False
    fallback_reason: str = ""
    elapsed_ms: float = 0.0


async def _acompletion(**kwargs: Any) -> Any:
    import litellm

    return await litellm.acompletion(**kwargs)


def _model_settings() -> tuple[str, str | None, str | None]:
    return (
        os.environ.get("LITELLM_PROVIDER_MODEL_NAME", "").strip(),
        os.environ.get("LITELLM_PROVIDER_BASE_URL") or None,
        os.environ.get("LITELLM_PROVIDER_API_KEY") or None,
    )


def _reasoning_hints(model: str, base_url: str | None) -> dict[str, Any]:
    if "deepseek" in model.lower():
        base = (base_url or "").lower()
        if "openrouter" in base:
            return {"reasoning": {"enabled": False}}
        if "api.deepseek.com" in base:
            return {"extra_body": {"thinking": {"type": "disabled"}}}
    return {}


async def _call_llm(messages: list[dict[str, str]], timeout: float) -> str:
    model, base_url, api_key = _model_settings()
    if not model:
        raise RuntimeError("未配置 LITELLM_PROVIDER_MODEL_NAME")
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": 1200,
    }
    if base_url:
        kwargs["base_url"] = base_url
    if api_key:
        kwargs["api_key"] = api_key
    kwargs.update(_reasoning_hints(model, base_url))
    response = await asyncio.wait_for(_acompletion(**kwargs), timeout=timeout)
    choices = getattr(response, "choices", None) or []
    if not choices:
        return ""
    msg = getattr(choices[0], "message", None)
    return str(getattr(msg, "content", None) or "")


def _value_in_item_text(value: str, item: EvidenceItem) -> bool:
    norm_value = normalize_text(value)
    if not norm_value:
        return False
    variants = {norm_value, norm_value.replace(",", "")}
    text = normalize_text(f"{item.title} {item.content}").replace(",", "")
    return any(v and v in text for v in variants)


def _validate_conflicts(
    raw_conflicts: Any,
    item_by_id: dict[int, EvidenceItem],
) -> tuple[list[dict[str, Any]], int]:
    valid: list[dict[str, Any]] = []
    rejected = 0
    if not isinstance(raw_conflicts, list):
        return [], 1
    for raw in raw_conflicts:
        if not isinstance(raw, dict):
            rejected += 1
            continue
        if str(raw.get("verdict") or "").strip().lower() != "conflict":
            rejected += 1
            continue
        claim = str(raw.get("claim") or "").strip()[:200]
        sources_raw = raw.get("sources")
        if not claim or not isinstance(sources_raw, list) or len(sources_raw) < 2:
            rejected += 1
            continue
        checked: list[dict[str, Any]] = []
        ok = True
        for src in sources_raw:
            if not isinstance(src, dict):
                ok = False
                break
            raw_item_id = src.get("item_id")
            if raw_item_id is None or isinstance(raw_item_id, bool):
                ok = False
                break
            try:
                item_id = int(str(raw_item_id))
            except (TypeError, ValueError):
                ok = False
                break
            item = item_by_id.get(item_id)
            if item is None:
                ok = False
                break
            value = str(src.get("value") or "").strip()
            if not value or not _value_in_item_text(value, item):
                ok = False
                break
            checked.append(
                {
                    "item_id": item_id,
                    "source": str(src.get("source") or item.source)[:80],
                    "value": value[:200],
                }
            )
        if not ok or len({c["item_id"] for c in checked}) < 2:
            rejected += 1
            continue
        valid.append({"claim": claim, "sources": checked})
    return valid, rejected


async def _judge_chunk(
    chunk: list[dict[str, Any]],
    item_by_id: dict[int, EvidenceItem],
    query: str,
    config: EvidenceFusionConfig,
    caller: LLMCaller,
) -> tuple[list[dict[str, Any]], int, str]:
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps({"question": query[:500], "items": chunk}, ensure_ascii=False),
        },
    ]
    timeout = float(config.llm_timeout_seconds)
    try:
        content = await asyncio.wait_for(caller(messages, timeout), timeout=timeout)
    except TimeoutError:
        return [], 0, "timeout"
    except Exception as exc:  # noqa: BLE001 - 失败降级不判冲突
        log_warning(
            logger,
            "evidence-judge",
            f"LLM 调用失败（降级不判冲突）：{type(exc).__name__}: {exc}",
            trace_id=current_trace_id(),
        )
        return [], 0, "llm_error"
    parsed = parse_json_output(content)
    if not isinstance(parsed, dict) or "conflicts" not in parsed:
        return [], 0, "json_parse_failed"
    valid, rejected = _validate_conflicts(parsed.get("conflicts"), item_by_id)
    return valid, rejected, ""


async def judge_conflicts(
    items: list[EvidenceItem],
    query: str,
    config: EvidenceFusionConfig,
    *,
    caller: LLMCaller | None = None,
) -> ConflictJudgeResult:
    """LLM 单次批量冲突判定（默认由 hook 在 use_llm_judge=true 且存活 ≥2 时调用）。"""
    started = time.monotonic()
    if len(items) < 2:
        return ConflictJudgeResult()
    item_by_id = {idx + 1: it for idx, it in enumerate(items)}
    entries = [
        {
            "item_id": idx + 1,
            "source": it.source,
            "title": it.title[:120],
            "content": (it.content or "")[: config.max_item_chars],
        }
        for idx, it in enumerate(items)
    ]
    chunk_size = max(2, int(config.llm_max_items))
    chunks = [entries[i : i + chunk_size] for i in range(0, len(entries), chunk_size)]
    call = caller or _call_llm
    sem = asyncio.Semaphore(2)

    async def run_chunk(chunk: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, str]:
        async with sem:
            return await _judge_chunk(chunk, item_by_id, query, config, call)

    results = await asyncio.gather(*(run_chunk(c) for c in chunks), return_exceptions=True)
    conflicts: list[dict[str, Any]] = []
    rejected = 0
    fallback = ""
    for res in results:
        if isinstance(res, BaseException):
            fallback = fallback or "judge_error"
            continue
        valid, rej, fb = res
        conflicts.extend(valid)
        rejected += rej
        if fb and not fallback:
            fallback = fb
    conflicts = conflicts[: max(1, int(config.max_conflicts))]
    elapsed = round((time.monotonic() - started) * 1000, 2)
    return ConflictJudgeResult(
        conflicts=conflicts,
        rejected_count=rejected,
        called=True,
        fallback_reason=fallback,
        elapsed_ms=elapsed,
    )


_RERANK_SYSTEM_PROMPT = """你是证据相关性重排器。根据用户问题，为每条证据的相关度打 0 到 1 分（1=直接回答，0=完全无关）。
只输出严格 JSON，不要 Markdown/解释：
{"scores":[{"item_id":1,"score":0.9}]}
必须为每个 item_id 输出一个 0~1 的数字。"""


@dataclass
class RerankJudgeResult:
    scores: dict[int, float] = field(default_factory=dict)
    rejected_count: int = 0
    called: bool = False
    fallback_reason: str = ""
    elapsed_ms: float = 0.0


async def rerank_with_llm(
    items: list[EvidenceItem],
    query: str,
    config: EvidenceFusionConfig,
    *,
    caller: LLMCaller | None = None,
) -> RerankJudgeResult:
    """可选 LLM reranker：一次批量调用为存活证据打相关性分（失败保持原排序）。"""
    started = time.monotonic()
    if len(items) < 2:
        return RerankJudgeResult()
    entries = [
        {
            "item_id": idx + 1,
            "source": it.source,
            "title": it.title[:120],
            "content": (it.content or "")[: config.max_item_chars],
        }
        for idx, it in enumerate(items)
    ]
    messages = [
        {"role": "system", "content": _RERANK_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps({"question": query[:500], "items": entries}, ensure_ascii=False),
        },
    ]
    timeout = float(config.llm_timeout_seconds)
    call = caller or _call_llm
    try:
        content = await asyncio.wait_for(call(messages, timeout), timeout=timeout)
    except TimeoutError:
        return RerankJudgeResult(
            called=True,
            fallback_reason="timeout",
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
        )
    except Exception as exc:  # noqa: BLE001 - 失败保持原排序
        log_warning(
            logger,
            "evidence-judge",
            f"rerank LLM 调用失败（降级）：{type(exc).__name__}: {exc}",
            trace_id=current_trace_id(),
        )
        return RerankJudgeResult(
            called=True,
            fallback_reason="llm_error",
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
        )
    parsed = parse_json_output(content)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("scores"), list):
        return RerankJudgeResult(
            called=True,
            fallback_reason="json_parse_failed",
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
        )
    scores: dict[int, float] = {}
    rejected = 0
    for raw in parsed["scores"]:
        if not isinstance(raw, dict):
            rejected += 1
            continue
        raw_id = raw.get("item_id")
        if raw_id is None or isinstance(raw_id, bool):
            rejected += 1
            continue
        try:
            item_id = int(str(raw_id))
        except (TypeError, ValueError):
            rejected += 1
            continue
        if not (1 <= item_id <= len(items)):
            rejected += 1
            continue
        raw_score = raw.get("score")
        if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
            rejected += 1
            continue
        score = float(raw_score)
        if not (0.0 <= score <= 1.0):
            rejected += 1
            continue
        scores[item_id] = score
    if not scores:
        return RerankJudgeResult(
            scores={},
            rejected_count=rejected,
            called=True,
            fallback_reason="scores_invalid",
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
        )
    return RerankJudgeResult(
        scores=scores,
        rejected_count=rejected,
        called=True,
        elapsed_ms=round((time.monotonic() - started) * 1000, 2),
    )
