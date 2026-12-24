"""evidence_fusion 配置优先级 / 平台配置缓存验收测试（AC-EVID-14/15/16）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Self

import pytest

from app.models.definition import parse_definition
from app.services import evidence_fusion as ef


def test_config_precedence_definition_over_platform_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "EVIDENCE_FUSION_TOP_K",
        "EVIDENCE_FUSION_MIN_FINAL_SCORE",
        "EVIDENCE_FUSION_ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EVIDENCE_FUSION_TOP_K", "3")
    monkeypatch.setenv("EVIDENCE_FUSION_MIN_FINAL_SCORE", "0.5")

    old_defn = parse_definition({"agent": {"id": "a", "name": "A"}})
    # env 默认
    env_cfg = ef.resolve_effective_config(old_defn)
    assert env_cfg.top_k == 3 and env_cfg.min_final_score == 0.5

    # 平台配置覆盖 env
    platform = {"top_k": 5, "min_final_score": 0.3}
    p_cfg = ef.resolve_effective_config(old_defn, platform)
    assert p_cfg.top_k == 5 and p_cfg.min_final_score == pytest.approx(0.3)

    # Agent 定义覆盖平台配置（未覆盖字段继承平台）
    defn = parse_definition(
        {
            "agent": {"id": "a", "name": "A"},
            "evidence_fusion": {"top_k": 8, "weights": {"alpha": 0.3, "beta": 0.6}},
        }
    )
    cfg = ef.resolve_effective_config(defn, platform)
    assert cfg.top_k == 8
    assert cfg.min_final_score == pytest.approx(0.3)
    assert cfg.weights.alpha == pytest.approx(0.3)
    assert cfg.weights.beta == pytest.approx(0.6)


def test_invalid_platform_override_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVIDENCE_FUSION_TOP_K", raising=False)
    old_defn = parse_definition({"agent": {"id": "a", "name": "A"}})
    cfg = ef.resolve_effective_config(old_defn, {"top_k": 999, "min_final_score": 0.4})
    # 整层非法 → 忽略该层，回退 env/默认（top_k 6）
    assert cfg.top_k == 6 and cfg.min_final_score == pytest.approx(0.45)


@pytest.mark.asyncio
async def test_platform_config_fetch_cache_and_stale_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    state = {"value": {"top_k": 7}, "fail": False}

    class FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"key": "evidence_fusion", "value": state["value"], "version": 1}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            calls.append({"kwargs": kwargs})

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, url: str, headers: Any = None) -> FakeResp:
            calls[-1]["url"] = url
            calls[-1]["headers"] = headers
            if state["fail"]:
                raise RuntimeError("server down")
            return FakeResp()

    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            platform_config_cache_ttl_seconds=30.0,
            platform_config_fetch_timeout_seconds=1.0,
            server_base_url="http://server:8081",
            internal_token="tok",
        ),
    )
    monkeypatch.setattr(ef.httpx, "AsyncClient", FakeClient)
    ef.clear_platform_config_cache()

    # 首次拉取
    v1 = await ef.fetch_platform_config()
    assert v1 == {"top_k": 7}
    assert len(calls) == 1
    assert calls[0]["url"] == "http://server:8081/api/internal/settings/evidence_fusion"
    assert calls[0]["headers"] == {"X-Internal-Token": "tok"}
    assert calls[0]["kwargs"]["trust_env"] is False

    # TTL 内命中缓存，不再请求
    v2 = await ef.fetch_platform_config()
    assert v2 == {"top_k": 7} and len(calls) == 1

    # 过期后刷新失败 → 回退旧缓存并告警
    ef._platform_config_cache["fetched_at"] = 0.0
    state["fail"] = True
    v3 = await ef.fetch_platform_config()
    assert v3 == {"top_k": 7}
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_resolve_effective_config_async_uses_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch(*, force: bool = False) -> dict[str, Any]:
        return {"top_k": 4, "use_llm_judge": True}

    monkeypatch.setattr(ef, "fetch_platform_config", fake_fetch)
    defn = parse_definition({"agent": {"id": "a", "name": "A"}})
    cfg = await ef.resolve_effective_config_async(defn)
    assert cfg.top_k == 4
    assert cfg.use_llm_judge is True
