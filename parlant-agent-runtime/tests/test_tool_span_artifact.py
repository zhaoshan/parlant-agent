"""tool span 预览+摘要+artifact 引用验收测试（docs/specs/trace-artifacts.md AC-ART-01 / 03）。"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.patches import tool_call_span as tcs


class _FakeSpan:
    def __init__(self) -> None:
        self.attrs: dict[str, Any] = {}

    def set_attribute(self, key: str, value: Any) -> None:
        self.attrs[key] = value


class _Ctx:
    def __init__(self, span: _FakeSpan) -> None:
        self.span = span

    def __enter__(self) -> _FakeSpan:
        return self.span

    def __exit__(self, *args: object) -> None:
        return None


class _FakeTracer:
    def __init__(self) -> None:
        self.spans: list[_FakeSpan] = []

    def start_as_current_span(self, name: str) -> _Ctx:
        span = _FakeSpan()
        self.spans.append(span)
        return _Ctx(span)


def _install_span(monkeypatch: pytest.MonkeyPatch) -> _FakeSpan:
    tracer = _FakeTracer()
    monkeypatch.setattr(tcs, "trace", SimpleNamespace(get_tracer=lambda _n: tracer))
    monkeypatch.setattr(tcs, "current_trace_id", lambda: "trace-tool-1")
    monkeypatch.setattr(tcs, "_preview_limit", lambda: 100)
    return tracer  # type: ignore[return-value]


@pytest.mark.asyncio
async def test_tool_span_preview_stats_and_artifact_ref__AC_ART_01(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracer = _install_span(monkeypatch)
    data = {"status": "ok", "skill": "eastmoney_financial_search", "output": "长内容" * 100}
    artifact_calls: list[dict[str, Any]] = []

    async def fake_orig(self: Any, context: Any, tool_call: Any, tool_id: Any) -> Any:
        return SimpleNamespace(result={"data": data})

    def fake_dispatch(payload: Any, **kwargs: Any) -> dict[str, Any]:
        artifact_calls.append({"payload": payload, **kwargs})
        return {
            "artifact_id": "art_123",
            "raw_ref": "/api/traces/trace-tool-1/artifacts/art_123",
        }

    monkeypatch.setattr(tcs, "_orig_run_tool", fake_orig)
    monkeypatch.setattr(tcs, "dispatch_artifact", fake_dispatch)

    context = SimpleNamespace(agent_id="agent-1", session_id="sess-1")
    tool_call = SimpleNamespace(tool_id="built-in:invoke_skill", arguments={"skill": "x"})
    result = await tcs._patched_run_tool(SimpleNamespace(), context, tool_call, "built-in:invoke_skill")
    assert result.result == {"data": data}

    span = tracer.spans[0]  # type: ignore[attr-defined]
    full = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    assert span.attrs["langfuse.observation.output"].endswith("…(truncated)")
    assert len(span.attrs["langfuse.observation.output"]) == 100 + len("…(truncated)")
    assert span.attrs["langfuse.observation.metadata.output_chars"] == str(len(full))
    assert span.attrs["langfuse.observation.metadata.output_sha256"] == hashlib.sha256(
        full.encode("utf-8")
    ).hexdigest()
    assert span.attrs["langfuse.observation.metadata.output_truncated"] == "true"
    assert span.attrs["langfuse.observation.metadata.raw_ref"] == "/api/traces/trace-tool-1/artifacts/art_123"
    assert span.attrs["langfuse.observation.metadata.artifact_id"] == "art_123"
    assert span.attrs["langfuse.observation.metadata.artifact_captured"] == "true"
    assert artifact_calls and artifact_calls[0]["kind"] == "tool"
    assert artifact_calls[0]["name"] == "invoke_skill"
    assert artifact_calls[0]["trace_id"] == "trace-tool-1"
    assert artifact_calls[0]["session_id"] == "sess-1"
    assert artifact_calls[0]["agent_id"] == "agent-1"


@pytest.mark.asyncio
async def test_tool_span_artifact_failure_does_not_block__AC_ART_03(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracer = _install_span(monkeypatch)
    data = {"status": "ok", "short": "x"}
    result_obj = SimpleNamespace(result={"data": data})

    async def fake_orig(*args: Any, **kwargs: Any) -> Any:
        return result_obj

    def fake_dispatch(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(tcs, "_orig_run_tool", fake_orig)
    monkeypatch.setattr(tcs, "dispatch_artifact", fake_dispatch)
    res = await tcs._patched_run_tool(
        SimpleNamespace(),
        SimpleNamespace(agent_id="a", session_id="s"),
        SimpleNamespace(tool_id="built-in:invoke_skill", arguments={}),
        "built-in:invoke_skill",
    )
    assert res is result_obj
    span = tracer.spans[0]  # type: ignore[attr-defined]
    assert span.attrs["langfuse.observation.metadata.output_truncated"] == "false"
    assert span.attrs["langfuse.observation.metadata.artifact_captured"] == "false"
    assert "langfuse.observation.metadata.raw_ref" not in span.attrs
