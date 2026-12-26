"""会话诊断服务（异步后台任务）：按轮核验回复是否符合预期并给出失败原因。

流程：
1. `start(session_id)`：查会话台账 → 定位 agent 版本/草稿状态 + 定义 hash → 建 `session_diagnoses`
   记录（pending）→ 后台 asyncio 任务执行（同会话已有 pending/running 时复用）。
2. `_run(diag_id)`：
   - 读取 `session_messages` 按 request_id 分轮（最近 `diagnosis_max_turns` 轮）；
   - 拉取每轮 trace（Langfuse observations；缺失则降级为消息级证据并标注）；
   - 确定性规则检查（工具错误/空结果、检索空命中、无指南命中、prompt 过长、空回复）；
   - 调用诊断模型（独立配置 DIAGNOSIS_LLM_*，OpenAI 兼容 /chat/completions），按系统级
     skill `session_diagnosis`（缺失时用内置默认 SOP）输出结构化 JSON；
   - 合并确定性 findings 与 LLM 判定 → 落库 completed（失败 → failed + error）。
3. `latest(session_id)`：返回最近诊断 + 版本/轮次新鲜度标记（草稿是否已更新、是否有新消息）。

诊断模型与对话/评估模型解耦；对被测 Agent 的对话链路零侵入。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import Settings
from app.repository.agent_definition_repository import AgentDefinitionRepository
from app.repository.diagnosis_repository import SessionDiagnosisRepository
from app.repository.session_message_repository import SessionMessageRepository
from app.repository.user_session_repository import UserSessionRepository

logger = logging.getLogger(__name__)

DIAGNOSIS_SKILL_NAME = "session_diagnosis"

DEFAULT_DIAGNOSIS_SOP = """你是「客服 Agent 会话诊断专家」。你会拿到一份被测 Agent 的定义摘要、按轮组织的对话记录，
以及每轮的执行证据（trace 中的指南匹配、旅程路径、工具调用与返回、检索器命中、prompt 长度等）。

请逐轮判断 Agent 的回复是否符合预期，并找出问题与原因。失败模式类型（type）使用以下枚举：
- GUIDELINE_MISSED：应命中的指南未命中 / 命中错误指南
- GUIDELINE_CONFIG：指南配置导致的行为异常（条件重叠、动作不清、工具引用错误等）
- JOURNEY_ERROR：旅程推进错误（卡节点、分支错误、条件表缺失、循环等）
- TOOL_ERROR：工具调用失败（报错/超时/参数错误/调错工具）
- TOOL_EMPTY：工具调用成功但结果为空或无效
- RETRIEVER_EMPTY：检索器无命中 / 知识缺失 / 评分过低
- RETRIEVER_UNEXPECTED：检索器触发时机异常（该触发未触发 / 不该触发却触发）
- PROMPT_OVERFLOW：prompt 过长/截断/上下文缺失或重复
- PROMPT_CONTEXT：变量/术语/上下文注入异常
- LLM_HALLUCINATION：回复包含工具/检索证据不支持的内容（编造数据、来源、结论）
- LLM_INSTRUCTION_VIOLATION：回复违反命中指南 action / 预设话术 / 约束
- HANDOFF_ISSUE：人工转交时机/状态异常
- EMPTY_REPLY：无回复或空回复
- OTHER：其它问题

要求：
1. 只依据提供的证据判断；证据不足时 verdict 用 "unknown"，不要猜测；每条 issue 必须给出 evidence（消息/span/trace 标识或定义字段路径）。
   特别注意：如果某个工具/检索器证据标注 "truncated": true 或内容被截断，**不得仅凭可见片段断言某信息不存在 / 是编造**（日期、文号、来源等可能在未展示部分），应标为 unknown 或注明需完整证据核实。
2. 确定性 findings（deterministic_issues）已由规则引擎给出，请不要重复编造；可补充或修正其解释。
3. 严格输出 JSON（不要 markdown 代码块），格式：
{
  "turns": [
    {
      "turn_index": 1,
      "verdict": "ok | issue | unknown",
      "issues": [
        {
          "type": "GUIDELINE_MISSED",
          "severity": "error | warning | info",
          "title": "一句话问题",
          "detail": "原因与证据说明",
          "evidence": ["trace:xxx", "span:yyy", "guideline:gdl_x"],
          "suggestion": "可执行的修复建议"
        }
      ]
    }
  ],
  "summary": "整段会话的总体结论（2-4 句）"
}"""

PROMPT_OVERFLOW_CHARS = 60000

# 追加到诊断系统提示词后的引擎约定/证据约束（不管加载的是系统技能还是默认 SOP 都生效）
DIAGNOSIS_GUARDRAILS = """【引擎约定与证据约束（必须遵守）】
1. 旅程触发器指南：definition.journeys[].triggers 会在运行时由 SDK 自动生成一条随机 id、action 为空的触发器指南，
   其 condition 等于 triggers 文本。evidence.matched_guideline_details 会给出命中指南的 condition/action；
   若某随机 id 指南的 condition 与旅程 triggers 一致，它属于该旅程的触发器指南，**不得**报成“未知指南/未在定义中出现/无法核验”。
   若某个指南确实不在 definition.guidelines/observations 也不对应任何 journey trigger，才可提示无法核验。
