"""RAGFlow 原始响应 artifact + prompt 截断验收测试（docs/specs/trace-artifacts.md AC-ART-02）。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Self

import pytest

from app.extensions import retrieval
from app.models.definition import RetrieverDef
from app.services import ragflow_retriever as rr


def _retriever() -> RetrieverDef:
    return RetrieverDef(
        id="rtr_1",
        title="行业研报知识库",
        endpoint="https://rag.example.com/api/v1",
        api_key="rag-key",
        dataset_ids=["ds_1"],
        top_k=5,
    )


class _FakeResp:
    status_code = 200
    content = b"{}"

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.mark.asyncio
async def test_ragflow_returns_raw_and_truncated_prompt_data__AC_ART_02(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_content = "研报正文" * 300  # >500 chars
    payload = {
        "code": "0",
        "data": {
            "total": 1,
            "chunks": [
                {
                    "content": long_content,
                    "document_keyword": "report.jsonl",
                    "similarity": 0.88,
                }
            ],
        },
    }
    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            captured["kw"] = kwargs

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, json: Any = None, headers: Any = None) -> _FakeResp:
            captured["body"] = json
            captured["headers"] = headers
            return _FakeResp(payload)

    monkeypatch.setattr(rr.httpx, "AsyncClient", FakeClient)
    data, raw = await rr.retrieve_with_raw(_retriever(), "宁德时代")
    assert captured["kw"]["trust_env"] is False
    assert "api_key" not in json.dumps(captured["body"])
    # prompt 注入仍按 500 字截断
    assert data is not None
    content = data["results"][0]["content"]
    assert len(content) == rr.MAX_CHUNK_CHARS + 1 and content.endswith("…")
    # 原始响应含完整 chunk
    assert raw is not None
    assert raw["response"]["data"]["chunks"][0]["content"] == long_content
    assert raw["request"]["question"] == "宁德时代"
    assert raw["status_code"] == 200

    # 兼容入口 retrieve 仍返回截断 data
    data2 = await rr.retrieve(_retriever(), "宁德时代")
    assert data2 == data


@pytest.mark.asyncio
async def test_retriever_span_artifacts_raw_result__AC_ART_02(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spans: list[Any] = []

    class FakeSpan:
        def __init__(self) -> None:
            self.attrs: dict[str, Any] = {}

        def set_attribute(self, key: str, value: Any) -> None:
            self.attrs[key] = value

    class FakeTracer:
        def start_as_current_span(self, name: str) -> Any:
            span = FakeSpan()

            class _Ctx:
                def __enter__(self) -> FakeSpan:
                    return span

                def __exit__(self, *args: object) -> None:
                    spans.append(span)

            return _Ctx()

    monkeypatch.setattr(retrieval, "trace", SimpleNamespace(get_tracer=lambda _n: FakeTracer()))
    raw_obj = {"query": "q", "request": {}, "status_code": 200, "response": {"chunks": [{"content": "x" * 900}]}}
    data = {"results": [{"content": "x" * 500 + "…", "source": "s", "score": 0.8}], "total": 1}

    async def fake_retrieve_raw(r: Any, q: str) -> tuple[Any, Any]:
        return data, raw_obj

    def fake_dispatch(payload: Any, **kwargs: Any) -> dict[str, Any]:
        return {"artifact_id": "art_r1", "raw_ref": "/api/traces/trace-r/artifacts/art_r1"}

    monkeypatch.setattr(retrieval, "retrieve_with_raw", fake_retrieve_raw)
    monkeypatch.setattr(retrieval, "dispatch_artifact", fake_dispatch)
    out = await retrieval._retrieve_with_span(_retriever(), "q", trace_id="trace-r")
    assert out == data
    attrs = spans[0].attrs
    assert attrs["langfuse.observation.type"] == "retriever"
    assert attrs["langfuse.observation.metadata.raw_ref"] == "/api/traces/trace-r/artifacts/art_r1"
    assert attrs["langfuse.observation.metadata.raw_captured"] == "true"
    assert int(attrs["langfuse.observation.metadata.raw_chars"]) > 500
    assert len(attrs["langfuse.observation.metadata.raw_sha256"]) == 64
    assert attrs["langfuse.observation.metadata.prompt_chunk_max_chars"] == str(rr.MAX_CHUNK_CHARS)
    assert json.loads(attrs["langfuse.observation.output"])["results"][0]["content"].endswith("…")

    # artifact 失败仍返回 data，span 标 raw_captured=false
    spans.clear()

    def fail_dispatch(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(retrieval, "dispatch_artifact", fail_dispatch)
    out2 = await retrieval._retrieve_with_span(_retriever(), "q", trace_id="trace-r")
    assert out2 == data
    assert spans[0].attrs["langfuse.observation.metadata.raw_captured"] == "false"
