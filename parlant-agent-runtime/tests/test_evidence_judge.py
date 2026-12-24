"""LLM 语义冲突判定验收测试（docs/specs/evidence-fusion.md AC-EVID-09/10）。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.models.definition import EvidenceFusionConfig
from app.services.evidence_judge import judge_conflicts, rerank_with_llm
from app.services.evidence_normalize import EvidenceItem


def _item(uid: str, content: str, source: str = "tavily_search") -> EvidenceItem:
    return EvidenceItem(
        source=source,
        title=f"title-{uid}",
        content=content,
        url=f"https://ex.test/{uid}",
        uid=uid,
        sources=[source],
    )


def _config(**kw: object) -> EvidenceFusionConfig:
    base: dict[str, object] = {"use_llm_judge": True, "llm_timeout_seconds": 1.0}
    base.update(kw)
    return EvidenceFusionConfig.model_validate(base)


@pytest.mark.asyncio
async def test_conflict_valid_accepted__AC_EVID_09() -> None:
    items = [
        _item("a", "2026Q3 宁德时代营业收入 1652.21 亿元"),
        _item("b", "2026Q3 宁德时代营业收入 2200 亿元", source="skill:eastmoney"),
    ]

    async def caller(messages: list[dict[str, str]], timeout: float) -> str:
        return json.dumps(
            {
                "conflicts": [
                    {
                        "claim": "2026Q3 宁德时代营业收入",
                        "sources": [
                            {"item_id": 1, "source": "tavily_search", "value": "1652.21"},
                            {"item_id": 2, "source": "skill:eastmoney", "value": "2200"},
                        ],
                        "verdict": "conflict",
                    }
                ]
            },
            ensure_ascii=False,
        )

    res = await judge_conflicts(items, "宁德时代营收", _config(), caller=caller)
    assert res.called is True and res.fallback_reason == ""
    assert len(res.conflicts) == 1
    assert res.conflicts[0]["sources"][0]["item_id"] == 1
    assert res.rejected_count == 0


@pytest.mark.asyncio
async def test_conflict_invalid_candidates_rejected__AC_EVID_09() -> None:
    items = [
        _item("a", "2026Q3 营收 1652.21 亿元"),
        _item("b", "2026Q3 营收 2200 亿元"),
    ]

    async def caller(messages: list[dict[str, str]], timeout: float) -> str:
        return json.dumps(
            {
                "conflicts": [
                    {"claim": "只有一条", "sources": [{"item_id": 1, "value": "1652.21"}], "verdict": "conflict"},
                    {
                        "claim": "不存在的 item",
                        "sources": [{"item_id": 1, "value": "1652.21"}, {"item_id": 99, "value": "2200"}],
                        "verdict": "conflict",
                    },
                    {
                        "claim": "value 不在原文（幻觉）",
                        "sources": [
                            {"item_id": 1, "value": "1652.21"},
                            {"item_id": 2, "value": "9999.99"},
                        ],
                        "verdict": "conflict",
                    },
                    {
                        "claim": "verdict 非 conflict",
                        "sources": [
                            {"item_id": 1, "value": "1652.21"},
                            {"item_id": 2, "value": "2200"},
                        ],
                        "verdict": "agree",
                    },
                    {"claim": "重复同一 id", "sources": [{"item_id": 1, "value": "1652.21"}, {"item_id": 1, "value": "1652.21"}], "verdict": "conflict"},
                    "bad",
                ]
            },
            ensure_ascii=False,
        )

    res = await judge_conflicts(items, "q", _config(), caller=caller)
    assert res.conflicts == []
    assert res.rejected_count == 6


@pytest.mark.asyncio
async def test_conflict_fallbacks_timeout_error_invalid_json__AC_EVID_10() -> None:
    items = [_item("a", "x 1"), _item("b", "x 2")]
    cfg = _config(llm_timeout_seconds=1.0)

    async def slow(messages: list[dict[str, str]], timeout: float) -> str:
        await asyncio.sleep(1.2)
        return '{"conflicts":[]}'

    r_timeout = await judge_conflicts(items, "q", cfg, caller=slow)
    assert r_timeout.conflicts == [] and r_timeout.fallback_reason == "timeout"
    assert r_timeout.called is True

    async def boom(messages: list[dict[str, str]], timeout: float) -> str:
        raise RuntimeError("llm down")

    r_err = await judge_conflicts(items, "q", cfg, caller=boom)
    assert r_err.conflicts == [] and r_err.fallback_reason == "llm_error"

    async def bad_json(messages: list[dict[str, str]], timeout: float) -> str:
        return "not a json"

    r_json = await judge_conflicts(items, "q", cfg, caller=bad_json)
    assert r_json.conflicts == [] and r_json.fallback_reason == "json_parse_failed"


@pytest.mark.asyncio
async def test_conflict_sharding_and_cap__AC_EVID_10() -> None:
    items = [_item(str(i), f"value {i}") for i in range(5)]
    calls: list[int] = []

    async def caller(messages: list[dict[str, str]], timeout: float) -> str:
        data = json.loads(messages[1]["content"])
        calls.append(len(data["items"]))
        return '{"conflicts":[]}'

    res = await judge_conflicts(items, "q", _config(llm_max_items=2), caller=caller)
    assert res.called is True
    assert sorted(calls) == [1, 2, 2]

    # 单条冲突不足 2 项时直接不调用 LLM
    calls.clear()
    res2 = await judge_conflicts(items[:1], "q", _config(), caller=caller)
    assert res2.called is False and calls == []


@pytest.mark.asyncio
async def test_llm_rerank_scores_and_fallback__AC_EVID_23() -> None:
    items = [_item("a", "content a"), _item("b", "content b"), _item("c", "content c")]

    async def caller(messages: list[dict[str, str]], timeout: float) -> str:
        return json.dumps(
            {
                "scores": [
                    {"item_id": 1, "score": 0.2},
                    {"item_id": 2, "score": 0.9},
                    {"item_id": 3, "score": 1.5},
                    {"item_id": 99, "score": 0.5},
                ]
            }
        )

    res = await rerank_with_llm(items, "q", _config(), caller=caller)
    assert res.called is True and res.fallback_reason == ""
    assert res.scores == {1: 0.2, 2: 0.9}
    assert res.rejected_count == 2

    async def bad(messages: list[dict[str, str]], timeout: float) -> str:
        return '{"scores": "bad"}'

    r2 = await rerank_with_llm(items, "q", _config(), caller=bad)
    assert r2.scores == {} and r2.fallback_reason == "json_parse_failed"

    async def slow(messages: list[dict[str, str]], timeout: float) -> str:
        await asyncio.sleep(1.2)
        return "{}"

    r3 = await rerank_with_llm(items, "q", _config(llm_timeout_seconds=1.0), caller=slow)
    assert r3.scores == {} and r3.fallback_reason == "timeout"
    r4 = await rerank_with_llm(items[:1], "q", _config(), caller=caller)
    assert r4.called is False