2. 轮次计数：轮次数/停滞轮次必须严格按 evidence 中出现的 turn_index 计数，不得推断或夸大（例如证据只有第2、3轮时不能说“连续3轮”）；
   若后续轮次已推进到新节点，不得称“卡死/卡住”，只能客观描述“某节点缺少 fallback 分支，出现重复提示”。
3. PROMPT_OVERFLOW：只有 evidence.prompt_max_chars 超过 60000 或出现实际截断（prompt_truncated/truncated_turns=true）时才能报 PROMPT_OVERFLOW；
   未超过阈值时最多作为 info 级上下文增长观察，且不要与其它缺陷建立无证据因果（如“可能导致模型忽略某字段”）。
4. 问题归类：当定义中确实没有对应指南、工具、知识/检索器而导致回复含糊时，应归为配置/知识缺口（GUIDELINE_MISSED / GUIDELINE_CONFIG / TOOL_EMPTY / OTHER info），
   **不要**归为 LLM_INSTRUCTION_VIOLATION；只有命中指南 action、预设话术或明确约束未被遵守时才用 LLM_INSTRUCTION_VIOLATION。
5. 工具结果核对：工具结果通过 tool event 进入上下文，不依赖 variable_mappings。引用工具返回值（如 order_id/status）时要逐字段对照；
   回复遗漏/矛盾才是问题，不要建议检查不存在的变量映射。
6. 轻微取舍：客户明确提出偏好（如“别推荐收益太低的”），Agent 展示符合偏好的子集且说明收益参考口径时，不应判为严重问题；最多提示补充筛选说明。"""

_EMPTY_EVIDENCE = {
    "matched_guidelines": [],
    "tools": [],
    "retrievers": [],
    "journey_evidence": [],
    "prompt_max_chars": 0,
}


class DiagnosisError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def compute_definition_hash(definition: Any) -> str:
    raw = json.dumps(definition, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _trunc(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "…"


def _parse_json_maybe(value: Any) -> Any:
    if isinstance(value, (dict, list)) or value is None:
        return value
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        return None


def _group_rounds(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 request_id 将消息分轮：客户消息开启一轮，其后 Agent 回复并入该轮。"""
    rounds: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for m in sorted(messages, key=lambda x: (x.get("id") or 0)):
        role = m.get("role")
        rid = m.get("request_id") or ""
        if role == "customer":
            key = rid or f"pos:{len(rounds)}"
            if key in by_key:
                key = f"{key}:{len(rounds)}"
            r: dict[str, Any] = {
                "request_id": rid,
                "user_message": m.get("content") or "",
                "assistant_messages": [],
                "trace_id": None,
            }
            rounds.append(r)
            by_key[key] = r
        else:
            key = rid or (f"pos:{len(rounds) - 1}" if rounds else "")
            existing = by_key.get(key)
            if existing is None:
                r = {
                    "request_id": rid,
                    "user_message": "",
                    "assistant_messages": [],
                    "trace_id": None,
                }
                rounds.append(r)
                by_key[key or f"pos:{len(rounds) - 1}"] = r
            else:
                r = existing
            r["assistant_messages"].append(
                {
                    "message_id": m.get("message_id"),
                    "content": m.get("content") or "",
                    "sender_type": m.get("sender_type") or "ai",
                    "trace_id": m.get("trace_id"),
                }
            )
            if not r["trace_id"] and m.get("trace_id"):
                r["trace_id"] = m.get("trace_id")
    for i, r in enumerate(rounds, 1):
        r["turn_index"] = i
    return rounds


def _definition_brief(definition: Any) -> dict[str, Any]:
    if not isinstance(definition, dict):
        return {}
    agent_raw = definition.get("agent")
    agent: dict[str, Any] = agent_raw if isinstance(agent_raw, dict) else {}

    def _list(sec: str, key: str) -> list[dict[str, Any]]:
        s = definition.get(sec)
        if not isinstance(s, dict):
            return []
        items = s.get(key)
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    return {
        "agent": {
            "id": agent.get("id"),
            "name": agent.get("name"),
            "description": _trunc(agent.get("description") or "", 800),
        },
        "guidelines": [
            {
                "id": g.get("id"),
                "condition": _trunc(g.get("condition") or "", 400),
                "action": _trunc(g.get("action") or "", 600),
                "tools": g.get("tools") or [],
                "retrievers": g.get("retrievers") or [],
                "priority": g.get("priority"),
                "criticality": g.get("criticality"),
            }
            for g in _list("guidelines", "guidelines")[:60]
        ],
        "observations": [
            {
                "id": g.get("id"),
                "condition": _trunc(g.get("condition") or "", 300),
                "retrievers": g.get("retrievers") or [],
            }
            for g in _list("observations", "observations")[:60]
        ],
        "engine_notes": [
            "journeys[].triggers 会在运行时由 SDK 自动生成随机 id、action 为空的触发器指南；matched_guideline_details 中 condition 等于某旅程 trigger 的随机 id 指南属于该旅程触发器，不是未知指南。",
        ],
        "journeys": [
            {
                "id": j.get("id"),
                "title": j.get("title"),
                "description": _trunc(j.get("description") or "", 400),
                "entry_node": j.get("entry_node"),
                "triggers": [_trunc(t, 200) for t in (j.get("triggers") or [])[:20]],
                "priority": j.get("priority"),
                "composition_mode": j.get("composition_mode"),
                "states": [
                    {
                        "id": st.get("id"),
                        "title": st.get("title"),
                        "type": st.get("type"),
                        "tools": st.get("tool_state") or [],
                        "retrievers": st.get("retrievers") or [],
                        "transitions": [
                            {"condition": _trunc(t.get("condition") or "", 200), "to": t.get("to")}
                            for t in (st.get("transitions") or [])
                            if isinstance(t, dict)
                        ],
                    }
                    for st in (j.get("states") or [])
                    if isinstance(st, dict)
                ],
            }
            for j in _list("journeys", "journeys")[:20]
        ],
        "tools": [
            {"name": t.get("name") or t.get("id"), "type": t.get("type"), "description": _trunc(t.get("description") or "", 200)}
            for t in _list("tools", "tools")[:40]
        ],
        "retrievers": [
            {
                "id": r.get("id"),
                "title": r.get("title"),
                "global": bool(r.get("global")),
                "status": r.get("status"),
            }
            for r in _list("retrievers", "retrievers")[:20]
        ],
        "relationships": [
            {"source": r.get("source"), "kind": r.get("kind"), "target": r.get("target")}
            for r in _list("relationships", "relationships")[:60]
        ],
    }


