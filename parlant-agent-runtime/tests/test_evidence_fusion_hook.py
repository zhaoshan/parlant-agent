"""证据融合 hook 验收测试（docs/specs/evidence-fusion.md AC-EVID-11 ~ 13）。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.extensions import evidence_fusion as ef
from app.models.definition import parse_definition


class _FakeSpan:
    def __init__(self, name: str) -> None:
        self.name = name
        self.attrs: dict[str, Any] = {}

    def set_attribute(self, key: str, value: Any) -> None:
        self.attrs[key] = value


class _SpanCtx:
    def __init__(self, spans: list[_FakeSpan], name: str) -> None:
        self.spans = spans
        self.name = name
        self.span: _FakeSpan | None = None

    def __enter__(self) -> _FakeSpan:
        self.span = _FakeSpan(self.name)
        self.spans.append(self.span)
        return self.span

    def __exit__(self, *args: object) -> None:
        return None


class _FakeTracer:
    def __init__(self) -> None:
        self.spans: list[_FakeSpan] = []

    def start_as_current_span(self, name: str) -> _SpanCtx:
        return _SpanCtx(self.spans, name)


class _FakeState:
    def __init__(self, events: list[Any]) -> None:
        self.tool_events = list(events)


class _FakeContext:
    def __init__(self, events: list[Any], query: str = "中证医疗当前点位") -> None:
        self.agent = SimpleNamespace(id="a1@draft")
        self.interaction = SimpleNamespace(
            last_customer_message=SimpleNamespace(content=query)
        )
        self.state = _FakeState(events)
        self.tracer = SimpleNamespace(trace_id="trace-test-1")
        self.session = SimpleNamespace(id="sess-test-1")

    async def add_tool_event(self, tool_id: Any, arguments: dict, result: Any) -> None:
        self.state.tool_events.append(
            SimpleNamespace(
                data={
                    "tool_calls": [
                        {
                            "tool_id": str(tool_id),
                            "arguments": arguments,
                            "result": {"data": result.data, "metadata": result.metadata},
                        }
                    ]
                }
            )
        )


def _event(tool_id: str, data: Any, metadata: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(
        data={
            "tool_calls": [
                {
                    "tool_id": tool_id,
                    "arguments": {},
                    "result": {"data": data, "metadata": metadata or {}},
                }
            ]
        }
    )


def _definition(**fusion: Any) -> Any:
    return parse_definition(
        {"agent": {"id": "a1", "name": "A"}, "evidence_fusion": fusion}
    )


def _install(monkeypatch: Any, definition: Any, tracer: _FakeTracer | None = None) -> _FakeTracer:
    class _Registry:
        def definition(self, agent_id: str) -> Any:
            return definition

    monkeypatch.setattr(ef, "get_runtime", lambda: SimpleNamespace(registry=_Registry()))
    from app.services.evidence_fusion import resolve_effective_config as _resolve_sync

    async def _resolve_async(defn: Any) -> Any:
        return _resolve_sync(defn)

    monkeypatch.setattr(ef, "resolve_effective_config_async", _resolve_async)
    tr = tracer or _FakeTracer()
    monkeypatch.setattr(ef, "trace", SimpleNamespace(get_tracer=lambda _name: tr))
    # 隔离环境变量
    for key in (
        "EVIDENCE_FUSION_ENABLED",
        "EVIDENCE_FUSION_USE_EMBEDDING",
        "EVIDENCE_FUSION_MIN_FINAL_SCORE",
        "EVIDENCE_FUSION_TOP_K",
    ):
        monkeypatch.delenv(key, raising=False)
    return tr


@pytest.mark.asyncio
async def test_hook_replaces_events_and_emits_span__AC_EVID_11(monkeypatch: Any) -> None:
    tracer = _install(
        monkeypatch,
        _definition(enabled=True, use_embedding=False, min_final_score=0.1, top_k=5),
    )
    tavily = _event(
        "built-in:tavily_search",
        {
            "results": [
                {
                    "title": "北交所修订发布交易规则",
                    "content": "2026年4月24日发布",
                    "url": "https://ex.test/1",
                    "score": 0.9,
                },
                {"title": "无关研报", "content": "别的行业", "url": "https://ex.test/2", "score": 0.05},
            ]
        },
    )
    retriever = _event(
        "built-in:行业研报",
        {
            "results": [
                {
                    "content": "2026年4月24日发布",
                    "title": "北交所修订发布交易规则",
                    "url": "https://ex.test/1",
                    "source": "研报",
                    "score": 0.5,
                }
            ]
        },
        metadata={"retriever_id": "rtr_1"},
    )
    skill = _event(
        "built-in:invoke_skill",
        {
            "status": "ok",
            "skill": "eastmoney_financial_search",
            "evidence_fusion": True,
            "output": json.dumps(
                {"results": [{"title": "北交所新闻", "content": "正式修订", "url": "https://ex.test/3"}]},
                ensure_ascii=False,
            ),
        },
    )
    failed_skill = _event(
        "built-in:invoke_skill",
        {"status": "failed", "skill": "broken", "error": "boom"},
    )
    kept_skill = _event(
        "built-in:invoke_skill",
        {
            "status": "ok",
            "skill": "eastmoney_financial_data",
            "evidence_fusion": False,
            "output": json.dumps({"data": {"price": 12.3}}, ensure_ascii=False),
        },
    )
    other_tool = _event("built-in:variable_update", {"status": "done"})
    ctx = _FakeContext([tavily, retriever, skill, failed_skill, kept_skill, other_tool])

    res = await ef.on_generating_messages(cast(Any, ctx))
    assert res.name == "CALL_NEXT"
    # 失败技能与无关工具事件原样保留；参与融合的 3 个事件替换为单个 evidence_fusion
    kinds = [
        e.data["tool_calls"][0]["tool_id"]
        for e in ctx.state.tool_events
    ]
    assert kinds.count("built-in:evidence_fusion") == 1
    assert "built-in:tavily_search" not in kinds
    assert "built-in:行业研报" not in kinds
    assert kinds.count("built-in:invoke_skill") == 2  # 失败技能 + 未开启融合的技能原样保留
    assert "built-in:variable_update" in kinds
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block["status"] == "ok"
    assert len(block["items"]) == 2  # 跨源重复已合并 + 技能结果
    # 低分无关研报被过滤（0.05*... < 0.1）
    assert all("无关研报" not in it["content"] for it in block["items"])
    # 跨源重复（tavily 与 retriever 同文）合并并保留多源
    merged = [it for it in block["items"] if it.get("sources") and len(it["sources"]) > 1]
    assert merged

    # AC-EVID-12：span 含 input/output/metadata 与统计
    assert len(tracer.spans) == 1
    span = tracer.spans[0]
    assert span.name == "evidence_fusion"
    assert span.attrs["langfuse.observation.type"] == "span"
    meta = json.loads(span.attrs["langfuse.observation.metadata"])
    assert meta["status"] == "ok"
    assert meta["kept"] == 2
    assert meta["candidates"] >= 3
    out = json.loads(span.attrs["langfuse.observation.output"])
    assert out["kept_count"] == 2
    assert "elapsed_ms" in meta and "parse_modes" in meta


@pytest.mark.asyncio
async def test_low_confidence_and_no_results_directives__AC_EVID_07(monkeypatch: Any) -> None:
    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.95))
    ctx = _FakeContext(
        [
            _event(
                "built-in:tavily_search",
                {"results": [{"title": "低分结果", "content": "正文", "score": 0.2}]},
            )
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block["status"] == "low_confidence"
    assert block["insufficient_evidence"] is True
    assert "不得凭模型记忆编造" in block["directive"]
    assert "items" not in block and "低分结果" not in json.dumps(block, ensure_ascii=False)

    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1))
    ctx2 = _FakeContext([_event("built-in:tavily_search", {"results": []})])
    await ef.on_generating_messages(cast(Any, ctx2))
    fused2 = next(
        e for e in ctx2.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block2 = fused2.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block2["status"] == "no_results"
    assert block2["reason"] == "no_results"
    assert "未检索到相关资料" in block2["directive"]


@pytest.mark.asyncio
async def test_disabled_config_is_noop__AC_EVID_11(monkeypatch: Any) -> None:
    tracer = _install(monkeypatch, _definition(enabled=False))
    original = [_event("built-in:tavily_search", {"results": [{"title": "t", "content": "c", "score": 0.9}]})]
    ctx = _FakeContext(original)
    await ef.on_generating_messages(cast(Any, ctx))
    assert ctx.state.tool_events == original
    assert tracer.spans == []


@pytest.mark.asyncio
async def test_failures_restore_original_events__AC_EVID_13(monkeypatch: Any) -> None:
    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1))
    original_event = _event(
        "built-in:tavily_search", {"results": [{"title": "t", "content": "c", "score": 0.9}]}
    )

    # 打分阶段异常 → 保留原始事件，不抛出
    async def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("fusion boom")

    monkeypatch.setattr(ef, "rerank_and_filter", boom)
    ctx = _FakeContext([original_event])
    res = await ef.on_generating_messages(cast(Any, ctx))
    assert res.name == "CALL_NEXT"
    assert ctx.state.tool_events == [original_event]

    # 注入阶段异常 → 恢复原始事件
    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1))
    ctx2 = _FakeContext([original_event])

    async def fail_add(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("add failed")

    monkeypatch.setattr(ctx2, "add_tool_event", fail_add)
    await ef.on_generating_messages(cast(Any, ctx2))
    assert ctx2.state.tool_events == [original_event]


@pytest.mark.asyncio
async def test_hook_registered_after_retrieval() -> None:
    from parlant.core.engines.alpha.hooks import EngineHooks

    from app.extensions.observability.hooks import configure_engine_hooks
    from app.extensions.retrieval import on_generating_messages as retrieval_hook

    hooks = await configure_engine_hooks(EngineHooks())
    assert hooks.on_generating_messages[-2] is retrieval_hook
    assert hooks.on_generating_messages[-1] is ef.on_generating_messages


class _FakeLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def info(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        self.records.append(("info", str(msg)))

    def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        self.records.append(("warning", str(msg)))


@pytest.mark.asyncio
async def test_request_logging_with_trace_id_and_pipeline_counts__AC_EVID_19(monkeypatch: Any) -> None:
    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1, top_k=5))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    ctx = _FakeContext(
        [
            _event(
                "built-in:tavily_search",
                {
                    "results": [
                        {"title": "相关标题", "content": "相关内容", "url": "https://ex.test/same", "score": 0.9},
                        {"title": "低分标题", "content": "低分内容", "url": "https://ex.test/low", "score": 0.01},
                    ]
                },
            ),
            _event(
                "built-in:行业研报",
                {
                    "results": [
                        {"title": "相关标题", "content": "相关内容", "url": "https://ex.test/same", "score": 0.8}
                    ]
                },
                metadata={"retriever_id": "rtr_1"},
            ),
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    infos = [msg for lvl, msg in fake_logger.records if lvl == "info"]
    prefix = "[evidence-fusion] [trace-test-1]"
    source_infos = [m for m in infos if m.startswith(prefix) and " source_normalized " in m]
    assert len(source_infos) == 2  # 成功归一化的每个来源都有独立日志（含 skill/retriever/tavily）
    normalized = next(m for m in infos if m.startswith(prefix) and "] normalized " in m)
    assert "session_id=sess-test-1" in normalized
    assert "normalized_count=3" in normalized
    assert '"source": "tavily_search"' in normalized
    assert '"items": 2' in normalized
    assert '"parse_mode": "tavily"' in normalized

    removed = next(m for m in infos if m.startswith(prefix) and "] dedupe_removed " in m)
    assert "count=1" in removed
    assert '"merge_reason": "exact"' in removed or '"merge_reason": "near_dup"' in removed
    assert '"content_preview": "相关内容"' in removed
    assert "merged_into" in removed
    kept = next(m for m in infos if m.startswith(prefix) and "] dedupe_kept " in m)
    assert "count=2" in kept
    assert '"content_preview"' in kept
    # 内容详情只节选前 50 字符
    assert "低分内容" in kept and len(kept) < 4000

    rerank = next(m for m in infos if m.startswith(prefix) and "] rerank " in m)
    assert "deduped=2" in rerank
    assert "threshold_passed=1" in rerank
    assert "rerank_kept=1" in rerank
    assert "dropped_threshold=1" in rerank
    assert "dropped_topk=0" in rerank
    injected = next(m for m in infos if m.startswith(prefix) and "] injected " in m)
    assert "normalized=3" in injected
    assert "deduped=2" in injected
    assert "threshold_passed=1" in injected
    assert "rerank_kept=1" in injected
    assert "injected_items=1" in injected
    assert "injection_truncated=False" in injected
    assert "replaced_events=2" in injected


@pytest.mark.asyncio
async def test_request_logging_for_skipped_requests__AC_EVID_19(monkeypatch: Any) -> None:
    _install(monkeypatch, _definition(enabled=False))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    ctx = _FakeContext([])
    await ef.on_generating_messages(cast(Any, ctx))
    msg = next(m for _l, m in fake_logger.records if " skipped " in m)
    assert msg.startswith("[evidence-fusion] [trace-test-1]") and "reason=disabled" in msg

    _install(monkeypatch, _definition(enabled=True, use_embedding=False))
    fake_logger2 = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger2)
    ctx2 = _FakeContext([])
    await ef.on_generating_messages(cast(Any, ctx2))
    msg2 = next(m for _l, m in fake_logger2.records if " skipped " in m)
    assert msg2.startswith("[evidence-fusion] [trace-test-1]") and "reason=no_eligible_events" in msg2


@pytest.mark.asyncio
async def test_request_logging_records_injection_truncated__AC_EVID_19(monkeypatch: Any) -> None:
    _install(
        monkeypatch,
        _definition(
            enabled=True,
            use_embedding=False,
            min_final_score=0.1,
            top_k=6,
            max_item_chars=100,
            max_prompt_chars=1000,
        ),
    )
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    results = [
        {
            "title": f"标题{i}",
            "content": "长内容" * 200 + str(i),
            "url": f"https://ex.test/{i}",
            "score": 0.9 - i * 0.01,
        }
        for i in range(8)
    ]
    ctx = _FakeContext([_event("built-in:tavily_search", {"results": results})])
    await ef.on_generating_messages(cast(Any, ctx))
    injected = next(m for _l, m in fake_logger.records if "] injected " in m)
    assert injected.startswith("[evidence-fusion] [trace-test-1]")
    assert "injection_truncated=True" in injected
    assert "injected_items=" in injected and "injection_chars=" in injected
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block.get("truncated") is True


@pytest.mark.asyncio
async def test_skill_parse_degraded_and_failed_skill_logs__AC_EVID_20(monkeypatch: Any) -> None:
    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    ctx = _FakeContext(
        [
            _event(
                "built-in:invoke_skill",
                {
                    "status": "ok",
                    "skill": "broken_json_skill",
                    "evidence_fusion": True,
                    "output": "第一段结果说明\n\n第二段结果说明",
                    "output_contract": {"format": "json"},
                },
            ),
            _event(
                "built-in:invoke_skill",
                {
                    "status": "failed",
                    "skill": "timeout_skill",
                    "evidence_fusion": True,
                    "error_code": "SKILL_TIMEOUT",
                    "error": "技能执行超时（30s）",
                },
            ),
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    warnings = [msg for lvl, msg in fake_logger.records if lvl == "warning"]
    degraded = next(m for m in warnings if "] normalize_degraded " in m)
    assert degraded.startswith("[evidence-fusion] [trace-test-1]")
    assert "source=skill:broken_json_skill" in degraded
    assert "parse_mode=text" in degraded
    assert "json_parse_failed" in degraded
    skipped = next(m for m in warnings if "] skipped_events " in m)
    assert skipped.startswith("[evidence-fusion] [trace-test-1]")
    assert "timeout_skill" in skipped
    assert "SKILL_TIMEOUT" in skipped
    assert "技能执行超时" in skipped


@pytest.mark.asyncio
async def test_logging_and_span_include_substage_timings__AC_EVID_22(monkeypatch: Any) -> None:
    tracer = _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    ctx = _FakeContext(
        [
            _event(
                "built-in:tavily_search",
                {"results": [{"title": "t", "content": "c", "url": "https://ex.test/1", "score": 0.9}]},
            )
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    span = tracer.spans[0]
    meta = json.loads(span.attrs["langfuse.observation.metadata"])
    for key in ("normalization_ms", "dedupe_ms", "embedding_ms", "scoring_ms", "block_ms"):
        assert key in meta and isinstance(meta[key], (int, float)) and meta[key] >= 0
    rerank = next(m for _l, m in fake_logger.records if "] rerank " in m)
    for key in ("dedupe_ms=", "embedding_ms=", "scoring_ms="):
        assert key in rerank
    injected = next(m for _l, m in fake_logger.records if "] injected " in m)
    for key in (
        "normalization_ms=",
        "dedupe_ms=",
        "embedding_ms=",
        "scoring_ms=",
        "block_ms=",
        "inject_ms=",
        "total_elapsed_ms=",
    ):
        assert key in injected


@pytest.mark.asyncio
async def test_llm_judge_default_off_does_not_call__AC_EVID_10(monkeypatch: Any) -> None:
    tracer = _install(
        monkeypatch,
        _definition(enabled=True, use_embedding=False, min_final_score=0.1, use_llm_judge=False),
    )
    from app.services import evidence_judge

    async def should_not_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("use_llm_judge=false 不应调用 LLM")

    monkeypatch.setattr(evidence_judge, "judge_conflicts", should_not_call)
    ctx = _FakeContext(
        [
            _event(
                "built-in:tavily_search",
                {
                    "results": [
                        {"title": "A", "content": "value 1", "url": "https://ex.test/a", "score": 0.9},
                        {"title": "B", "content": "value 2", "url": "https://ex.test/b", "score": 0.8},
                    ]
                },
            )
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block["status"] == "ok"
    meta = json.loads(tracer.spans[0].attrs["langfuse.observation.metadata"])
    assert meta["conflicts"] == 0
    assert meta["llm_judge_called"] is False


@pytest.mark.asyncio
async def test_llm_judge_conflict_injects_directive__AC_EVID_09(monkeypatch: Any) -> None:
    tracer = _install(
        monkeypatch,
        _definition(enabled=True, use_embedding=False, min_final_score=0.1, use_llm_judge=True),
    )
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    from app.services import evidence_judge
    from app.services.evidence_judge import ConflictJudgeResult

    async def fake_judge(items: Any, query: str, config: Any, **kwargs: Any) -> ConflictJudgeResult:
        return ConflictJudgeResult(
            conflicts=[
                {
                    "claim": "2026Q3 营收",
                    "sources": [
                        {"item_id": 1, "source": "tavily_search", "value": "value 1"},
                        {"item_id": 2, "source": "tavily_search", "value": "value 2"},
                    ],
                }
            ],
            rejected_count=1,
            called=True,
            elapsed_ms=12.5,
        )

    monkeypatch.setattr(evidence_judge, "judge_conflicts", fake_judge)
    ctx = _FakeContext(
        [
            _event(
                "built-in:tavily_search",
                {
                    "results": [
                        {"title": "A", "content": "value 1", "url": "https://ex.test/a", "score": 0.9},
                        {"title": "B", "content": "value 2", "url": "https://ex.test/b", "score": 0.8},
                    ]
                },
            )
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block["status"] == "conflict"
    assert block["evidence_conflict"] is True
    assert "多个数据源数据矛盾" in block["directive"]
    assert block["conflicts"][0]["claim"] == "2026Q3 营收"
    assert len(block["items"]) == 2
    meta = json.loads(tracer.spans[0].attrs["langfuse.observation.metadata"])
    assert meta["conflicts"] == 1
    assert meta["conflict_rejected"] == 1
    assert meta["llm_judge_called"] is True
    assert meta["llm_judge_ms"] == 12.5
    injected = next(m for _l, m in fake_logger.records if "] injected " in m)
    assert "conflicts=1" in injected
    assert "llm_judge_called=True" in injected


@pytest.mark.asyncio
async def test_llm_judge_fallback_keeps_ok_and_logs_warning__AC_EVID_10(monkeypatch: Any) -> None:
    _install(
        monkeypatch,
        _definition(enabled=True, use_embedding=False, min_final_score=0.1, use_llm_judge=True),
    )
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ef, "logger", fake_logger)
    from app.services import evidence_judge
    from app.services.evidence_judge import ConflictJudgeResult

    async def fake_judge(*args: Any, **kwargs: Any) -> ConflictJudgeResult:
        return ConflictJudgeResult(called=True, fallback_reason="timeout", elapsed_ms=8.0)

    monkeypatch.setattr(evidence_judge, "judge_conflicts", fake_judge)
    ctx = _FakeContext(
        [
            _event(
                "built-in:tavily_search",
                {
                    "results": [
                        {"title": "A", "content": "value 1", "url": "https://ex.test/a", "score": 0.9},
                        {"title": "B", "content": "value 2", "url": "https://ex.test/b", "score": 0.8},
                    ]
                },
            )
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block["status"] == "ok"
    warnings = [m for lvl, m in fake_logger.records if lvl == "warning"]
    fb = next(m for m in warnings if "llm_judge_fallback" in m)
    assert fb.startswith("[evidence-fusion] [trace-test-1]")
    assert "reason=timeout" in fb


@pytest.mark.asyncio
async def test_only_retriever_tavily_and_enabled_skill_fuse__AC_EVID_23(monkeypatch: Any) -> None:
    _install(monkeypatch, _definition(enabled=True, use_embedding=False, min_final_score=0.1, top_k=5))
    ctx = _FakeContext(
        [
            _event(
                "built-in:custom_company_lookup",
                {"results": [{"title": "远程工具结果", "content": "自定义工具正文", "url": "https://ex.test/r1"}]},
            ),
            _event(
                "built-in:invoke_skill",
                {
                    "status": "ok",
                    "skill": "eastmoney_financial_search",
                    "evidence_fusion": True,
                    "output": json.dumps({"results": [{"title": "融合技能结果", "content": "技能正文"}]}, ensure_ascii=False),
                },
            ),
            _event(
                "built-in:invoke_skill",
                {
                    "status": "ok",
                    "skill": "eastmoney_select_stock",
                    "evidence_fusion": False,
                    "output": json.dumps({"results": [{"title": "完整保留技能结果", "content": "选股正文"}]}, ensure_ascii=False),
                },
            ),
            _event(
                "built-in:行业研报",
                {"results": [{"title": "检索器结果", "content": "研报正文", "url": "https://ex.test/r2"}]},
                metadata={"retriever_id": "rtr_1"},
            ),
            _event(
                "built-in:tavily_search",
                {"results": [{"title": "Tavily 结果", "content": "新闻正文", "url": "https://ex.test/r3"}]},
            ),
            _event("built-in:variable_update", {"status": "ok"}),
        ]
    )
    await ef.on_generating_messages(cast(Any, ctx))
    kinds = [e.data["tool_calls"][0]["tool_id"] for e in ctx.state.tool_events]
    assert kinds.count("built-in:evidence_fusion") == 1
    # 只融合 retriever / tavily / evidence_fusion=true 的技能
    assert "built-in:行业研报" not in kinds
    assert "built-in:tavily_search" not in kinds
    # 未开启融合的技能、remote 工具、无关内置工具原样保留
    assert kinds.count("built-in:invoke_skill") == 1
    assert "built-in:custom_company_lookup" in kinds
    assert "built-in:variable_update" in kinds
    fused = next(
        e for e in ctx.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert block["status"] == "ok"
    text = json.dumps(block, ensure_ascii=False)
    assert "融合技能结果" in text
    assert "完整保留技能结果" not in text
    assert "自定义工具正文" not in text
    assert "检索器结果" in text and "Tavily 结果" in text


@pytest.mark.asyncio
async def test_llm_rerank_default_off_and_enabled_reorders__AC_EVID_23(monkeypatch: Any) -> None:
    from app.services import evidence_judge
    from app.services.evidence_judge import RerankJudgeResult

    async def should_not_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("use_llm_rerank=false 不应调用")

    _install(
        monkeypatch,
        _definition(enabled=True, use_embedding=False, min_final_score=0.1, use_llm_rerank=False),
    )
    monkeypatch.setattr(evidence_judge, "rerank_with_llm", should_not_call)
    events = [
        _event(
            "built-in:tavily_search",
            {
                "results": [
                    {"title": "A", "content": "value 1", "url": "https://ex.test/a", "score": 0.9},
                    {"title": "B", "content": "value 2", "url": "https://ex.test/b", "score": 0.8},
                ]
            },
        )
    ]
    ctx = _FakeContext(events)
    await ef.on_generating_messages(cast(Any, ctx))

    tracer = _install(
        monkeypatch,
        _definition(enabled=True, use_embedding=False, min_final_score=0.1, use_llm_rerank=True),
    )

    async def rerank(items: Any, query: str, config: Any, **kwargs: Any) -> RerankJudgeResult:
        return RerankJudgeResult(scores={1: 0.0, 2: 1.0}, called=True, elapsed_ms=7.5)

    monkeypatch.setattr(evidence_judge, "rerank_with_llm", rerank)
    ctx2 = _FakeContext(events)
    await ef.on_generating_messages(cast(Any, ctx2))
    fused = next(
        e for e in ctx2.state.tool_events if e.data["tool_calls"][0]["tool_id"] == "built-in:evidence_fusion"
    )
    block = fused.data["tool_calls"][0]["result"]["data"]["evidence_fusion"]
    assert [it["title"] for it in block["items"]] == ["B", "A"]
    meta = json.loads(tracer.spans[0].attrs["langfuse.observation.metadata"])
    assert meta["llm_rerank_called"] is True
    assert meta["llm_rerank_ms"] == 7.5


@pytest.mark.asyncio
async def test_resolve_skill_plan_propagates_evidence_fusion_flag__AC_EVID_23(
    monkeypatch: Any,
) -> None:
    from app.services import skill_runner
    from app.services.builtin_tools import _resolve_skill_plan_result

    async def fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "skill": "eastmoney_financial_search", "output": "ok"}

    monkeypatch.setattr(skill_runner, "run_llm_skill", fake_run)
    plan = {
        "status": "requires_llm",
        "mode": "llm",
        "skill": "eastmoney_financial_search",
        "instructions": "x",
        "input": "q",
        "timeout_seconds": 10,
        "evidence_fusion": True,
    }
    res = await _resolve_skill_plan_result(plan, "eastmoney_financial_search", "q")
    assert res["evidence_fusion"] is True
