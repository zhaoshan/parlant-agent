"""Agent 定义静态审计（确定性规则，无 LLM 调用）。

落点：Agent 构建页「配置审计」按钮 → `POST /api/agents/{agent_id}/audit`（可传当前未保存的
definition，缺省读取草稿/已发布定义）。

检查范围（issue = {code, severity, entity_type, entity_id, path, message, suggestion}）：
- 结构/唯一性：guideline/journey/state/tool/retriever/variable/canned_response id 冲突
- guideline：空条件/空动作、引用不存在的 tool/retriever/journey/canned_response、重复条件
- journey：entry_node 缺失、transition 目标缺失、不可达状态、fork 无出边、tool 状态空工具、状态引用未知资源
- tool：内置工具名未知、remote 工具缺 url、重名
- retriever：缺 endpoint/dataset_ids/api_key、global=true 又被指南/状态绑定（重复触发）
- variable：重名、freshness_rules 缺 tool、tool 引用未知
- relationship：kind/实体引用未知
"""

from __future__ import annotations

from collections import Counter, deque
from typing import Any

BUILTIN_TOOLS = {
    "journey_node_counter",
    "variable_update",
    "tavily_search",
    "transfer_to_human",
    "invoke_skill",
}
RELATIONSHIP_KINDS = {
    "entailment",
    "priority",
    "dependency",
    "dependency_any",
    "disambiguation",
    "reevaluation",
    "overlap",
}
STATE_TYPES = {"chat", "tool", "fork"}


def _issue(
    code: str,
    severity: str,
    entity_type: str,
    entity_id: str | None,
    path: str,
    message: str,
    suggestion: str = "",
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "path": path,
        "message": message,
        "suggestion": suggestion,
    }


def _section(defn: dict[str, Any], section: str, key: str) -> list[Any]:
    sec = defn.get(section)
    if not isinstance(sec, dict):
        return []
    items = sec.get(key)
    return items if isinstance(items, list) else []


def _dupes(items: list[tuple[str, str, int]]) -> list[tuple[str, str, list[int]]]:
    """返回 [(id, kind, [indexes])]：同一 id 出现多次。"""
    by_id: dict[str, list[int]] = {}
    for ident, _kind, idx in items:
        if ident:
            by_id.setdefault(ident, []).append(idx)
    return [(ident, "dup", idxs) for ident, idxs in by_id.items() if len(idxs) > 1]


