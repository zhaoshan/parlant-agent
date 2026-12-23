"""证据归一化验收测试（docs/specs/evidence-fusion.md AC-EVID-01 ~ 04）。"""

from __future__ import annotations

import json

from app.services.evidence_normalize import (
    normalize_retriever,
    normalize_skill,
    normalize_tavily,
    normalize_text,
    normalize_url,
    parse_json_output,
)


def test_tavily_and_text_normalization__AC_EVID_01() -> None:
    res = normalize_tavily(
        {
            "results": [
                {
                    "title": "北交所修订发布交易规则",
                    "url": "https://www.example.com/news/1?utm_source=x",
                    "content": "2026年4月24日，北交所修订发布《交易规则》。",
                    "score": 0.86,
                    "published_date": "2026-04-24",
                },
                {"title": "", "content": ""},
                "bad",
            ]
        }
    )
    assert res.parse_mode == "tavily"
    assert len(res.items) == 1
    assert res.rejected_count == 2
    it = res.items[0]
    assert it.title.startswith("北交所")
    assert it.content.startswith("2026年4月24日")
    assert it.score == 0.86 and it.published_at == "2026-04-24"
    assert it.sources == ["tavily_search"]
    # URL 归一化去 www/utm_/尾斜杠差异
    assert normalize_url(it.url) == "https://example.com/news/1"
    # 空白/换行/标点不影响规范文本（去重键）
    assert normalize_text("  北交所\n\n修订发布\t交易规则。 ") == normalize_text("北交所修订发布交易规则")
    # 非 dict/空输入不抛异常
    assert normalize_tavily(None).items == []
    assert normalize_tavily({"error": "x", "results": []}).items == []


def test_retriever_adapter_and_empty__AC_EVID_02() -> None:
    res = normalize_retriever(
        {
            "results": [
                {"content": "行业研报内容", "source": "研报A", "score": 0.27},
                {"content": "", "score": 0.9},
                {"content": "第二条", "similarity": 0.61},
            ],
            "total": 3,
        },
        retriever_id="rtr_1",
        title="行业研报",
    )
    assert res.parse_mode == "retriever"
    assert len(res.items) == 2
    assert res.rejected_count == 1
    first = res.items[0]
    assert first.source == "retriever:行业研报"
    assert first.meta["retriever_id"] == "rtr_1"
    assert first.meta["origin"] == "研报A"
    assert first.score == 0.27
    # similarity 别名兼容
    assert res.items[1].score == 0.61
    # 空结果/失败返回 0 条且不抛异常
    assert normalize_retriever({"results": []}, retriever_id="r").items == []
    assert normalize_retriever(None, retriever_id="r").items == []


def test_skill_contract_and_failed_status__AC_EVID_03() -> None:
    contract = {
        "contract_version": "1.0",
        "format": "json",
        "adapter": {
            "items_pointer": "/data/list",
            "fields": {
                "title": ["title", "stockName"],
                "content": ["content", "summary"],
                "url": ["url", "jumpUrl"],
                "published_at": ["publishTime"],
                "score": ["score"],
            },
        },
    }
    output = json.dumps(
        {
            "data": {
                "list": [
                    {"stockName": "平安银行", "summary": "研报摘要", "jumpUrl": "https://x/1", "publishTime": "2026-04-24"},
                    {"title": "", "summary": ""},
                ]
            }
        },
        ensure_ascii=False,
    )
    res = normalize_skill(
        {
            "status": "ok",
            "skill": "eastmoney_financial_search",
            "output": output,
            "output_contract": contract,
            "truncated": True,
        }
    )
    assert res.parse_mode == "contract"
    assert res.truncated is True
    assert len(res.items) == 1
    it = res.items[0]
    assert it.title == "平安银行" and it.content == "研报摘要"
    assert it.url == "https://x/1" and it.published_at == "2026-04-24"
    assert it.source == "skill:eastmoney_financial_search"

    failed = normalize_skill({"status": "failed", "skill": "s", "error": "boom"})
    assert failed.parse_mode == "skipped"
    assert failed.items == []
    assert "skill_failed" in failed.warnings
    # 带 error 的 HTTP 错误 payload 不参与融合
    assert normalize_skill({"status": "failed", "error_code": "SKILL_TIMEOUT"}).parse_mode == "skipped"
    # 非 dict 也不抛异常
    assert normalize_skill("bad").items == []  # type: ignore[arg-type]