_TOOL_TEXT_KEYS = (
    "title",
    "name",
    "content",
    "summary",
    "description",
    "text",
    "date",
    "publish_date",
    "source",
    "url",
    "jumpUrl",
    "informationType",
)
_ITEM_HINT_KEYS = {"title", "content", "name", "text", "summary", "description"}
_MAX_ITEM_FIELDS = 24


def _extract_tool_items(
    obj: Any,
    *,
    max_items: int = 10,
    item_chars: int = 600,
    max_depth: int = 8,
) -> tuple[list[dict[str, str]], int, bool]:
    """递归从工具输出 JSON 中提取可读条目（标题/内容/日期/来源等），避免整段前 N 字截断。"""
    found: list[dict[str, str]] = []

    def _walk(node: Any, depth: int) -> None:
        if depth > max_depth or node is None:
            return
        if isinstance(node, str):
            stripped = node.strip()
            if len(stripped) > 80 and stripped[0] in "[{":
                inner = _parse_json_maybe(stripped)
                if inner is not None:
                    _walk(inner, depth + 1)
            return
        if isinstance(node, list):
            dict_items = [x for x in node if isinstance(x, dict)]
            if dict_items and any(_ITEM_HINT_KEYS & set(x.keys()) for x in dict_items):
                for x in dict_items:
                    item: dict[str, str] = {}
                    # 先保留常用文本字段（顺序稳定），再补齐其它标量字段
                    # （如 id/risk_level/expected_return/order_id/status 等，避免误判“无法核验/编造”）
                    for k in _TOOL_TEXT_KEYS:
                        if k in x and x[k] not in (None, ""):
                            item[k] = _trunc(x[k], item_chars)
                    for k, v in x.items():
                        if k in item or k in _TOOL_TEXT_KEYS:
                            continue
                        if v is None or isinstance(v, (dict, list)):
                            continue
                        if isinstance(v, (str, int, float, bool)):
                            item[str(k)] = _trunc(v, item_chars)
                        if len(item) >= _MAX_ITEM_FIELDS:
                            break
                    if item:
                        found.append(item)
                return  # 不继续深入该条目，避免重复
            for x in node:
                _walk(x, depth + 1)
            return
        if isinstance(node, dict):
            for v in node.values():
                _walk(v, depth + 1)

    _walk(obj, 0)
    total = len(found)
    clipped_items = total > max_items
    items = found[:max_items]
    field_truncated = any(
        isinstance(v, str) and v.endswith("…") for item in items for v in item.values()
    )
    return items, total, clipped_items or field_truncated


def _summarize_tool_output(raw: Any, *, max_items: int = 10) -> dict[str, Any]:
    """把工具输出归一为 {items, item_count, truncated}（解析 JSON → 提取多条目；否则文本截断）。"""
    parsed = _parse_json_maybe(raw)
    if parsed is not None:
        items, total, truncated = _extract_tool_items(parsed, max_items=max_items)
        if items:
            # 列表型输出：保留全部条目数量与截断标记
            return {"items": items, "item_count": total, "truncated": truncated}
        flat = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        return {
            "text": _trunc(flat, 4000),
            "truncated": len(flat) > 4000,
        }
    text = str(raw or "")
    return {"text": _trunc(text, 4000), "truncated": len(text) > 4000}