def audit_definition(defn: dict[str, Any] | None) -> dict[str, Any]:
    """对一份 Agent 定义做静态审计；返回 {ok, summary, issues}。"""
    issues: list[dict[str, Any]] = []
    if not isinstance(defn, dict):
        return {
            "ok": False,
            "summary": {"errors": 1, "warnings": 0, "infos": 0},
            "issues": [_issue("DEFINITION_INVALID", "error", "agent", None, "$", "定义不是 JSON 对象")],
        }

    agent_raw = defn.get("agent")
    agent: dict[str, Any] = agent_raw if isinstance(agent_raw, dict) else {}
    if not str(agent.get("id") or "").strip():
        issues.append(_issue("AGENT_ID_MISSING", "error", "agent", None, "agent.id", "缺少 agent.id"))
    if not str(agent.get("name") or "").strip():
        issues.append(_issue("AGENT_NAME_MISSING", "warning", "agent", None, "agent.name", "缺少 agent.name", "补充 Agent 名称"))

    guidelines = [g for g in _section(defn, "guidelines", "guidelines") if isinstance(g, dict)]
    observations = [g for g in _section(defn, "observations", "observations") if isinstance(g, dict)]
    journeys = [j for j in _section(defn, "journeys", "journeys") if isinstance(j, dict)]
    tools = [t for t in _section(defn, "tools", "tools") if isinstance(t, dict)]
    retrievers = [r for r in _section(defn, "retrievers", "retrievers") if isinstance(r, dict)]
    variables = [v for v in _section(defn, "variables", "variables") if isinstance(v, dict)]
    canned = [c for c in _section(defn, "canned_responses", "responses") if isinstance(c, dict)]
    relationships = [r for r in _section(defn, "relationships", "relationships") if isinstance(r, dict)]
    glossary = [t for t in _section(defn, "glossary", "glossary") if isinstance(t, dict)]

    # ---------------- 集合与引用表
    guideline_ids = [str(g.get("id") or "") for g in guidelines]
    guideline_id_set = {i for i in guideline_ids if i}
    observation_ids = {str(g.get("id") or "") for g in observations if g.get("id")}
    journey_ids = [str(j.get("id") or "") for j in journeys]
    journey_id_set = {i for i in journey_ids if i}
    state_ids = [
        str(s.get("id") or "")
        for j in journeys
        for s in (j.get("states") or [])
        if isinstance(s, dict)
    ]
    tool_name_list = [
        str(t.get("name") or t.get("id") or "") for t in tools if (t.get("name") or t.get("id"))
    ]
    tool_names = set(tool_name_list)
    tool_id_set = {str(t.get("id") or "") for t in tools if t.get("id")}
    known_tools = tool_names | tool_id_set | BUILTIN_TOOLS
    retriever_ids = [str(r.get("id") or "") for r in retrievers]
    retriever_id_set = {i for i in retriever_ids if i}
    canned_ids = [str(c.get("id") or "") for c in canned]
    canned_id_set = {i for i in canned_ids if i}

    # ---------------- 唯一性（引擎全局存储 id 冲突会报错/静默覆盖）
    for ident, _, idxs in _dupes([(i, "guideline", n) for n, i in enumerate(guideline_ids)]):
        issues.append(_issue(
            "GUIDELINE_DUPLICATE_ID", "error", "guideline", ident,
            f"guidelines.guidelines[{idxs[0]}].id",
            f"指南 id '{ident}' 重复（共 {len(idxs)} 处）",
            "改成唯一 id（引擎全局存储按 id 索引）",
        ))
    for ident, _, idxs in _dupes([(i, "journey", n) for n, i in enumerate(journey_ids)]):
        issues.append(_issue(
            "JOURNEY_DUPLICATE_ID", "error", "journey", ident,
            f"journeys.journeys[{idxs[0]}].id", f"旅程 id '{ident}' 重复（共 {len(idxs)} 处）",
        ))
    for ident, _, idxs in _dupes([(i, "state", n) for n, i in enumerate(state_ids)]):
        issues.append(_issue(
            "STATE_DUPLICATE_ID", "error", "state", ident,
            "journeys.journeys[].states[].id",
            f"旅程状态 id '{ident}' 重复（共 {len(idxs)} 处）",
            "状态 id 进引擎全局存储，重复会静默覆盖——改成全局唯一 id",
        ))
    for ident, _, idxs in _dupes([(i, "retriever", n) for n, i in enumerate(retriever_ids)]):
        issues.append(_issue(
            "RETRIEVER_DUPLICATE_ID", "error", "retriever", ident,
            f"retrievers.retrievers[{idxs[0]}].id", f"检索器 id '{ident}' 重复",
        ))
    for name, cnt in Counter(tool_name_list).items():
        if cnt > 1:
            issues.append(_issue(
                "TOOL_DUPLICATE_NAME", "error", "tool", name, "tools.tools",
                f"工具名 '{name}' 重复（同名工具会互相覆盖）",
            ))
    for ident, _, idxs in _dupes([(i, "canned", n) for n, i in enumerate(canned_ids)]):
        issues.append(_issue(
            "CANNED_DUPLICATE_ID", "error", "canned_response", ident,
            f"canned_responses.responses[{idxs[0]}].id", f"预设话术 id '{ident}' 重复",
        ))
    for name, cnt in Counter(str(v.get("name") or "") for v in variables if v.get("name")).items():
        if cnt > 1:
            issues.append(_issue(
                "VARIABLE_DUPLICATE_NAME", "error", "variable", name, "variables.variables",
                f"变量名 '{name}' 重复（按名解析会不确定）",
            ))
    for name, cnt in Counter(str(t.get("name") or "") for t in glossary if t.get("name")).items():
        if cnt > 1:
            issues.append(_issue(
                "GLOSSARY_DUPLICATE_NAME", "warning", "glossary", name, "glossary.glossary",
                f"术语 '{name}' 重复",
            ))

    # ---------------- 指南 / 观察
    cond_actions: dict[str, list[str]] = {}
    for idx, g in enumerate(guidelines):
        gid = str(g.get("id") or f"#{idx}")
        path = f"guidelines.guidelines[{idx}]"
        cond = str(g.get("condition") or "").strip()
        action = str(g.get("action") or "").strip()
        if not cond:
            issues.append(_issue(
                "GUIDELINE_EMPTY_CONDITION", "warning", "guideline", gid, f"{path}.condition",
                f"指南 {gid} 条件为空（会被当作常驻/全局指南）",
                "补充明确的触发条件",
            ))
        if not action:
            issues.append(_issue(
                "GUIDELINE_EMPTY_ACTION", "warning", "guideline", gid, f"{path}.action",
                f"指南 {gid} 动作为空（仅观察性用途可忽略）",
            ))
        if cond:
            cond_actions.setdefault(cond, []).append(gid)
        if g.get("enabled") is False:
            issues.append(_issue(
                "GUIDELINE_DISABLED", "info", "guideline", gid, f"{path}.enabled",
                f"指南 {gid} 已停用",
            ))
        for t in g.get("tools") or []:
            if str(t) not in known_tools:
                issues.append(_issue(
                    "GUIDELINE_UNKNOWN_TOOL", "error", "guideline", gid, f"{path}.tools",
                    f"指南 {gid} 引用了未定义的工具 '{t}'",
                    "在「工具」中定义该工具，或从指南移除",
                ))
        for rid in g.get("retrievers") or []:
            if str(rid) not in retriever_id_set:
                issues.append(_issue(
                    "GUIDELINE_UNKNOWN_RETRIEVER", "error", "guideline", gid, f"{path}.retrievers",
                    f"指南 {gid} 引用了未定义的检索器 '{rid}'",
                ))
        for cid in g.get("canned_responses") or []:
            if str(cid) not in canned_id_set:
                issues.append(_issue(
                    "GUIDELINE_UNKNOWN_CANNED_RESPONSE", "warning", "guideline", gid, f"{path}.canned_responses",
                    f"指南 {gid} 引用了不存在的预设话术 '{cid}'",
                ))
        for jid in g.get("journey_ids") or []:
            if str(jid) not in journey_id_set:
                issues.append(_issue(
                    "GUIDELINE_UNKNOWN_JOURNEY", "error", "guideline", gid, f"{path}.journey_ids",
                    f"指南 {gid} 引用了不存在的旅程 '{jid}'",
                ))
    for cond, gids in cond_actions.items():
        if len(gids) > 1:
            issues.append(_issue(
                "GUIDELINE_CONDITION_DUPLICATE", "warning", "guideline", gids[0], "guidelines.guidelines",
                f"多条指南条件完全相同（{', '.join(gids)}）：语义重复/冲突，可能同时命中",
                "合并或改写条件区分（必要时用 relationships 优先级消歧）",
            ))

    for idx, g in enumerate(observations):
        gid = str(g.get("id") or f"obs#{idx}")
        path = f"observations.observations[{idx}]"
        if not str(g.get("condition") or "").strip():
            issues.append(_issue(
                "OBSERVATION_EMPTY_CONDITION", "warning", "observation", gid, f"{path}.condition",
                f"观察 {gid} 条件为空",
            ))
        for rid in g.get("retrievers") or []:
            if str(rid) not in retriever_id_set:
                issues.append(_issue(
                    "OBSERVATION_UNKNOWN_RETRIEVER", "error", "observation", gid, f"{path}.retrievers",
                    f"观察 {gid} 引用了未定义的检索器 '{rid}'",
                ))

    # ---------------- 旅程
    for jidx, j in enumerate(journeys):
        jid = str(j.get("id") or f"jny#{jidx}")
        jpath = f"journeys.journeys[{jidx}]"
        states = [s for s in (j.get("states") or []) if isinstance(s, dict)]
        by_id = {str(s.get("id") or ""): s for s in states if s.get("id")}
        entry = str(j.get("entry_node") or "")
        if not states:
            issues.append(_issue(
                "JOURNEY_NO_STATES", "error", "journey", jid, f"{jpath}.states",
                f"旅程 {jid} 没有任何状态",
            ))
            continue
        if not entry:
            issues.append(_issue(
                "JOURNEY_ENTRY_MISSING", "error", "journey", jid, f"{jpath}.entry_node",
                f"旅程 {jid} 未配置 entry_node",
                "指定一个已存在的起始状态",
            ))
        elif entry not in by_id:
            issues.append(_issue(
                "JOURNEY_ENTRY_NOT_FOUND", "error", "journey", jid, f"{jpath}.entry_node",
                f"旅程 {jid} 的 entry_node '{entry}' 不在 states 中",
            ))

        for sidx, s in enumerate(states):
            sid = str(s.get("id") or f"state#{sidx}")
            spath = f"{jpath}.states[{sidx}]"
            stype = str(s.get("type") or "chat")
            if stype not in STATE_TYPES:
                issues.append(_issue(
                    "STATE_INVALID_TYPE", "error", "state", sid, f"{spath}.type",
                    f"状态 {sid} 类型非法：'{stype}'（只支持 chat / tool / fork）",
                ))
            for t in s.get("tool_state") or []:
                if str(t) not in known_tools:
                    issues.append(_issue(
                        "STATE_UNKNOWN_TOOL", "error", "state", sid, f"{spath}.tool_state",
                        f"状态 {sid} 引用了未定义的工具 '{t}'",
                    ))
            for rid in s.get("retrievers") or []:
                if str(rid) not in retriever_id_set:
                    issues.append(_issue(
                        "STATE_UNKNOWN_RETRIEVER", "error", "state", sid, f"{spath}.retrievers",
                        f"状态 {sid} 引用了未定义的检索器 '{rid}'",
                    ))
            if stype == "tool" and not (s.get("tool_state") or []):
                issues.append(_issue(
                    "STATE_TOOL_EMPTY", "warning", "state", sid, f"{spath}.tool_state",
                    f"tool 状态 {sid} 未配置 tool_state（不会调用任何工具）",
                ))
            if stype == "fork" and not (s.get("transitions") or []):
                issues.append(_issue(
                    "STATE_FORK_NO_TRANSITIONS", "warning", "state", sid, f"{spath}.transitions",
                    f"fork 状态 {sid} 没有出边（无法路由）",
                ))
            for tidx, t in enumerate(s.get("transitions") or []):
                to = str(t.get("to") or "")
                if not to:
                    issues.append(_issue(
                        "JOURNEY_TRANSITION_EMPTY_TARGET", "error", "state", sid,
                        f"{spath}.transitions[{tidx}].to",
                        f"状态 {sid} 的转移 #{tidx} 未指定目标状态",
                    ))
                elif to not in by_id:
                    issues.append(_issue(
                        "JOURNEY_TRANSITION_TARGET_MISSING", "error", "state", sid,
                        f"{spath}.transitions[{tidx}].to",
                        f"状态 {sid} 的转移目标 '{to}' 不在 states 中",
                    ))

        # 可达性 BFS
        if entry in by_id:
            adj: dict[str, list[str]] = {
                sid: [
                    str(t.get("to"))
                    for t in (s.get("transitions") or [])
                    if str(t.get("to") or "") in by_id
                ]
                for sid, s in by_id.items()
            }
            seen = {entry}
            q: deque[str] = deque([entry])
            while q:
                cur = q.popleft()
                for nxt in adj.get(cur, []):
                    if nxt not in seen:
                        seen.add(nxt)
                        q.append(nxt)
            for sid in by_id:
                if sid not in seen:
                    issues.append(_issue(
                        "JOURNEY_UNREACHABLE_STATE", "warning", "state", sid,
                        f"{jpath}.states",
                        f"状态 '{sid}' 从 entry_node '{entry}' 不可达",
                        "补充转移连线，或删除无用状态",
                    ))

    # ---------------- 工具
    for tidx, t in enumerate(tools):
        name = str(t.get("name") or t.get("id") or f"tool#{tidx}")
        tpath = f"tools.tools[{tidx}]"
        ttype = str(t.get("type") or "builtin")
        if ttype == "builtin" and name not in BUILTIN_TOOLS:
            issues.append(_issue(
                "TOOL_BUILTIN_UNKNOWN", "warning", "tool", name, f"{tpath}.name",
                f"内置工具 '{name}' 不在 runtime 内置目录（可能拼写错误）",
                "核对内置工具名（journey_node_counter / variable_update / tavily_search / transfer_to_human / invoke_skill）",
            ))
        if ttype != "builtin" and not str(t.get("url") or "").strip():
            issues.append(_issue(
                "TOOL_REMOTE_URL_MISSING", "error", "tool", name, f"{tpath}.url",
                f"远程工具 '{name}' 缺少 url",
            ))
        if name in BUILTIN_TOOLS and t.get("config") is not None and not isinstance(t.get("config"), dict):
            issues.append(_issue(
                "TOOL_CONFIG_INVALID", "error", "tool", name, f"{tpath}.config",
                f"工具 '{name}' 的 config 必须是对象",
            ))

    # ---------------- 检索器
    bound_retrievers: set[str] = set()
    for g in guidelines + observations:
        bound_retrievers.update(str(x) for x in (g.get("retrievers") or []))
    for j in journeys:
        for s in j.get("states") or []:
            if isinstance(s, dict):
                bound_retrievers.update(str(x) for x in (s.get("retrievers") or []))
    for ridx, r in enumerate(retrievers):
        rid = str(r.get("id") or f"rtr#{ridx}")
        rpath = f"retrievers.retrievers[{ridx}]"
        if not str(r.get("endpoint") or "").strip():
            issues.append(_issue(
                "RETRIEVER_ENDPOINT_MISSING", "warning", "retriever", rid, f"{rpath}.endpoint",
                f"检索器 {rid} 未配置 endpoint",
            ))
        if not (r.get("dataset_ids") or []):
            issues.append(_issue(
                "RETRIEVER_DATASET_MISSING", "warning", "retriever", rid, f"{rpath}.dataset_ids",
                f"检索器 {rid} 未配置 dataset_ids",
            ))
        if not str(r.get("api_key") or "").strip():
            issues.append(_issue(
                "RETRIEVER_API_KEY_MISSING", "info", "retriever", rid, f"{rpath}.api_key",
                f"检索器 {rid} 未填 api_key（将回退环境变量 RAGFLOW_API_KEY）",
            ))
        if r.get("global") is True and rid in bound_retrievers:
            issues.append(_issue(
                "RETRIEVER_GLOBAL_AND_BOUND", "warning", "retriever", rid, rpath,
                f"检索器 {rid} 同时 global=true 且被指南/状态绑定：已每轮自动触发，绑定不会重复生效",
                "若只需按命中触发，将 global 设为 false",
            ))

    # ---------------- 变量
    for vidx, v in enumerate(variables):
        vid = str(v.get("id") or v.get("name") or f"var#{vidx}")
        vpath = f"variables.variables[{vidx}]"
        tool = str(v.get("tool") or "")
        if tool and tool not in known_tools:
            issues.append(_issue(
                "VARIABLE_UNKNOWN_TOOL", "error", "variable", vid, f"{vpath}.tool",
                f"变量 {vid} 绑定了未定义的工具 '{tool}'",
            ))
        if v.get("freshness_rules") and not tool:
            issues.append(_issue(
                "VARIABLE_FRESHNESS_WITHOUT_TOOL", "warning", "variable", vid, f"{vpath}.freshness_rules",
                f"变量 {vid} 配置了 freshness_rules 但未绑定 tool（过期时无法刷新）",
            ))

    # ---------------- relationship
    known_entities = guideline_id_set | observation_ids | journey_id_set | tool_names | tool_id_set | BUILTIN_TOOLS
    for ridx, r in enumerate(relationships):
        rid = str(r.get("id") or f"rel#{ridx}")
        rpath = f"relationships.relationships[{ridx}]"
        kind = str(r.get("kind") or "")
        if kind and kind not in RELATIONSHIP_KINDS:
            issues.append(_issue(
                "RELATIONSHIP_INVALID_KIND", "error", "relationship", rid, f"{rpath}.kind",
                f"关系 {rid} kind 非法：'{kind}'",
            ))
        for side in ("source", "target"):
            val = str(r.get(side) or "")
            if val and val not in known_entities:
                issues.append(_issue(
                    "RELATIONSHIP_UNKNOWN_ENTITY", "warning", "relationship", rid, f"{rpath}.{side}",
                    f"关系 {rid} 的 {side} '{val}' 不在当前定义实体中",
                ))

    summary = {
        "errors": sum(1 for i in issues if i["severity"] == "error"),
        "warnings": sum(1 for i in issues if i["severity"] == "warning"),
        "infos": sum(1 for i in issues if i["severity"] == "info"),
    }
    return {"ok": summary["errors"] == 0, "summary": summary, "issues": issues}