def test_skill_generic_mixed_arrays_series_text_raw__AC_EVID_04() -> None:
    # 混合类型对象数组（资讯 + 行情）按对象渲染，非对象元素拒绝
    output = json.dumps(
        {
            "data": {
                "items": [
                    {"title": "公告", "content": "公告内容", "date": "2026-04-24"},
                    {"code": "000001", "name": "平安银行", "price": 10.5, "pct": 1.2},
                    "bad",
                    None,
                ]
            }
        },
        ensure_ascii=False,
    )
    res = normalize_skill({"status": "ok", "skill": "mixed", "output": output}, max_items=10)
    assert res.parse_mode == "generic"
    assert len(res.items) == 2
    assert res.rejected_count == 2
    assert res.items[1].title == "平安银行" and "price: 10.5" in res.items[1].content

    # 数字/时间序列聚合成单条
    series = [
        {"date": "2026-04-20", "close": 10.1, "volume": 100},
        {"date": "2026-04-21", "close": 10.2, "volume": 110},
        {"date": "2026-04-22", "close": 10.3, "volume": 120},
        {"date": "2026-04-23", "close": 10.4, "volume": 130},
    ]
    res_series = normalize_skill(
        {"status": "ok", "skill": "series", "output": json.dumps({"data": series})}, max_items=10
    )
    assert res_series.parse_mode == "generic:series"
    assert len(res_series.items) == 1
    assert res_series.items[0].meta["series_rows"] == 4
    assert "共 4 条" in res_series.items[0].content

    # max_items 截断并标记
    many = [{"title": f"t{i}", "content": "c"} for i in range(40)]
    res_many = normalize_skill(
        {"status": "ok", "skill": "many", "output": json.dumps(many)}, max_items=30
    )
    assert len(res_many.items) == 30
    assert res_many.truncated is True
    assert "max_items_truncated" in res_many.warnings

    # 契约声明 json 但输出坏 JSON → 文本切块 + json_parse_failed
    contract = {"format": "json"}
    res_text = normalize_skill(
        {
            "status": "ok",
            "skill": "texty",
            "output": "第一段说明\n\n第二段说明",
            "output_contract": contract,
        }
    )
    assert res_text.parse_mode == "text"
    assert len(res_text.items) == 2
    assert "json_parse_failed" in res_text.warnings

    # 契约 pointer 不存在 → generic 兜底并告警
    contract_ptr = {"format": "json", "adapter": {"items_pointer": "/data/missing"}}
    res_ptr = normalize_skill(
        {
            "status": "ok",
            "skill": "ptr",
            "output": json.dumps({"results": [{"title": "a", "content": "b"}]}),
            "output_contract": contract_ptr,
        }
    )
    assert res_ptr.parse_mode == "generic"
    assert "pointer_not_found" in res_ptr.warnings
    assert "contract_fallback_generic" in res_ptr.warnings
    assert len(res_ptr.items) == 1

    # 全部解析失败 → raw_fallback 保留原文 + truncated 标记
    res_raw = normalize_skill({"status": "ok", "skill": "empty_obj", "output": "{}"})
    assert res_raw.parse_mode == "raw_fallback"
    assert res_raw.truncated is True
    assert res_raw.items and res_raw.items[0].content == "{}"

    # 代码围栏/日志前后缀 JSON 提取
    fenced = 'prefix\n```json\n{"results": [{"title": "t", "content": "c"}]}\n```\n'
    assert parse_json_output(fenced) == {"results": [{"title": "t", "content": "c"}]}
    assert parse_json_output("not json") is None
