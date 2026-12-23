"""runtime invoke_skill 对 server 结构化错误码的透传（docs/specs/skill-invoke-execution.md）。"""

import pytest

from app.services import skill_runner
from app.services.builtin_tools import _resolve_skill_plan_result, _skill_http_error_payload


def test_skill_http_error_payload__AC_SKILLEXEC_11() -> None:
    body = {"detail": "技能缺少环境变量：NEED_ENV_X", "error_code": "SKILL_MISSING_ENV"}
    payload = _skill_http_error_payload(422, body, "eastmoney_financial_data")
    assert payload["status"] == "failed"
    assert payload["skill"] == "eastmoney_financial_data"
    assert payload["error_code"] == "SKILL_MISSING_ENV"
    assert payload["error"] == "技能调用失败（HTTP 422）：技能缺少环境变量：NEED_ENV_X"

    # 非 JSON 错误体：回退为文本，不抛异常、不虚构 error_code
    text_payload = _skill_http_error_payload(502, "bad gateway", "demo")
    assert text_payload["status"] == "failed"
    assert "bad gateway" in text_payload["error"]
    assert "error_code" not in text_payload

    # detail 缺失：给出可读兜底
    empty_payload = _skill_http_error_payload(404, {"detail": ""}, "demo")
    assert "未知错误" in empty_payload["error"]
    assert "error_code" not in empty_payload


@pytest.mark.asyncio
async def test_resolve_skill_plan_result__AC_SKILLEXEC_16(monkeypatch: pytest.MonkeyPatch) -> None:
    called: dict = {}

    async def fake_run(name: str, instructions: str, input_text: str, timeout_seconds: float):
        called.update(
            name=name, instructions=instructions, input_text=input_text, timeout_seconds=timeout_seconds
        )
        return {
            "status": "ok",
            "skill": name,
            "mode": "llm",
            "output": "llm-output",
            "truncated": False,
            "output_empty": False,
            "warnings": [],
        }

    monkeypatch.setattr(skill_runner, "run_llm_skill", fake_run)

    # '脚本型结果' 原样透传
    script_result = {
        "status": "ok",
        "skill": "script_skill",
        "exit_code": 0,
        "output": "script-output",
        "truncated": False,
    }
    assert await _resolve_skill_plan_result(script_result, "script_skill", "x") is script_result

    # requires_llm 计划 → 调用 LLM runner
    plan = {
        "status": "requires_llm",
        "mode": "llm",
        "skill": "text_skill",
        "instructions": "流程",
        "input": "预算问题",
        "timeout_seconds": 45,
    }
    res = await _resolve_skill_plan_result(plan, "fallback", "原始 input")
    assert res["status"] == "ok" and res["output"] == "llm-output" and res["mode"] == "llm"
    assert called == {
        "name": "text_skill",
        "instructions": "流程",
        "input_text": "预算问题",
        "timeout_seconds": 45.0,
    }
