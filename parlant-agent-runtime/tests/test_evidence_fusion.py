"""证据 rerank/过滤/去重/配置验收测试（docs/specs/evidence-fusion.md AC-EVID-06 ~ 08、12~15）。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.models.definition import EvidenceFusionConfig, parse_definition
from app.services.evidence_fusion import (
    LOW_CONFIDENCE_DIRECTIVE,
    NO_RESULTS_DIRECTIVE,
    build_fusion_block,
    dedupe_items,
    rerank_and_filter,
    resolve_effective_config,
)
from app.services.evidence_normalize import EvidenceItem


def _item(**kw: Any) -> EvidenceItem:
    uid = kw.get("uid", "u")
    base: dict[str, Any] = {
        "source": "tavily_search",
        "title": f"t-{uid}",
        "content": f"c-{uid}",
        "url": f"https://ex.test/{uid}",
        "uid": uid,
    }
    base.update(kw)
    return EvidenceItem(**base)


def _config(**kw: Any) -> EvidenceFusionConfig:
    base: dict[str, Any] = {
        "enabled": True,
        "min_final_score": 0.3,
        "top_k": 5,
        "use_embedding": True,
    }
    base.update(kw)
    return EvidenceFusionConfig.model_validate(base)


async def _embedder(vectors: list[list[float]] | None, calls: list[list[str]] | None = None):
    async def fn(texts: list[str]) -> list[list[float]] | None:
        if calls is not None:
            calls.append(texts)
        return vectors

    return fn


@pytest.mark.asyncio
async def test_scoring_formula_and_embedding_degradation__AC_EVID_06() -> None:
    items = [
        _item(uid="a", content="北交所交易规则", score=0.8),
        _item(uid="b", content="无关研报", score=0.8),
    ]
    calls: list[list[str]] = []
    # query=[1,0]；a 同向(sim=1)，b 正交(sim=0) → a=0.4*0.8+0.5*1=0.82，b=0.32
    embedder = await _embedder([[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]], calls)
    res = await rerank_and_filter(items, "北交所 交易规则", _config(), embedder=embedder)
    assert res.status == "ok"
    assert len(calls) == 1 and len(calls[0]) == 3  # query + items 一次批量请求
    by_uid = {it.uid: it for it in res.items}
    assert abs(by_uid["a"].final_score - 0.82) < 1e-6
    assert abs(by_uid["b"].final_score - 0.32) < 1e-6
    assert res.degraded is False

    # embedding 不可用 → 降级：β 分量移除并重归一化 α/(α+γ+δ)=0.8 → 0.8*0.8=0.64
    items2 = [_item(uid="a", content="北交所交易规则", score=0.8)]
    res2 = await rerank_and_filter(
        items2, "q", _config(min_final_score=0.1), embedder=await _embedder(None)
    )
    assert res2.degraded is True
    assert "embedding_unavailable" in res2.warnings
    assert abs(res2.items[0].final_score - 0.64) < 1e-6

    # embedder 异常也不抛出
    async def boom(_texts: list[str]) -> list[list[float]] | None:
        raise RuntimeError("embed down")

    res3 = await rerank_and_filter(
        [_item(uid="a", score=0.8)], "q", _config(min_final_score=0.1), embedder=boom
    )
    assert res3.degraded is True
    assert res3.status == "ok"

    # use_embedding=false → 不调用 embedder、不标 degraded
    called = False

    async def should_not_call(_texts: list[str]):
        nonlocal called
        called = True

    res4 = await rerank_and_filter(
        [_item(uid="a", score=0.8)],
        "q",
        _config(use_embedding=False, min_final_score=0.1),
        embedder=should_not_call,
    )
    assert called is False
    assert res4.degraded is False
    # 可用分量 α/(α+γ+δ)=0.8 → 0.8 * 0.8
    assert abs(res4.items[0].final_score - 0.64) < 1e-6


@pytest.mark.asyncio
async def test_threshold_low_confidence_no_results_and_prompt_cap__AC_EVID_07() -> None:
    # 低于阈值丢弃；存活按分数降序 + top_k 截断
    items = [
        _item(uid="low", score=0.1),
        _item(uid="mid", score=0.5),
        _item(uid="high", score=0.9),
    ]
    res = await rerank_and_filter(
        items,
        "q",
        _config(use_embedding=False, min_final_score=0.35, top_k=2),
    )
    assert [it.uid for it in res.items] == ["high", "mid"]
    assert res.dropped_count == 1
    assert res.status == "ok"

    # 全部被过滤 → low_confidence + 不携带低分原文 + directive
    low = await rerank_and_filter(
        [_item(uid="a", score=0.27), _item(uid="b", score=0.28)],
        "q",
        _config(use_embedding=False, min_final_score=0.45),
    )
    assert low.status == "low_confidence"
    assert low.items == []
    assert low.dropped_count == 2
    assert low.max_score == pytest.approx(0.224)
    block_low = build_fusion_block(low, _config(use_embedding=False, min_final_score=0.45))
    assert block_low["status"] == "low_confidence"
    assert block_low["insufficient_evidence"] is True
    assert block_low["reason"] == "low_confidence"
    assert block_low["directive"] == LOW_CONFIDENCE_DIRECTIVE
    assert "items" not in block_low

    # 无候选 → no_results directive
    none = await rerank_and_filter([], "q", _config(use_embedding=False))
    assert none.status == "no_results"
    block_none = build_fusion_block(none, _config(use_embedding=False))
    assert block_none["status"] == "no_results"
    assert block_none["insufficient_evidence"] is True
    assert block_none["directive"] == NO_RESULTS_DIRECTIVE

    # 注入块受 max_prompt_chars / max_item_chars 约束并标 truncated
    cfg_small = _config(
        use_embedding=False,
        min_final_score=0.1,
        max_item_chars=100,
        max_prompt_chars=1000,
    )
    big_items = [
        _item(uid=f"i{i}", title=f"标题{i}", content=("长内容" * 200) + str(i), score=0.9 - i * 0.01)
        for i in range(8)
    ]
    res_big = await rerank_and_filter(big_items, "q", cfg_small)
    block_big = build_fusion_block(res_big, cfg_small)
    compact = json.dumps(block_big, ensure_ascii=False, separators=(",", ":"))
    assert len(compact) <= cfg_small.max_prompt_chars
    assert block_big.get("truncated") is True
    assert len(block_big["items"]) < 8


def test_dedupe_url_text_and_multi_source__AC_EVID_08() -> None:
    items = [
        _item(uid="a", source="tavily_search", url="https://www.example.com/n/1?utm_source=x", content="北交所修订 发布交易规则", score=0.6, sources=["tavily_search"]),
        _item(uid="b", source="retriever:行业研报", url="https://example.com/n/1/", content="北交所修订发布交易规则", score=0.5, sources=["retriever:行业研报"]),
        # 无 URL、空白/换行不同 → 规范文本相同应合并
        _item(uid="c", source="skill:eastmoney", url="", title="资讯", content="2026年4月24日\n\n北交所修订发布交易规则", sources=["skill:eastmoney"]),
        _item(uid="d", source="tavily_search", url="", title="资讯", content="2026年4月24日 北交所修订发布交易规则。", sources=["tavily_search"]),
    ]
    out = dedupe_items(items)
    assert len(out) == 2
    merged_url = next(x for x in out if x.url)
    assert merged_url.multi_source_count == 2
    assert set(merged_url.sources) == {"tavily_search", "retriever:行业研报"}
    assert merged_url.score == 0.6
    merged_text = next(x for x in out if not x.url)
    assert merged_text.multi_source_count == 2
    assert set(merged_text.sources) == {"skill:eastmoney", "tavily_search"}

    config = _config(use_embedding=False, min_final_score=0.1)
    assert config.weights.alpha + config.weights.beta + config.weights.gamma + config.weights.delta == pytest.approx(1.0)


def test_config_precedence_and_backward_compat__AC_EVID_14() -> None:
    for key in (
        "EVIDENCE_FUSION_ENABLED",
        "EVIDENCE_FUSION_MIN_FINAL_SCORE",
        "EVIDENCE_FUSION_TOP_K",
        "EVIDENCE_FUSION_WEIGHT_ALPHA",
        "EVIDENCE_FUSION_WEIGHT_BETA",
        "EVIDENCE_FUSION_WEIGHT_GAMMA",
        "EVIDENCE_FUSION_WEIGHT_DELTA",
    ):
        import os

        os.environ.pop(key, None)

    # 旧定义无 evidence_fusion → None（AC-EVID-15）
    old_defn = parse_definition({"agent": {"id": "a", "name": "A"}})
    assert old_defn.evidence_fusion is None
    cfg_default = resolve_effective_config(old_defn)
    assert cfg_default.enabled is True
    assert cfg_default.min_final_score == 0.45
    assert cfg_default.top_k == 6

    # env 覆盖默认
    import os

    os.environ["EVIDENCE_FUSION_MIN_FINAL_SCORE"] = "0.5"
    os.environ["EVIDENCE_FUSION_TOP_K"] = "4"
    try:
        cfg_env = resolve_effective_config(old_defn)
        assert cfg_env.min_final_score == 0.5 and cfg_env.top_k == 4
        # 定义覆盖 env（含部分 weights 覆盖）
        defn = parse_definition(
            {
                "agent": {"id": "a", "name": "A"},
                "evidence_fusion": {"min_final_score": 0.2, "weights": {"alpha": 0.3, "beta": 0.6}},
            }
        )
        cfg = resolve_effective_config(defn)
        assert cfg.min_final_score == 0.2
        assert cfg.top_k == 4  # 未覆盖字段继承 env
        assert cfg.weights.alpha == 0.3 and cfg.weights.beta == 0.6
        # beta .6 + env/default alpha .3 → gamma/delta? 校验非法权重和回退/失败
    finally:
        os.environ.pop("EVIDENCE_FUSION_MIN_FINAL_SCORE", None)
        os.environ.pop("EVIDENCE_FUSION_TOP_K", None)

    # 非法范围/权重和校验
    with pytest.raises(ValidationError):
        EvidenceFusionConfig.model_validate({"weights": {"alpha": 0.5, "beta": 0.5, "gamma": 0.5, "delta": 0}})
    with pytest.raises(ValidationError):
        EvidenceFusionConfig.model_validate({"top_k": 99})
    with pytest.raises(ValidationError):
        EvidenceFusionConfig.model_validate({"min_final_score": 2})


@pytest.mark.asyncio
async def test_multi_source_bonus_score__AC_EVID_08() -> None:
    config = _config(use_embedding=False, min_final_score=0.1)
    single = _item(uid="s", source="s1", url="https://a/1", score=0.6, sources=["s1"])
    multi = _item(uid="m", source="s1", url="https://b/1", score=0.6, sources=["s1", "s2"])
    res = await rerank_and_filter([single, multi], "q", config)
    by = {it.uid: it for it in res.items}
    assert by["m"].final_score > by["s"].final_score


@pytest.mark.asyncio
async def test_recency_with_published_at_does_not_mix_aware_naive__AC_EVID_06() -> None:
    # 回归：published_at 解析为 aware UTC，与 now(UTC) 相减不能出现 naive/aware 混用 TypeError
    items = [
        _item(uid="dated", score=0.8, published_at="2026-04-24"),
        _item(uid="cn-date", score=0.8, published_at="2026年4月24日"),
        _item(uid="bad-date", score=0.8, published_at="未知日期"),
    ]
    cfg = _config(
        use_embedding=False,
        min_final_score=0.1,
        weights={"alpha": 0.8, "beta": 0.0, "gamma": 0.0, "delta": 0.2},
    )
    res = await rerank_and_filter(items, "q", cfg)
    assert res.status == "ok"
    by = {it.uid: it for it in res.items}
    # delta>0 时有效日期获得 recency 加分，无效日期 recency=0
    assert by["dated"].final_score > by["bad-date"].final_score
    assert by["cn-date"].final_score > by["bad-date"].final_score


@pytest.mark.asyncio
async def test_fusion_stage_counts_for_logging__AC_EVID_19() -> None:
    items = [
        _item(uid="high", url="https://ex.test/a", score=0.9),
        _item(uid="high-dup", url="https://ex.test/a", score=0.9),
        _item(uid="mid", url="https://ex.test/b", score=0.5),
        _item(uid="low", url="https://ex.test/c", score=0.1),
    ]
    res = await rerank_and_filter(
        items,
        "q",
        _config(use_embedding=False, min_final_score=0.35, top_k=1),
    )
    assert res.input_count == 4
    assert res.deduped_count == 3
    assert res.passed_count == 2
    assert len(res.items) == 1
    assert res.dropped_threshold_count == 1
    assert res.dropped_topk_count == 1
    assert res.dropped_count == 2


@pytest.mark.asyncio
async def test_dedupe_detail_preview_limits__AC_EVID_21() -> None:
    long_content = "很长的正文" * 30
    items = [
        _item(uid="a", url="https://ex.test/x", title="标题" * 30, content=long_content, score=0.9),
        _item(uid="b", url="https://ex.test/x", title="标题" * 30, content=long_content, score=0.8),
    ]
    res = await rerank_and_filter(items, "q", _config(use_embedding=False, min_final_score=0.1))
    assert len(res.dedupe_removed) == 1
    removed = res.dedupe_removed[0]
    assert removed["merged_into"] == "a"
    assert removed["merge_reason"] == "exact"
    assert len(removed["content_preview"]) <= 50
    assert removed["content_preview"].startswith("很长的正文")
    assert len(res.dedupe_kept) == 1
    kept = res.dedupe_kept[0]
    assert len(kept["title"]) <= 40
    assert len(kept["content_preview"]) <= 50


@pytest.mark.asyncio
async def test_fusion_substage_timing_fields__AC_EVID_22() -> None:
    import asyncio

    async def slow_embedder(texts: list[str]) -> list[list[float]] | None:
        await asyncio.sleep(0.02)
        return [[1.0, 0.0] for _ in texts]

    items = [_item(uid="a", score=0.8), _item(uid="b", score=0.6)]
    res = await rerank_and_filter(items, "q", _config(min_final_score=0.1), embedder=slow_embedder)
    assert res.status == "ok"
    assert res.dedupe_ms >= 0
    assert res.embedding_ms >= 15  # 含 sleep(0.02)
    assert res.scoring_ms >= 0
