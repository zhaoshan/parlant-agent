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
    other_tool = _event("built-in:variable_update", {"status": "done"})
    ctx = _FakeContext([tavily, retriever, skill, failed_skill, other_tool])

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
    assert kinds.count("built-in:invoke_skill") == 1  # 仅失败技能保留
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
