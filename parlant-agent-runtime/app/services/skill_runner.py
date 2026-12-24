"""文本型（纯指令）技能执行器：由 runtime 用同一 LLM 配置按 SKILL.md 指令执行。

调用链：server `/api/internal/skills/invoke` 判定技能无脚本（mode=llm）→ 返回执行计划
`{status:"requires_llm", mode:"llm", skill, instructions, input, timeout_seconds}` →
builtin_tools.invoke_skill 调本模块调用 LLM 生成结果 → 统一 ToolResult 注入最终 prompt。

设计：
- 模型/网关复用 runtime 环境变量 `LITELLM_PROVIDER_MODEL_NAME` / `_BASE_URL` / `_API_KEY`
  （与 Parlant NLP 适配器一致）；DeepSeek + OpenRouter/官方网关同样关闭 reasoning。
- 独立 Langfuse/OTel span `skill:<name>`（type=generation，input/output/model/tokens）。
- V1 无工具调用（纯指令执行）；超时/异常/空输出均转为结构化结果，不抛异常打断会话。
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import litellm
import structlog

from app.utils.log_format import current_trace_id, log_debug, log_warning
from opentelemetry import trace

logger = structlog.get_logger()

MAX_SKILL_OUTPUT_CHARS = 32 * 1024
DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_TOKENS = 2000

ERR_LLM_FAILED = "SKILL_LLM_FAILED"
ERR_LLM_TIMEOUT = "SKILL_LLM_TIMEOUT"
WARN_EMPTY_OUTPUT = "SKILL_EMPTY_OUTPUT"
WARN_OUTPUT_TRUNCATED = "SKILL_OUTPUT_TRUNCATED"


async def _acompletion(**kwargs: Any) -> Any:
    """litellm.acompletion 的薄封装（便于单测 monkeypatch）。"""
    return await litellm.acompletion(**kwargs)


def _model_settings() -> tuple[str, str | None, str | None]:
    model = os.environ.get("LITELLM_PROVIDER_MODEL_NAME", "").strip()
    base_url = os.environ.get("LITELLM_PROVIDER_BASE_URL") or None
    api_key = os.environ.get("LITELLM_PROVIDER_API_KEY") or None
    return model, base_url, api_key


def _reasoning_hints(model: str, base_url: str | None) -> dict[str, Any]:
    """与 app/patches/do_generate.py 同款：DeepSeek 推理模型显式关 reasoning/thinking。"""
    if "deepseek" in model.lower():
        base = (base_url or "").lower()
        if "openrouter" in base:
            return {"reasoning": {"enabled": False}}
        if "api.deepseek.com" in base:
            return {"extra_body": {"thinking": {"type": "disabled"}}}
    return {}


def _truncate_output(text: str, max_chars: int = MAX_SKILL_OUTPUT_CHARS) -> tuple[str, bool]:
    s = (text or "").strip()
    if len(s) > max_chars:
        return s[:max_chars] + "…(truncated)", True
    return s, False


def _extract_content(response: Any) -> str:
    try:
        choices = getattr(response, "choices", None) or []
        if not choices:
            return ""
        msg = getattr(choices[0], "message", None)
        content = getattr(msg, "content", None)
        return str(content or "")
    except Exception:  # noqa: BLE001
        return ""


def _extract_usage(response: Any) -> tuple[int | None, int | None]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None, None
    in_tok = getattr(usage, "prompt_tokens", None)
    if in_tok is None:
        in_tok = getattr(usage, "input_tokens", None)
    out_tok = getattr(usage, "completion_tokens", None)
    if out_tok is None:
        out_tok = getattr(usage, "output_tokens", None)
    return (
        int(in_tok) if isinstance(in_tok, (int, float)) else None,
        int(out_tok) if isinstance(out_tok, (int, float)) else None,
    )


async def run_llm_skill(
    name: str,
    instructions: str,
    input_text: str,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """按 SKILL.md 指令调用 LLM 执行文本型技能，返回与脚本型一致的 ToolResult data 结构。"""
    model, base_url, api_key = _model_settings()
    tracer = trace.get_tracer("parlant-agent.skills")
    with tracer.start_as_current_span(f"skill:{name}") as span:
        try:
            span.set_attribute("langfuse.observation.type", "generation")
            span.set_attribute("langfuse.observation.metadata.skill", name)
            span.set_attribute("langfuse.observation.metadata.execution_mode", "llm")
            span.set_attribute(
                "langfuse.observation.input",
                json.dumps(
                    {"input": input_text, "instructions": (instructions or "")[:4000]},
                    ensure_ascii=False,
                ),
            )
            if model:
                span.set_attribute("gen_ai.request.model", model)
        except Exception as exc:  # noqa: BLE001 - 观测失败不阻断
            log_debug(logger, f"skill-runner:{name}", f"span 属性写入失败（忽略）: {exc!r}", trace_id=current_trace_id())

        if not model:
            return {
                "status": "failed",
                "skill": name,
                "mode": "llm",
                "error_code": ERR_LLM_FAILED,
                "error": "未配置 LITELLM_PROVIDER_MODEL_NAME，无法执行文本型技能",
            }

        messages = [
            {"role": "system", "content": instructions or "你是一个技能执行器，请根据用户输入直接给出结果。"},
            {"role": "user", "content": input_text or ""},
        ]
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": MAX_TOKENS,
        }
        if base_url:
            kwargs["base_url"] = base_url
        if api_key:
            kwargs["api_key"] = api_key
        kwargs.update(_reasoning_hints(model, base_url))

        try:
            response = await asyncio.wait_for(_acompletion(**kwargs), timeout=timeout_seconds)
        except TimeoutError:
            try:
                span.set_attribute("langfuse.observation.level", "ERROR")
                span.set_attribute("langfuse.observation.status_message", "timeout")
            except Exception as span_exc:  # noqa: BLE001
                log_debug(logger, f"skill-runner:{name}", f"span 状态写入失败（忽略）: {span_exc!r}", trace_id=current_trace_id())
            log_warning(logger, f"skill-runner:{name}", f"LLM 文本型技能超时 {timeout_seconds}s", trace_id=current_trace_id())
            return {
                "status": "failed",
                "skill": name,
                "mode": "llm",
                "error_code": ERR_LLM_TIMEOUT,
                "error": f"文本型技能执行超时（{timeout_seconds:.0f}s）",
            }
        except Exception as exc:  # noqa: BLE001 - 技能失败不打断会话
            try:
                span.set_attribute("langfuse.observation.level", "ERROR")
                span.set_attribute("langfuse.observation.status_message", f"{type(exc).__name__}: {exc}")
            except Exception as span_exc:  # noqa: BLE001
                log_debug(logger, f"skill-runner:{name}", f"span 状态写入失败（忽略）: {span_exc!r}", trace_id=current_trace_id())
            log_warning(logger, f"skill-runner:{name}", f"LLM 文本型技能异常：{type(exc).__name__}: {exc}", trace_id=current_trace_id())
            return {
                "status": "failed",
                "skill": name,
                "mode": "llm",
                "error_code": ERR_LLM_FAILED,
                "error": f"文本型技能执行失败：{type(exc).__name__}: {exc}",
            }

        output, truncated = _truncate_output(_extract_content(response))
        output_empty = output == ""
        warnings: list[str] = []
        if output_empty:
            warnings.append(WARN_EMPTY_OUTPUT)
        if truncated:
            warnings.append(WARN_OUTPUT_TRUNCATED)
        try:
            span.set_attribute("langfuse.observation.output", output)
            in_tok, out_tok = _extract_usage(response)
            if in_tok is not None:
                span.set_attribute("gen_ai.usage.input_tokens", in_tok)
            if out_tok is not None:
                span.set_attribute("gen_ai.usage.output_tokens", out_tok)
        except Exception as exc:  # noqa: BLE001
            log_debug(logger, f"skill-runner:{name}", f"span 输出写入失败（忽略）: {exc!r}", trace_id=current_trace_id())
        return {
            "status": "ok",
            "skill": name,
            "mode": "llm",
            "output": output,
            "truncated": truncated,
            "output_empty": output_empty,
            "warnings": warnings,
        }
