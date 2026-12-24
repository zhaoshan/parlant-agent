"""runtime artifact 上传验收测试（docs/specs/trace-artifacts.md AC-ART-01 / 03）。"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any, Self

import pytest

from app.services import trace_artifacts as ta


class _FakeLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def warning(self, msg: str) -> None:
        self.records.append(("warning", msg))

    def info(self, msg: str) -> None:
        self.records.append(("info", msg))


def test_payload_stats_deterministic__AC_ART_01() -> None:
    payload = {"status": "ok", "output": "中文结果"}
    chars, sha = ta.payload_stats(payload)
    expected = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    assert chars == len(expected)
    assert sha == hashlib.sha256(expected.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_store_artifact_success_and_headers__AC_ART_01(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "artifact_id": "art_abc",
                "raw_ref": "/api/traces/trace-1/artifacts/art_abc",
                "size": 10,
                "sha256": "s",
            }

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            captured["client_kwargs"] = kwargs

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, json: Any = None, headers: Any = None) -> FakeResp:
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return FakeResp()

    monkeypatch.setattr(
        ta,
        "get_settings",
        lambda: SimpleNamespace(
            trace_artifact_enabled=True,
            trace_artifact_timeout_seconds=1.5,
            server_base_url="http://server:8081",
            internal_token="tok",
        ),
    )
    monkeypatch.setattr(ta.httpx, "AsyncClient", FakeClient)
    meta = await ta.store_artifact(
        {"x": 1},
        kind="tool",
        name="invoke_skill",
        trace_id="trace-1",
        session_id="sess-1",
        agent_id="agent-1",
    )
    assert meta is not None and meta["artifact_id"] == "art_abc"
    assert captured["client_kwargs"]["trust_env"] is False
    assert captured["client_kwargs"]["timeout"] == 1.5
    assert captured["url"] == "http://server:8081/api/internal/artifacts"
    assert captured["headers"] == {"X-Internal-Token": "tok"}
    assert captured["json"] == {
        "trace_id": "trace-1",
        "kind": "tool",
        "name": "invoke_skill",
        "payload": {"x": 1},
        "session_id": "sess-1",
        "agent_id": "agent-1",
        "span_id": None,
    }


@pytest.mark.asyncio
async def test_store_artifact_disabled_missing_trace_and_failure_degrade__AC_ART_03(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = {"post": 0}

    class FailClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, *args: Any, **kwargs: Any) -> Any:
            called["post"] += 1
            raise RuntimeError("server down")

    settings = SimpleNamespace(
        trace_artifact_enabled=True,
        trace_artifact_timeout_seconds=1.0,
        server_base_url="http://server:8081",
        internal_token="",
    )
    monkeypatch.setattr(ta, "get_settings", lambda: settings)
    monkeypatch.setattr(ta.httpx, "AsyncClient", FailClient)

    # 无 trace_id → 不上传
    assert await ta.store_artifact({"a": 1}, kind="tool", name="n", trace_id="") is None
    assert called["post"] == 0

    # 关闭开关 → 不上传
    settings.trace_artifact_enabled = False
    assert await ta.store_artifact({"a": 1}, kind="tool", name="n", trace_id="t1") is None
    assert called["post"] == 0

    # 上传失败 → 返回 None + WARNING（带 trace_id），不抛异常
    settings.trace_artifact_enabled = True
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ta, "logger", fake_logger)
    assert await ta.store_artifact({"a": 1}, kind="tool", name="n", trace_id="t-fail") is None
    assert called["post"] == 1
    assert fake_logger.records and fake_logger.records[0][0] == "warning"
    assert "[trace-artifacts] [t-fail]" in fake_logger.records[0][1]
    assert "server down" in fake_logger.records[0][1]


@pytest.mark.asyncio
async def test_dispatch_artifact_non_blocking_id_and_ref__AC_ART_03(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"artifact_id": captured["json"]["artifact_id"], "raw_ref": "x"}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, json: Any = None, headers: Any = None) -> FakeResp:
            captured["json"] = json
            return FakeResp()

    monkeypatch.setattr(
        ta,
        "get_settings",
        lambda: SimpleNamespace(
            trace_artifact_enabled=True,
            trace_artifact_timeout_seconds=10.0,
            server_base_url="http://server:8081",
            internal_token="",
        ),
    )
    monkeypatch.setattr(ta.httpx, "AsyncClient", FakeClient)
    meta = ta.dispatch_artifact({"x": 1}, kind="tool", name="invoke_skill", trace_id="trace-async")
    assert meta is not None
    aid = meta["artifact_id"]
    assert aid.startswith("art_") and len(aid) == 16
    assert meta["raw_ref"] == f"/api/traces/trace-async/artifacts/{aid}"
    # 后台任务最终带上同一个 artifact_id 上传
    for _ in range(50):
        if "json" in captured:
            break
        await __import__("asyncio").sleep(0.02)
    assert captured["json"]["artifact_id"] == aid
    assert captured["json"]["trace_id"] == "trace-async"

    # 无 trace_id / 关闭开关 → 立即返回 None，不调度
    assert ta.dispatch_artifact({"x": 1}, kind="tool", name="n", trace_id="") is None
