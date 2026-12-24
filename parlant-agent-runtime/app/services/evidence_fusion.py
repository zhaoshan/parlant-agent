"""证据去重 / 相关性打分 / 过滤 / 注入块构建（docs/specs/evidence-fusion.md §4-5 阶段1）。

确定性优先：embedding 不可用/失败时自动降级为确定性分量重归一化；本阶段不做 LLM 判定。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from app.models.definition import AgentDefinition, EvidenceFusionConfig
from app.services.evidence_normalize import EvidenceItem, normalize_text, normalize_url
from app.utils.log_format import current_trace_id, log_warning

logger = structlog.get_logger()

Embedder = Callable[[list[str]], Awaitable[list[list[float]] | None]]

LOW_CONFIDENCE_DIRECTIVE = (
    "未获取到足够置信度的资料，回答应说明暂未查到可靠信息并建议用户核实或转人工，"
    "不得凭模型记忆编造具体数据。"
)
NO_RESULTS_DIRECTIVE = (
    "未检索到相关资料，回答应说明暂未查到相关数据并建议用户核实或转人工，"
    "不得凭模型记忆编造具体数据。"
)
CONFLICT_DIRECTIVE = (
    "多个数据源数据矛盾，回答时必须说明存在分歧并建议用户核实，"
    "不得将单一数值/结论作为确定事实。"
)


# ---------------------------------------------------------------- 配置解析
def _env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str) -> float | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _env_int(name: str) -> int | None:
    val = _env_float(name)
    return int(val) if val is not None else None


def _env_config_dict() -> dict[str, Any]:
    data: dict[str, Any] = {}
    mapping: dict[str, tuple[str, Callable[[str], Any]]] = {
        "enabled": ("EVIDENCE_FUSION_ENABLED", _env_bool),
        "min_final_score": ("EVIDENCE_FUSION_MIN_FINAL_SCORE", _env_float),
        "top_k": ("EVIDENCE_FUSION_TOP_K", _env_int),
        "use_embedding": ("EVIDENCE_FUSION_USE_EMBEDDING", _env_bool),
        "use_llm_judge": ("EVIDENCE_FUSION_USE_LLM_JUDGE", _env_bool),
        "use_llm_rerank": ("EVIDENCE_FUSION_USE_LLM_RERANK", _env_bool),
        "conflict_tolerance": ("EVIDENCE_FUSION_CONFLICT_TOLERANCE", _env_float),
        "max_items": ("EVIDENCE_FUSION_MAX_ITEMS", _env_int),
        "max_item_chars": ("EVIDENCE_FUSION_MAX_ITEM_CHARS", _env_int),
        "max_prompt_chars": ("EVIDENCE_FUSION_MAX_PROMPT_CHARS", _env_int),
        "llm_timeout_seconds": ("EVIDENCE_FUSION_LLM_TIMEOUT_SECONDS", _env_float),
        "llm_max_items": ("EVIDENCE_FUSION_LLM_MAX_ITEMS", _env_int),
        "max_conflicts": ("EVIDENCE_FUSION_MAX_CONFLICTS", _env_int),
    }
    for key, (env_name, parser) in mapping.items():
        val = parser(env_name)
        if val is not None:
            data[key] = val
    weights: dict[str, Any] = {}
    for key, env_name in (
        ("alpha", "EVIDENCE_FUSION_WEIGHT_ALPHA"),
        ("beta", "EVIDENCE_FUSION_WEIGHT_BETA"),
        ("gamma", "EVIDENCE_FUSION_WEIGHT_GAMMA"),
        ("delta", "EVIDENCE_FUSION_WEIGHT_DELTA"),
    ):
        val = _env_float(env_name)
        if val is not None:
            weights[key] = val
    if weights:
        data["weights"] = weights
    return data


def _base_config() -> EvidenceFusionConfig:
    data = _env_config_dict()
    try:
        return EvidenceFusionConfig.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - 非法 env 配置回退默认并告警
        log_warning(logger, "evidence-fusion", f"env 配置非法，回退默认：{exc}", trace_id=current_trace_id())
        return EvidenceFusionConfig()


def _apply_config_override(
    base: EvidenceFusionConfig, override: dict[str, Any] | None, *, source: str
) -> EvidenceFusionConfig:
    if not isinstance(override, dict) or not override:
        return base
    try:
        merged = base.model_dump()
        known = set(EvidenceFusionConfig.model_fields)
        ov = {k: v for k, v in override.items() if k in known}
        if not ov:
            return base
        if "weights" in ov and isinstance(ov["weights"], dict):
            merged["weights"] = {**merged.get("weights", {}), **ov["weights"]}
            ov = {k: v for k, v in ov.items() if k != "weights"}
        merged.update(ov)
        return EvidenceFusionConfig.model_validate(merged)
    except Exception as exc:  # noqa: BLE001 - 单层覆盖非法不阻断，忽略该层
        log_warning(
            logger,
            "evidence-fusion",
            f"{source} 配置非法，忽略该层覆盖：{exc}",
            trace_id=current_trace_id(),
        )
        return base


def resolve_effective_config(
    definition: AgentDefinition | None,
    platform_config: dict[str, Any] | None = None,
) -> EvidenceFusionConfig:
    """有效配置优先级：Agent 定义 > 平台配置（MySQL）> env > 默认。"""
    cfg = _apply_config_override(_base_config(), platform_config, source="平台")
    override = getattr(definition, "evidence_fusion", None) if definition is not None else None
    if override is not None:
        cfg = _apply_config_override(cfg, override.model_dump(exclude_unset=True), source="定义")
    return cfg


# 平台配置 TTL 缓存（进程内仅加速；真值在 MySQL；失败回退旧缓存/env）
_platform_config_cache: dict[str, Any] = {"value": {}, "fetched_at": 0.0}


def clear_platform_config_cache() -> None:
    _platform_config_cache["value"] = {}
    _platform_config_cache["fetched_at"] = 0.0


async def fetch_platform_config(*, force: bool = False) -> dict[str, Any]:
    """拉取 server 平台配置（evidence_fusion）；TTL 缓存，失败回退旧缓存，不抛异常。"""
    try:
        from app.config import get_settings

        settings = get_settings()
    except Exception:  # noqa: BLE001 - 配置异常回退空
        return {}
    now = time.monotonic()
    ttl = float(getattr(settings, "platform_config_cache_ttl_seconds", 30.0) or 30.0)
    cached_at = float(_platform_config_cache.get("fetched_at") or 0.0)
    if not force and cached_at > 0 and now - cached_at < ttl:
        return dict(_platform_config_cache.get("value") or {})
    url = f"{settings.server_base_url}/api/internal/settings/evidence_fusion"
    headers: dict[str, str] = {}
    if settings.internal_token:
        headers["X-Internal-Token"] = settings.internal_token
    timeout = float(getattr(settings, "platform_config_fetch_timeout_seconds", 1.0) or 1.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        value = data.get("value") if isinstance(data, dict) else {}
        if not isinstance(value, dict):
            value = {}
        _platform_config_cache["value"] = value
        _platform_config_cache["fetched_at"] = time.monotonic()
        return dict(value)
    except Exception as exc:  # noqa: BLE001 - 平台配置失败回退旧缓存/env
        log_warning(
            logger,
            "evidence-fusion",
            f"平台配置拉取失败（回退缓存/env）：{type(exc).__name__}: {exc}",
            trace_id=current_trace_id(),
        )
        return dict(_platform_config_cache.get("value") or {})


async def resolve_effective_config_async(definition: AgentDefinition | None) -> EvidenceFusionConfig:
    platform = await fetch_platform_config()
    return resolve_effective_config(definition, platform)


# ---------------------------------------------------------------- 去重
def _item_text(item: EvidenceItem) -> str:
    return normalize_text(f"{item.title} {item.content}".strip())


def _simhash(text: str) -> int:
    s = text[:2000]
    if len(s) < 3:
        shingles = [s] if s else []
    else:
        shingles = [s[i : i + 3] for i in range(len(s) - 2)]
    if not shingles:
        return 0
    vec = [0] * 64
    for sh in shingles:
        h = int.from_bytes(hashlib.blake2b(sh.encode("utf-8"), digest_size=8).digest(), "big")
        for bit in range(64):
            vec[bit] += 1 if (h >> bit) & 1 else -1
    out = 0
    for bit, v in enumerate(vec):
        if v > 0:
            out |= 1 << bit
    return out


def _merge_item(into: EvidenceItem, other: EvidenceItem) -> None:
    srcs = list(dict.fromkeys([*into.sources, *other.sources]))
    into.sources = srcs
    into.multi_source_count = len(srcs)
    if other.score is not None and (into.score is None or other.score > into.score):
        into.score = other.score
    if len(other.content) > len(into.content) and other.content:
        into.content = other.content
    if not into.title and other.title:
        into.title = other.title
    if not into.url and other.url:
        into.url = other.url
    if not into.published_at and other.published_at:
        into.published_at = other.published_at
    if other.meta:
        into.meta = {**other.meta, **into.meta}


MAX_LOG_DETAIL_ITEMS = 50
CONTENT_PREVIEW_CHARS = 50


def item_log_brief(
    item: EvidenceItem,
    *,
    merged_into: str = "",
    merge_reason: str = "",
) -> dict[str, Any]:
    """日志用条目摘要（不记录全文）：content 仅前 50 字符、标题/URL 截断。"""
    content = " ".join((item.content or "").split())[:CONTENT_PREVIEW_CHARS]
    out: dict[str, Any] = {
        "source": item.source,
        "title": (item.title or "")[:40],
        "content_preview": content,
        "url": (item.url or "")[:120],
        "score": round(item.score, 4) if item.score is not None else None,
        "sources": list(item.sources or [item.source]),
    }
    if merged_into:
        out["merged_into"] = merged_into
    if merge_reason:
        out["merge_reason"] = merge_reason
    return out


def _dedupe_items_with_report(items: list[EvidenceItem]) -> tuple[list[EvidenceItem], list[dict[str, Any]]]:
    """去重并返回被删条目摘要（精确重复 + simhash 近重复）。"""
    result: list[EvidenceItem] = []
    exact: dict[str, EvidenceItem] = {}
    removed: list[dict[str, Any]] = []
    for item in items:
        if not item.sources:
            item.sources = [item.source]
        item.multi_source_count = len(item.sources)
        key = normalize_url(item.url) if item.url else _item_text(item)[:200]
        if not key:
            result.append(item)
            continue
        existing = exact.get(key)
        if existing is not None:
            removed.append(item_log_brief(item, merged_into=existing.uid, merge_reason="exact"))
            _merge_item(existing, item)
            continue
        exact[key] = item
        result.append(item)

    merged: list[EvidenceItem] = []
    hashes: list[int] = []
    for item in result:
        text = _item_text(item)
        h = _simhash(text) if len(text) >= 40 else 0
        dup_idx = -1
        if h:
            for idx, (cand, ch) in enumerate(zip(merged, hashes)):
                if ch and (h ^ ch).bit_count() <= 3:
                    dup_idx = idx
                    break
        if dup_idx >= 0:
            removed.append(
                item_log_brief(item, merged_into=merged[dup_idx].uid, merge_reason="near_dup")
            )
            _merge_item(merged[dup_idx], item)
            # 合并后重新计算 simhash
            new_text = _item_text(merged[dup_idx])
            hashes[dup_idx] = _simhash(new_text) if len(new_text) >= 40 else hashes[dup_idx]
        else:
            merged.append(item)
            hashes.append(h)
    for item in merged:
        item.multi_source_count = max(1, len(item.sources))
    return merged, removed[:MAX_LOG_DETAIL_ITEMS]


def dedupe_items(items: list[EvidenceItem]) -> list[EvidenceItem]:
    """精确去重（URL/规范文本前缀）+ simhash 近重复合并。"""
    return _dedupe_items_with_report(items)[0]


# ---------------------------------------------------------------- embedding 与打分
async def embed_texts_with_litellm(texts: list[str]) -> list[list[float]] | None:
    """批量 embedding（复用 runtime LITELLM_EMBEDDING_* / LITELLM_PROVIDER_* 配置）；失败返回 None。"""
    model = (os.environ.get("LITELLM_EMBEDDING_MODEL_NAME") or "").strip()
    if not model or not texts:
        return None
    try:
        import litellm

        kwargs: dict[str, Any] = {
            "model": model,
            "input": texts,
            "api_key": os.environ.get("LITELLM_PROVIDER_API_KEY"),
            "api_base": os.environ.get("LITELLM_PROVIDER_BASE_URL"),
        }
        timeout = float(os.environ.get("EVIDENCE_EMBEDDING_TIMEOUT_SECONDS", "10"))
        response = await asyncio.wait_for(litellm.aembedding(**kwargs), timeout=timeout)
        data = getattr(response, "data", None)
        if not data and isinstance(response, dict):
            data = response.get("data")
        if not isinstance(data, list):
            return None
        vectors: list[list[float]] = []
        for entry in data:
            emb = entry.get("embedding") if isinstance(entry, dict) else getattr(entry, "embedding", None)
            if not isinstance(emb, list):
                return None
            vectors.append([float(x) for x in emb])
        return vectors if len(vectors) == len(texts) else None
    except Exception as exc:  # noqa: BLE001 - embedding 失败降级
        log_warning(logger, "evidence-fusion", f"embedding 不可用（降级）：{type(exc).__name__}: {exc}", trace_id=current_trace_id())
        return None


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    sim = dot / (na * nb)
    return max(0.0, min(1.0, sim))


def _recency(published_at: str | None) -> float:
    if not published_at:
        return 0.0
    s = published_at.strip()
    dt: datetime | None = None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(s[:19], fmt).replace(tzinfo=UTC)
            break
        except ValueError:
            continue
    if dt is None:
        m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", s)
        if m:
            try:
                dt = datetime(
                    int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=UTC
                )
            except ValueError:
                dt = None
    if dt is None:
        return 0.0
    now = datetime.now(UTC)
    days = max(0.0, (now - dt).total_seconds() / 86400.0)
    return math.exp(-days / 365.0)


def _embedding_text(item: EvidenceItem) -> str:
    text = f"{item.title}\n{item.content}".strip()
    return text[:1000]


@dataclass
class FusionResult:
    status: str  # ok | low_confidence | no_results | conflict
    items: list[EvidenceItem] = field(default_factory=list)
    # candidates_count 保持既有语义 = 去重后候选数；新增分阶段计数便于日志/可观测
    candidates_count: int = 0
    dropped_count: int = 0
    max_score: float | None = None
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)
    parse_modes: list[str] = field(default_factory=list)
    input_truncated: bool = False
    input_count: int = 0
    deduped_count: int = 0
    passed_count: int = 0
    dropped_threshold_count: int = 0
    dropped_topk_count: int = 0
    dedupe_removed: list[dict[str, Any]] = field(default_factory=list)
    dedupe_kept: list[dict[str, Any]] = field(default_factory=list)
    dedupe_ms: float = 0.0
    embedding_ms: float = 0.0
    scoring_ms: float = 0.0
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    conflict_rejected: int = 0
    llm_judge_called: bool = False
    llm_judge_ms: float = 0.0
    llm_judge_fallback: str = ""
    llm_rerank_called: bool = False
    llm_rerank_ms: float = 0.0
    llm_rerank_fallback: str = ""


async def rerank_and_filter(
    items: list[EvidenceItem],
    query: str,
    config: EvidenceFusionConfig,
    *,
    embedder: Embedder | None = None,
    parse_modes: list[str] | None = None,
    input_truncated: bool = False,
) -> FusionResult:
    """去重 → 相关性打分（embedding 可降级）→ 阈值过滤 → top_k。"""
    input_count = len(items)
    dedupe_t0 = time.monotonic()
    deduped, dedupe_removed = _dedupe_items_with_report(items)
    dedupe_ms = round((time.monotonic() - dedupe_t0) * 1000, 2)
    candidates_count = len(deduped)
    dedupe_kept = [item_log_brief(it) for it in deduped[:MAX_LOG_DETAIL_ITEMS]]
    if candidates_count == 0:
        return FusionResult(
            status="no_results",
            candidates_count=0,
            dropped_count=0,
            parse_modes=list(parse_modes or []),
            input_truncated=input_truncated,
            input_count=input_count,
            deduped_count=0,
            dedupe_removed=dedupe_removed,
            dedupe_kept=[],
            dedupe_ms=dedupe_ms,
        )

    warnings: list[str] = []
    embeddings_ok = False
    sims: list[float] = [0.0] * candidates_count
    embedding_t0 = time.monotonic()
    if config.use_embedding and query.strip():
        fn = embedder or embed_texts_with_litellm
        try:
            texts = [query.strip()] + [_embedding_text(it) for it in deduped]
            vectors = await fn(texts)
        except Exception as exc:  # noqa: BLE001 - embedding 异常降级
            log_warning(logger, "evidence-fusion", f"embedder 异常（降级）：{exc!r}", trace_id=current_trace_id())
            vectors = None
        if vectors and len(vectors) == len(texts) and all(len(v) == len(vectors[0]) for v in vectors):
            embeddings_ok = True
            qv = vectors[0]
            sims = [_cosine(qv, v) for v in vectors[1:]]
        else:
            warnings.append("embedding_unavailable")
    elif config.use_embedding:
        warnings.append("embedding_skipped_no_query")
    embedding_ms = round((time.monotonic() - embedding_t0) * 1000, 2)

    degraded = config.use_embedding and not embeddings_ok
    w = config.weights
    weights: dict[str, float] = {
        "alpha": w.alpha,
        "beta": w.beta if embeddings_ok else 0.0,
        "gamma": w.gamma,
        "delta": w.delta,
    }
    total_w = sum(weights.values())
    if total_w <= 0:
        weights = {"alpha": 1.0, "beta": 0.0, "gamma": 0.0, "delta": 0.0}
        total_w = 1.0

    scoring_t0 = time.monotonic()
    for idx, item in enumerate(deduped):
        source_score = item.score if item.score is not None else 0.5
        if item.score is None:
            warnings.append("missing_source_score")
        multi = 1.0 if item.multi_source_count >= 2 else 0.0
        rec = _recency(item.published_at)
        raw = (
            weights["alpha"] * source_score
            + weights["beta"] * sims[idx]
            + weights["gamma"] * multi
            + weights["delta"] * rec
        )
        item.final_score = max(0.0, min(1.0, raw / total_w))

    passed = [it for it in deduped if it.final_score >= config.min_final_score]
    passed.sort(key=lambda it: it.final_score, reverse=True)
    kept = passed[: config.top_k]
    passed_count = len(passed)
    dropped_threshold_count = candidates_count - passed_count
    dropped_topk_count = passed_count - len(kept)
    dropped_count = candidates_count - len(kept)
    scoring_ms = round((time.monotonic() - scoring_t0) * 1000, 2)
    max_score = max((it.final_score for it in deduped), default=None)
    if not kept:
        return FusionResult(
            status="low_confidence",
            items=[],
            candidates_count=candidates_count,
            dropped_count=dropped_count,
            max_score=max_score,
            degraded=degraded,
            warnings=list(dict.fromkeys(warnings)),
            parse_modes=list(parse_modes or []),
            input_truncated=input_truncated,
            input_count=input_count,
            deduped_count=candidates_count,
            passed_count=passed_count,
            dropped_threshold_count=dropped_threshold_count,
            dropped_topk_count=dropped_topk_count,
            dedupe_removed=dedupe_removed,
            dedupe_kept=dedupe_kept,
            dedupe_ms=dedupe_ms,
            embedding_ms=embedding_ms,
            scoring_ms=scoring_ms,
        )
    return FusionResult(
        status="ok",
        items=kept,
        candidates_count=candidates_count,
        dropped_count=dropped_count,
        max_score=max_score,
        degraded=degraded,
        warnings=list(dict.fromkeys(warnings)),
        parse_modes=list(parse_modes or []),
        input_truncated=input_truncated,
        input_count=input_count,
        deduped_count=candidates_count,
        passed_count=passed_count,
        dropped_threshold_count=dropped_threshold_count,
        dropped_topk_count=dropped_topk_count,
        dedupe_removed=dedupe_removed,
        dedupe_kept=dedupe_kept,
        dedupe_ms=dedupe_ms,
        embedding_ms=embedding_ms,
        scoring_ms=scoring_ms,
    )


def _compact_len(obj: dict[str, Any]) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def build_fusion_block(
    result: FusionResult,
    config: EvidenceFusionConfig,
) -> dict[str, Any]:
    """把融合结果压缩为注入 LLM 的统一证据块（受 max_item_chars / max_prompt_chars 约束）。"""
    if result.status == "no_results":
        return {
            "schema_version": 1,
            "status": "no_results",
            "insufficient_evidence": True,
            "reason": "no_results",
            "directive": NO_RESULTS_DIRECTIVE,
        }
    if result.status == "low_confidence":
        return {
            "schema_version": 1,
            "status": "low_confidence",
            "insufficient_evidence": True,
            "reason": "low_confidence",
            "candidates_count": result.candidates_count,
            "dropped_count": result.dropped_count,
            "max_score": round(result.max_score, 4) if result.max_score is not None else None,
            "directive": LOW_CONFIDENCE_DIRECTIVE,
        }

    public_items = [it.to_public_dict(config.max_item_chars) for it in result.items]
    truncated = bool(result.input_truncated)

    if result.status == "conflict":
        conflicts_payload = [
            {
                "claim": str(c.get("claim") or ""),
                "values": [
                    {
                        "source": str(src.get("source") or ""),
                        "value": str(src.get("value") or ""),
                    }
                    for src in (c.get("sources") or [])
                    if isinstance(src, dict)
                ],
            }
            for c in result.conflicts[: config.max_conflicts]
        ]
        trimmed_items = list(public_items)
        for _ in range(12):
            block_c: dict[str, Any] = {
                "schema_version": 1,
                "status": "conflict",
                "evidence_conflict": True,
                "conflicts": conflicts_payload,
                "items": trimmed_items,
                "dropped_count": result.dropped_count,
                "directive": CONFLICT_DIRECTIVE,
            }
            if truncated or any(x.get("truncated") for x in trimmed_items):
                block_c["truncated"] = True
            if _compact_len(block_c) <= config.max_prompt_chars:
                return block_c
            if len(trimmed_items) > 1:
                trimmed_items.pop()
                truncated = True
                continue
            if trimmed_items:
                item = dict(trimmed_items[0])
                for key in ("content", "title", "url"):
                    val = str(item.get(key) or "")
                    if val and _compact_len(block_c) > config.max_prompt_chars:
                        item[key] = val[: max(20, len(val) // 2)] + "…"
                        item["truncated"] = True
                        block_c["items"] = [item]
                trimmed_items = [item]
                truncated = True
                continue
            break
        return {
            "schema_version": 1,
            "status": "conflict",
            "evidence_conflict": True,
            "conflicts": conflicts_payload,
            "items": [],
            "directive": CONFLICT_DIRECTIVE,
        }

    def _compact(block_obj: dict[str, Any]) -> int:
        return len(json.dumps(block_obj, ensure_ascii=False, separators=(",", ":")))

    # 先按 top 截断条目数，再对单条内容/标题/URL 做有界裁剪，防止死循环
    for _ in range(12):
        if not public_items:
            break
        block: dict[str, Any] = {
            "schema_version": 1,
            "status": "ok",
            "items": public_items,
            "dropped_count": result.dropped_count,
        }
        if truncated or any(x.get("truncated") for x in public_items):
            block["truncated"] = True
        size = _compact(block)
        if size <= config.max_prompt_chars:
            return block
        if len(public_items) > 1:
            public_items.pop()
            truncated = True
            continue
        item = dict(public_items[0])
        over = size - config.max_prompt_chars
        for key in ("content", "title", "url"):
            val = str(item.get(key) or "")
            if not val:
                continue
            need = min(len(val), max(20, over + 2))
            item[key] = val[:-need] + "…" if len(val) > need else ""
            over = max(0, over - need)
            if over <= 0:
                break
        item["truncated"] = True
        public_items = [item]
        truncated = True
    return {
        "schema_version": 1,
        "status": "low_confidence",
        "insufficient_evidence": True,
        "reason": "prompt_budget_exhausted",
        "directive": LOW_CONFIDENCE_DIRECTIVE,
    }