def summarize_observations(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """把一轮 trace 的 observations 压缩为诊断证据摘要（结构化、保留多条结果与截断标记）。"""
    matched: list[str] = []
    matched_details: dict[str, dict[str, str]] = {}
    tools: list[dict[str, Any]] = []
    retrievers: list[dict[str, Any]] = []
    journey_evidence: list[dict[str, Any]] = []
    prompt_max_chars = 0
    for o in observations or []:
        typ = str(o.get("type") or "").upper()
        name = str(o.get("name") or "")
        if typ == "TOOL" or name.startswith("tool:"):
            summary = _summarize_tool_output(o.get("output"))
            tools.append(
                {
                    "name": name,
                    "input": _trunc(o.get("input") if o.get("input") is not None else "", 600),
                    "output": summary,
                }
            )
        elif typ == "RETRIEVER" or name.startswith("retriever:"):
            data = _parse_json_maybe(o.get("output"))
            results = data.get("results") if isinstance(data, dict) else None
            results = results if isinstance(results, list) else []
            hits = []
            for r in results[:5]:
                if isinstance(r, dict):
                    hits.append(
                        {
                            "content": _trunc(r.get("content") or "", 400),
                            "source": _trunc(r.get("source") or "", 160),
                            "score": r.get("score"),
                        }
                    )
            retrievers.append(
                {
                    "name": name,
                    "input": _trunc(o.get("input") if o.get("input") is not None else "", 400),
                    "hit_count": len(results),
                    "truncated": len(results) > 5,
                    "results": hits,
                    "note": data.get("note") if isinstance(data, dict) else None,
                }
            )
        elif name == "guideline_matcher":
            out = _parse_json_maybe(o.get("output"))
            if isinstance(out, dict):
                for m in out.get("matched") or []:
                    if isinstance(m, dict) and m.get("id"):
                        gid = str(m["id"])
                        matched.append(gid)
                        if gid not in matched_details:
                            matched_details[gid] = {
                                "id": gid,
                                "condition": _trunc(m.get("condition") or "", 300),
                                "action": _trunc(m.get("action") or "", 300),
                            }
        elif name.startswith("preparation_iteration"):
            out = _parse_json_maybe(o.get("output"))
            if isinstance(out, dict):
                journey_evidence.append(
                    {
                        "span": name,
                        "resolution": out.get("resolution"),
                        "matched": [
                            str(m.get("id"))
                            for m in (out.get("matched_guidelines") or [])
                            if isinstance(m, dict) and m.get("id")
                        ],
                        "executed_tools": out.get("executed_tools") or [],
                    }
                )
        elif typ == "GENERATION":
            inp = o.get("input")
            if isinstance(inp, str):
                prompt_max_chars = max(prompt_max_chars, len(inp))
    return {
        "matched_guidelines": sorted(set(matched))[:30],
        "matched_guideline_details": [
            matched_details[gid] for gid in sorted(matched_details)[:30]
        ],
        "tools": tools[:20],
        "retrievers": retrievers[:10],
        "journey_evidence": journey_evidence[-4:],
        "prompt_max_chars": prompt_max_chars,
    }


def _mk_issue(
    itype: str,
    severity: str,
    title: str,
    detail: str,
    evidence: list[str],
    suggestion: str = "",
) -> dict[str, Any]:
    return {
        "type": itype,
        "severity": severity,
        "title": title,
        "detail": detail,
        "evidence": evidence,
        "suggestion": suggestion,
    }


def deterministic_checks(
    round_info: dict[str, Any],
    observations: list[dict[str, Any]],
    definition: Any,
) -> list[dict[str, Any]]:
    """确定性规则检查（不依赖 LLM）：工具失败/空结果、检索空命中、无指南命中、prompt 过长、空回复。"""
    issues: list[dict[str, Any]] = []
    trace_id = round_info.get("trace_id") or ""
    base_ev = [f"trace:{trace_id}"] if trace_id else []

    assistant = [
        m for m in (round_info.get("assistant_messages") or []) if str(m.get("content") or "").strip()
    ]
    if not assistant:
        issues.append(
            _mk_issue(
                "EMPTY_REPLY", "error", "本轮没有有效回复",
                "Agent 未生成任何非空回复消息（可能是引擎异常、被拦截或消息落库缺失）",
                base_ev + [f"request:{round_info.get('request_id') or ''}"],
                "检查该轮 trace 是否报错/超时，以及 SSE 旁路是否完整落库",
            )
        )

    def _obs_ev(o: dict[str, Any]) -> list[str]:
        ev = list(base_ev)
        if o.get("id"):
            ev.append(f"span:{o.get('id')}")
        return ev

    for o in observations or []:
        typ = str(o.get("type") or "").upper()
        name = str(o.get("name") or "")
        if typ == "TOOL" or name.startswith("tool:"):
            raw = o.get("output")
            out = _parse_json_maybe(raw)
            if isinstance(out, dict):
                err_code = out.get("error_code")
                err_msg = out.get("error")
                if out.get("status") == "failed" or err_code or (err_msg and out.get("status") != "ok"):
                    issues.append(
                        _mk_issue(
                            "TOOL_ERROR", "error", f"工具 {name} 执行失败",
                            f"error_code={err_code or '-'}；error={_trunc(err_msg or '', 300)}",
                            _obs_ev(o),
                            "查看该工具 span 的输入/错误码，修复参数或下游依赖后重试",
                        )
                    )
                elif out.get("status") == "ok" and (
                    out.get("output_empty") is True
                    or out.get("output") in ("", None)
                ):
                    issues.append(
                        _mk_issue(
                            "TOOL_EMPTY", "warning", f"工具 {name} 返回空结果",
                            "工具执行成功但 output 为空（脚本未输出或查询无结果）",
                            _obs_ev(o),
                            "检查工具输入与下游数据源；确认脚本输出写到了 stdout",
                        )
                    )
            elif raw is None or str(raw).strip() in ("", "null", "{}"):
                issues.append(
                    _mk_issue(
                        "TOOL_EMPTY", "warning", f"工具 {name} 返回空结果",
                        "工具 span 的 output 为空",
                        _obs_ev(o),
                        "检查该工具实现是否正确返回 ToolResult.data",
                    )
                )
        elif typ == "RETRIEVER" or name.startswith("retriever:"):
            data = _parse_json_maybe(o.get("output"))
            results = data.get("results") if isinstance(data, dict) else None
            if not results:
                note = (data.get("note") if isinstance(data, dict) else None) or "检索无命中或结果为空"
                issues.append(
                    _mk_issue(
                        "RETRIEVER_EMPTY", "warning", f"{name} 未命中任何内容",
                        f"{note}；可能存在知识缺失、query 表述不匹配 min_score 阈值过高或数据集未覆盖",
                        _obs_ev(o),
                        "核对知识库是否覆盖该问题；必要时补充文档或调整 min_score/top_k",
                    )
                )
        elif typ == "GENERATION":
            inp = o.get("input")
            if isinstance(inp, str) and len(inp) > PROMPT_OVERFLOW_CHARS:
                issues.append(
                    _mk_issue(
                        "PROMPT_OVERFLOW", "warning", f"prompt 过长（{len(inp)} 字符）",
                        f"span {name} 的 prompt 长度超过 {PROMPT_OVERFLOW_CHARS} 字符，可能挤占上下文或导致截断",
                        _obs_ev(o),
                        "检查检索/工具结果截断与指南数量，精简上下文",
                    )
                )

    # 本轮 trace 有指南匹配记录，但任何一条都没命中（且定义里确实有指南/观察）
    gm_obs = [o for o in (observations or []) if str(o.get("name") or "") == "guideline_matcher"]
    has_any_guideline = bool(
        isinstance(definition, dict)
        and (
            ((definition.get("guidelines") or {}).get("guidelines") or [])
            or ((definition.get("observations") or {}).get("observations") or [])
        )
    )
    if gm_obs and has_any_guideline and str(round_info.get("user_message") or "").strip():
        matched_ids: set[str] = set()
        for o in gm_obs:
            out = _parse_json_maybe(o.get("output"))
            if isinstance(out, dict):
                for m in out.get("matched") or []:
                    if isinstance(m, dict) and m.get("id"):
                        matched_ids.add(str(m["id"]))
        if not matched_ids:
            issues.append(
                _mk_issue(
                    "GUIDELINE_MISSED", "warning", "本轮未命中任何指南",
                    "trace 中有 guideline_matcher span 但结果为空；回复可能缺乏规则约束（路由/兜底缺失）",
                    base_ev + [f"span:{o.get('id')}" for o in gm_obs if o.get("id")],
                    "检查指南条件是否覆盖该意图，或补充兜底指南",
                )
            )
    return issues


def _normalize_llm_issue(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    itype = str(raw.get("type") or raw.get("code") or "OTHER").strip() or "OTHER"
    sev = str(raw.get("severity") or "warning").lower()
    if sev not in ("error", "warning", "info"):
        sev = "warning"
    ev = raw.get("evidence")
    if isinstance(ev, str):
        ev_list = [ev]
    elif isinstance(ev, list):
        ev_list = [str(x) for x in ev][:10]
    else:
        ev_list = []
    return _mk_issue(
        itype,
        sev,
        str(raw.get("title") or raw.get("message") or itype)[:200],
        _trunc(raw.get("detail") or raw.get("description") or "", 1000),
        ev_list,
        _trunc(raw.get("suggestion") or "", 500),
    )


def _journey_trigger_conditions(definition: Any) -> set[str]:
    """收集定义中全部旅程 triggers（规范化文本，用于识别 SDK 生成的触发器指南）。"""
    if not isinstance(definition, dict):
        return set()
    journeys = (definition.get("journeys") or {}).get("journeys") or []
    out: set[str] = set()
    for j in journeys:
        if not isinstance(j, dict):
            continue
        for t in j.get("triggers") or []:
            if isinstance(t, str) and t.strip():
                out.add(t.strip())
    return out


def _trigger_guideline_ids(evidence: dict[str, Any], trigger_conditions: set[str]) -> list[str]:
    """从证据的 matched_guideline_details 中识别旅程触发器指南（condition 命中 trigger 且无 action）。"""
    if not trigger_conditions:
        return []
    ids: list[str] = []
    for d in evidence.get("matched_guideline_details") or []:
        if not isinstance(d, dict):
            continue
        gid = str(d.get("id") or "")
        condition = str(d.get("condition") or "").strip()
        action = str(d.get("action") or "").strip()
        if gid and not action and condition in trigger_conditions:
            ids.append(gid)
    return sorted(set(ids))


def _llm_issue_is_false_positive(
    issue: dict[str, Any], *, trigger_ids: set[str], max_prompt_chars: int
) -> bool:
    """过滤诊断模型在已知引擎约定下产生的确定性误报。"""
    itype = str(issue.get("type") or "")
    if itype == "PROMPT_OVERFLOW" and max_prompt_chars < PROMPT_OVERFLOW_CHARS:
        return True
    if trigger_ids and itype in ("OTHER", "GUIDELINE_CONFIG", "GUIDELINE_MISSED"):
        text = " ".join(
            [
                str(issue.get("title") or ""),
                str(issue.get("detail") or ""),
                *(str(x) for x in (issue.get("evidence") or [])),
            ]
        )
        if any(gid in text for gid in trigger_ids) and any(
            kw in text for kw in ("未知", "未出现", "未在", "未列出", "无法核验", "不存在", "不在定义")
        ):
            return True
    return False


def merge_diagnosis(
    evidence_turns: list[dict[str, Any]], judge: dict[str, Any], *, truncated_turns: bool
) -> dict[str, Any]:
    judge_turns_raw = judge.get("turns")
    judge_turns: list[Any] = judge_turns_raw if isinstance(judge_turns_raw, list) else []
    by_index: dict[int, dict[str, Any]] = {}
    for pos, jt in enumerate(judge_turns):
        if not isinstance(jt, dict):
            continue
        idx = jt.get("turn_index")
        try:
            idx_int = int(idx) if idx is not None else pos + 1
        except (TypeError, ValueError):
            idx_int = pos + 1
        by_index[idx_int] = jt

    trigger_ids: set[str] = set()
    max_prompt_chars = 0
    for ev in evidence_turns:
        raw_evidence = ev.get("evidence")
        evidence: dict[str, Any] = (
            raw_evidence if isinstance(raw_evidence, dict) else _EMPTY_EVIDENCE
        )
        trigger_ids.update(str(x) for x in (evidence.get("journey_trigger_guidelines") or []) if x)
        try:
            max_prompt_chars = max(max_prompt_chars, int(evidence.get("prompt_max_chars") or 0))
        except (TypeError, ValueError):
            pass

    turns_out: list[dict[str, Any]] = []
    total_issues = 0
    error_count = 0
    for ev in evidence_turns:
        idx = int(ev.get("turn_index") or 1)
        jt = by_index.get(idx) or {}
        issues = list(ev.get("deterministic_issues") or [])
        for raw_issue in jt.get("issues") or []:
            norm = _normalize_llm_issue(raw_issue)
            if norm and not _llm_issue_is_false_positive(
                norm, trigger_ids=trigger_ids, max_prompt_chars=max_prompt_chars
            ):
                issues.append(norm)
        verdict = "issue" if issues else "ok"
        if not issues and str(jt.get("verdict") or "").lower() == "unknown":
            verdict = "unknown"
        total_issues += len(issues)
        error_count += sum(1 for i in issues if i.get("severity") == "error")
        turns_out.append(
            {
                "turn_index": idx,
                "request_id": ev.get("request_id"),
                "trace_id": ev.get("trace_id"),
                "user_message": ev.get("user_message"),
                "assistant_messages": ev.get("assistant_messages") or [],
                "verdict": verdict,
                "issues": issues,
                "evidence": ev.get("evidence") or _EMPTY_EVIDENCE,
            }
        )
    summary = str(judge.get("summary") or "").strip()
    if not summary:
        summary = (
            f"共诊断 {len(turns_out)} 轮，发现 {total_issues} 个问题（其中 error {error_count} 个）。"
        )
    return {
        "summary": summary,
        "overall": {
            "verdict": "issue" if total_issues > 0 else "ok",
            "issue_count": total_issues,
            "error_count": error_count,
        },
        "turns": turns_out,
        "truncated_turns": truncated_turns,
    }


class DiagnosisService:
    def __init__(
        self,
        diagnosis_repo: SessionDiagnosisRepository,
        session_repo: UserSessionRepository,
        message_repo: SessionMessageRepository,
        agent_repo: AgentDefinitionRepository,
        langfuse_client: Any,
        settings: Settings,
        skill_service: Any | None = None,
        lease_manager: Any | None = None,
    ) -> None:
        self._repo = diagnosis_repo
        self._sessions = session_repo
        self._messages = message_repo
        self._agents = agent_repo
        self._langfuse = langfuse_client
        self._settings = settings
        self._skills = skill_service
        self._lease = lease_manager
        self._tasks: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------ 版本/定义
    async def _resolve_definition(
        self, *, agent_id: str, agent_status: str, agent_version: str | None
    ) -> Any:
        try:
            if agent_status == "draft":
                doc = await self._agents.get(agent_id, "draft")
            else:
                doc = None
                if agent_version and agent_version not in ("published", "draft"):
                    doc = await self._agents.get(agent_id, agent_version)
                if not doc:
                    doc = await self._agents.get_published(agent_id)
            return doc.get("definition") if doc else None
        except Exception as exc:  # noqa: BLE001 - 定义读取失败不阻断任务创建，诊断时降级
            logger.warning(f"[diagnosis] 读取定义失败 {agent_id}: {exc}")
            return None

    async def _current_definition_hash(self, agent_id: str, agent_status: str) -> str | None:
        try:
            if agent_status == "draft":
                doc = await self._agents.get(agent_id, "draft")
            else:
                doc = await self._agents.get_published(agent_id)
            if not doc:
                return None
            return compute_definition_hash(doc.get("definition"))
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------ 启动 / 查询
    async def start(self, session_id: str, *, requested_by: str | None = None) -> dict[str, Any]:
        ledger = await self._sessions.get(session_id)
        if not ledger:
            raise DiagnosisError(404, f"会话不存在：{session_id}")
        active = await self._repo.find_active(session_id)
        if active:
            return {"diagnosis": active, "reused": True}

        agent_id = str(ledger.get("agent_id") or "")
        instance_id = str(ledger.get("agent_instance_id") or agent_id)
        is_draft = (
            instance_id.endswith("@draft")
            or ledger.get("agent_version") == "draft"
            or ledger.get("agent_status") == "draft"
        )
        agent_status = "draft" if is_draft else "published"
        agent_version = "draft" if is_draft else (ledger.get("agent_version") or None)
        definition = await self._resolve_definition(
            agent_id=agent_id, agent_status=agent_status, agent_version=agent_version
        )
        definition_hash = compute_definition_hash(definition) if definition is not None else ""

        messages = await self._messages.list_by_session(session_id)
        rounds = _group_rounds(messages)
        offsets: list[int] = []
        for m in messages:
            off = m.get("event_offset")
            if off is not None:
                offsets.append(int(off))
        last_offset = max(offsets) if offsets else None

        rec = await self._repo.create(
            {
                "session_id": session_id,
                "agent_id": agent_id,
                "agent_version": agent_version,
                "agent_status": agent_status,
                "definition_hash": definition_hash,
                "turn_count": len(rounds),
                "message_count": len(messages),
                "last_message_offset": last_offset,
                "status": "pending",
                "progress": {"stage": "queued", "turn": 0, "total_turns": len(rounds)},
                "model": self._settings.diagnosis_llm_model or "",
                "requested_by": requested_by,
            }
        )
        task = asyncio.create_task(self._run(rec["id"]), name=f"diagnosis-{rec['id']}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"diagnosis": rec, "reused": False}

    async def latest(self, session_id: str) -> dict[str, Any] | None:
        row = await self._repo.latest_for_session(session_id)
        if not row:
            return None
        current_hash = await self._current_definition_hash(
            str(row.get("agent_id") or ""), str(row.get("agent_status") or "published")
        )
        messages = await self._messages.list_by_session(session_id)
        current_count = len(messages)
        row["is_draft"] = row.get("agent_status") == "draft"
        row["current_definition_hash"] = current_hash
        row["is_current_version"] = (
            bool(current_hash and row.get("definition_hash") == current_hash)
            if current_hash and row.get("definition_hash")
            else None
        )
        row["current_message_count"] = current_count
        row["has_new_messages"] = current_count > int(row.get("message_count") or 0)
        return row

    async def recover_interrupted(self) -> int:
        """仅回收租约已不存在的遗留任务（多副本下不误杀其它副本正在跑的任务）。"""
        if self._lease is None or not getattr(self._lease, "enabled", False):
            return await self._repo.fail_interrupted()
        active = await self._repo.list_active_ids()
        stale = [
            tid for tid in active if not await self._lease.is_leased("diagnosis", tid)
        ]
        return await self._repo.fail_interrupted_ids(stale)

    # ------------------------------------------------------------ 后台执行
    async def _run(self, diag_id: str) -> None:
        if self._lease is not None and getattr(self._lease, "enabled", False):
            async with self._lease.hold("diagnosis", diag_id):
                await self._run_impl(diag_id)
            return
        await self._run_impl(diag_id)

    async def _run_impl(self, diag_id: str) -> None:
        row = await self._repo.get(diag_id)
        if not row:
            return
        total_turns = int(row.get("turn_count") or 0)
        await self._repo.update(
            diag_id,
            {
                "status": "running",
                "started_at": _utcnow(),
                "progress": {"stage": "collecting", "turn": 0, "total_turns": total_turns},
            },
        )
        try:
            session_id = str(row["session_id"])
            messages = await self._messages.list_by_session(session_id)
            rounds = _group_rounds(messages)
            max_turns = max(1, int(self._settings.diagnosis_max_turns or 50))
            truncated_turns = len(rounds) > max_turns
            if truncated_turns:
                rounds = rounds[-max_turns:]
                for i, r in enumerate(rounds, 1):
                    r["turn_index"] = i
            total_turns = len(rounds)

            definition = await self._resolve_definition(
                agent_id=str(row["agent_id"]),
                agent_status=str(row.get("agent_status") or "published"),
                agent_version=row.get("agent_version"),
            )

            trigger_conditions = _journey_trigger_conditions(definition)
            evidence_turns: list[dict[str, Any]] = []
            for i, r in enumerate(rounds, 1):
                observations: list[dict[str, Any]] = []
                trace_id = r.get("trace_id")
                if trace_id and getattr(self._langfuse, "configured", False):
                    try:
                        observations = await self._langfuse.get_trace_observations(trace_id)
                    except Exception as exc:  # noqa: BLE001 - trace 拉取失败降级为消息级诊断
                        logger.warning(f"[diagnosis] 拉取 trace 失败 {trace_id}: {exc}")
                evidence = summarize_observations(observations)
                evidence["journey_trigger_guidelines"] = _trigger_guideline_ids(
                    evidence, trigger_conditions
                )
                det = deterministic_checks(r, observations, definition)
                evidence_turns.append(
                    {
                        "turn_index": r["turn_index"],
                        "request_id": r.get("request_id"),
                        "trace_id": trace_id,
                        "user_message": r.get("user_message") or "",
                        "assistant_messages": r.get("assistant_messages") or [],
                        "evidence": evidence,
                        "deterministic_issues": det,
                    }
                )
                await self._repo.update(
                    diag_id,
                    {"progress": {"stage": "collecting", "turn": i, "total_turns": total_turns}},
                )

            await self._repo.update(
                diag_id,
                {"progress": {"stage": "judging", "turn": total_turns, "total_turns": total_turns}},
            )
            sop_text, sop_source = await self._load_sop()
            user_payload = {
                "agent_definition": _definition_brief(definition),
                "turns": [
                    {
                        "turn_index": t["turn_index"],
                        "user_message": _trunc(t["user_message"], 2000),
                        "assistant_messages": [
                            _trunc(m.get("content") or "", 2000) for m in t["assistant_messages"]
                        ],
                        "evidence": t["evidence"],
                        "deterministic_issues": t["deterministic_issues"],
                    }
                    for t in evidence_turns
                ],
            }
            user_prompt = json.dumps(user_payload, ensure_ascii=False)
            prompt_truncated = len(user_prompt) > 120000
            if prompt_truncated:
                user_prompt = user_prompt[:120000] + "…(truncated)"
            system_prompt = (
                f"{sop_text.rstrip()}\n\n{DIAGNOSIS_GUARDRAILS}"
                if sop_text.strip()
                else DIAGNOSIS_GUARDRAILS
            )
            raw_content = await self._call_llm(system_prompt, user_prompt)
            judge = self._parse_judge_json(raw_content)
            merged = merge_diagnosis(evidence_turns, judge, truncated_turns=truncated_turns)
            result = {
                "diagnosis_id": diag_id,
                "session_id": session_id,
                "agent_id": row["agent_id"],
                "agent_version": row.get("agent_version"),
                "agent_status": row.get("agent_status"),
                "definition_hash": row.get("definition_hash"),
                "model": self._settings.diagnosis_llm_model or "",
                "sop_source": sop_source,
                "prompt_truncated": prompt_truncated,
                **merged,
            }
            await self._repo.update(
                diag_id,
                {
                    "status": "completed",
                    "result": result,
                    "finished_at": _utcnow(),
                    "progress": {
                        "stage": "completed",
                        "turn": total_turns,
                        "total_turns": total_turns,
                    },
                },
            )
        except Exception as exc:  # noqa: BLE001 - 诊断失败记录原因，不抛出
            logger.warning(f"[diagnosis] 诊断失败 {diag_id}: {type(exc).__name__}: {exc}")
            await self._repo.update(
                diag_id,
                {
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}"[:2000],
                    "finished_at": _utcnow(),
                    "progress": {"stage": "failed", "turn": 0, "total_turns": total_turns},
                },
            )

    async def _load_sop(self) -> tuple[str, str]:
        if self._skills is not None:
            try:
                text = await self._skills.get_system_skill_text(DIAGNOSIS_SKILL_NAME)
                if text and text.strip():
                    return text, f"system-skill:{DIAGNOSIS_SKILL_NAME}"
            except Exception as exc:  # noqa: BLE001 - 系统技能不可用回退内置 SOP
                logger.warning(f"[diagnosis] 读取系统诊断技能失败（回退内置 SOP）: {exc}")
        return DEFAULT_DIAGNOSIS_SOP, "default"

    async def _call_llm(self, system_prompt: str, user_prompt: str) -> str:
        model = (self._settings.diagnosis_llm_model or "").strip()
        base = (self._settings.diagnosis_llm_base_url or "").strip().rstrip("/")
        api_key = (self._settings.diagnosis_llm_api_key or "").strip()
        if not model or not base:
            raise DiagnosisError(
                503,
                "未配置诊断模型：请在 server .env 设置 DIAGNOSIS_LLM_MODEL_NAME / "
                "DIAGNOSIS_LLM_BASE_URL / DIAGNOSIS_LLM_API_KEY",
            )
        http_model = model.removeprefix("openai/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload: dict[str, Any] = {
            "model": http_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0,
            "max_tokens": int(self._settings.diagnosis_max_tokens or 8000),
        }
        # DeepSeek 思考型模型需显式关闭 reasoning/thinking（否则 content 为空或仅思考文本；
        # 与 runtime app/patches/do_generate.py 同规则）
        if "deepseek" in http_model.lower():
            base_l = base.lower()
            if "openrouter" in base_l:
                payload["reasoning"] = {"enabled": False}
            elif "api.deepseek.com" in base_l:
                payload["thinking"] = {"type": "disabled"}
        try:
            async with httpx.AsyncClient(
                timeout=float(self._settings.diagnosis_timeout_seconds or 180.0),
                trust_env=False,
            ) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise DiagnosisError(502, f"诊断模型请求失败：{type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400:
            raise DiagnosisError(
                502, f"诊断模型返回 HTTP {resp.status_code}：{resp.text[:300]}"
            )
        try:
            body = resp.json()
            return str(body["choices"][0]["message"]["content"] or "")
        except Exception as exc:
            raise DiagnosisError(502, f"诊断模型响应格式异常：{type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _parse_judge_json(content: str) -> dict[str, Any]:
        text = (content or "").strip()
        # 去掉 markdown 代码块围栏
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[diagnosis] 直接 JSON 解析失败，尝试提取对象：{exc!r}")
        start = text.find("{")
        if start >= 0:
            try:
                parsed, _ = json.JSONDecoder().raw_decode(text[start:])
                if isinstance(parsed, dict):
                    return parsed
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[diagnosis] 提取 JSON 对象失败：{exc!r}")
        logger.warning(f"[diagnosis] 诊断模型返回非合法 JSON，前 300 字：{text[:300]!r}")
        raise DiagnosisError(502, "诊断模型返回内容不是合法 JSON 对象")
