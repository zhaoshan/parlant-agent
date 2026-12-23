"""文本型技能 LLM runner 验收测试（docs/specs/skill-invoke-execution.md AC-SKILLEXEC-14/15）。"""

import asyncio
from types import SimpleNamespace

import pytest

from app.services import skill_runner


def _resp(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
    )


@pytest.mark.asyncio
async def test_run_llm_skill_ok_empty_and_truncation__AC_SKILLEXEC_14(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LITELLM_PROVIDER_MODEL_NAME", "openai/test-model")
    monkeypatch.setenv("LITELLM_PROVIDER_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LITELLM_PROVIDER_API_KEY", "test-key")

    captured: dict = {}

    async def fake_acompletion(**kwargs):
        captured.update(kwargs)
        return _resp("  技能执行结果  ")

    monkeypatch.setattr(skill_runner, "_acompletion", fake_acompletion)
    res = await skill_runner.run_llm_skill("text_skill", "流程说明", "用户问题")
    assert res == {
        "status": "ok",
        "skill": "text_skill",
        "mode": "llm",
        "output": "技能执行结果",
        "truncated": False,
        "output_empty": False,
        "warnings": [],
    }
    assert captured["model"] == "openai/test-model"
    assert captured["base_url"] == "https://example.test/v1"
    assert captured["api_key"] == "test-key"
    assert captured["messages"] == [
        {"role": "system", "content": "流程说明"},
        {"role": "user", "content": "用户问题"},
    ]

    # DeepSeek + OpenRouter 关 reasoning（与 do_generate patch 同规则）
    assert skill_runner._reasoning_hints("openai/deepseek/x", "https://openrouter.ai/api/v1") == {
        "reasoning": {"enabled": False}
    }
    assert skill_runner._reasoning_hints("openai/other", "https://openrouter.ai/api/v1") == {}

    # 空输出 → output_empty + 告警
    async def empty_acompletion(**_kwargs):
        return _resp("   ")

    monkeypatch.setattr(skill_runner, "_acompletion", empty_acompletion)
    res_empty = await skill_runner.run_llm_skill("s", "i", "q")
    assert res_empty["status"] == "ok"
    assert res_empty["output"] == ""
    assert res_empty["output_empty"] is True
    assert "SKILL_EMPTY_OUTPUT" in res_empty["warnings"]

    # 超长输出 → 截断 + 告警
    async def long_acompletion(**_kwargs):
        return _resp("x" * 33000)

    monkeypatch.setattr(skill_runner, "_acompletion", long_acompletion)
    res_long = await skill_runner.run_llm_skill("s", "i", "q")
    assert res_long["truncated"] is True
    assert res_long["output"].endswith("…(truncated)")
    assert "SKILL_OUTPUT_TRUNCATED" in res_long["warnings"]


@pytest.mark.asyncio
async def test_run_llm_skill_failures__AC_SKILLEXEC_15(monkeypatch: pytest.MonkeyPatch) -> None:
    # 未配置模型
    monkeypatch.delenv("LITELLM_PROVIDER_MODEL_NAME", raising=False)
    res = await skill_runner.run_llm_skill("s", "i", "q")
    assert res["status"] == "failed"
    assert res["mode"] == "llm"
    assert res["error_code"] == "SKILL_LLM_FAILED"
    assert "LITELLM_PROVIDER_MODEL_NAME" in res["error"]

    monkeypatch.setenv("LITELLM_PROVIDER_MODEL_NAME", "openai/m")

    # LLM 调用异常
    async def boom(**_kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(skill_runner, "_acompletion", boom)
    res2 = await skill_runner.run_llm_skill("s", "i", "q")
    assert res2["status"] == "failed"
    assert res2["error_code"] == "SKILL_LLM_FAILED"
    assert "provider down" in res2["error"]

    # 超时
    async def slow(**_kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr(skill_runner, "_acompletion", slow)
    res3 = await skill_runner.run_llm_skill("s", "i", "q", timeout_seconds=0.05)
    assert res3["status"] == "failed"
    assert res3["error_code"] == "SKILL_LLM_TIMEOUT"
    assert "超时" in res3["error"]
