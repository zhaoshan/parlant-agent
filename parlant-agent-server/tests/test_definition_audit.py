"""Agent 定义静态审计验收测试（docs/specs/definition-static-audit.md）。"""

import copy
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.routers.agents import AgentAuditBody, audit_agent
from app.services.definition_audit import audit_definition


def _clean_definition() -> dict[str, Any]:
    return {
        "agent": {"id": "a1", "name": "测试Agent", "description": "d"},
        "guidelines": {
            "guidelines": [
                {
                    "id": "gdl_1",
                    "condition": "客户询问行业数据",
                    "action": "调用工具查询并回答",
                    "tools": ["tavily_search"],
                    "retrievers": ["rtr_1"],
                    "canned_responses": ["c1"],
                    "journey_ids": ["j1"],
                    "priority": 100,
                }
            ]
        },
        "observations": {
            "observations": [
                {"id": "obs_1", "condition": "客户提到高风险偏好", "description": "风险偏好高"}
            ]
        },
        "journeys": {
            "journeys": [
                {
                    "id": "j1",
                    "title": "流程",
                    "entry_node": "s1",
                    "states": [
                        {
                            "id": "s1",
                            "type": "chat",
                            "title": "入口",
                            "transitions": [{"condition": "下一步", "to": "s2"}],
                        },
                        {"id": "s2", "type": "chat", "title": "结束", "transitions": []},
                    ],
                }
            ]
        },
        "tools": {
            "tools": [
                {
                    "id": "tavily_search",
                    "name": "tavily_search",
                    "type": "builtin",
                    "source": "builtin",
                }
            ]
        },
        "retrievers": {
            "retrievers": [
                {
                    "id": "rtr_1",
                    "title": "知识库",
                    "endpoint": "https://rag.example.com/api/v1",
                    "api_key": "ragflow-test-key",
                    "dataset_ids": ["ds_1"],
                    "global": False,
                    "status": "active",
                }
            ]
        },
        "variables": {
            "variables": [
                {
                    "id": "var_1",
                    "name": "industry",
                    "type": "string",
                    "tool": "tavily_search",
                }
            ]
        },
        "glossary": {"glossary": [{"name": "指数", "description": "d"}]},
        "canned_responses": {"responses": [{"id": "c1", "template": "固定话术"}]},
        "relationships": {
            "relationships": [
                {"id": "rel_1", "source": "gdl_1", "target": "j1", "kind": "priority"},
                {"id": "rel_2", "source": "gdl_1", "target": "obs_1", "kind": "dependency"},
                {"id": "rel_3", "source": "obs_1", "target": "gdl_1", "kind": "entailment"},
            ]
        },
    }


def _codes(result: dict[str, Any]) -> set[str]:
    return {i["code"] for i in result["issues"]}


def test_clean_definition_passes__AC_AUDIT_01() -> None:
    res = audit_definition(_clean_definition())
    assert res["ok"] is True
    assert res["summary"] == {"errors": 0, "warnings": 0, "infos": 0}
    assert res["issues"] == []


def test_duplicates_and_unknown_references__AC_AUDIT_02() -> None:
    d = _clean_definition()
    d["guidelines"]["guidelines"].append(copy.deepcopy(d["guidelines"]["guidelines"][0]))
    d["guidelines"]["guidelines"][0]["tools"] = ["no_such_tool"]
    d["guidelines"]["guidelines"][0]["retrievers"] = ["no_such_retriever"]
    d["guidelines"]["guidelines"][0]["journey_ids"] = ["no_such_journey"]
    d["guidelines"]["guidelines"][0]["canned_responses"] = ["no_such_canned"]
    d["journeys"]["journeys"][0]["states"][1]["id"] = "s2"
    d["journeys"]["journeys"][0]["states"].append({"id": "s2", "type": "chat", "transitions": []})
    d["tools"]["tools"].append({"id": "t2", "name": "tavily_search", "type": "builtin"})
    d["retrievers"]["retrievers"].append(copy.deepcopy(d["retrievers"]["retrievers"][0]))
    d["variables"]["variables"].append({"id": "var_2", "name": "industry", "type": "string"})
    d["canned_responses"]["responses"].append({"id": "c1", "template": "x"})
    d["glossary"]["glossary"].append({"name": "指数", "description": "dup"})

    res = audit_definition(d)
    codes = _codes(res)
    assert res["ok"] is False
    for code in (
        "GUIDELINE_DUPLICATE_ID",
        "STATE_DUPLICATE_ID",
        "TOOL_DUPLICATE_NAME",
        "RETRIEVER_DUPLICATE_ID",
        "VARIABLE_DUPLICATE_NAME",
        "CANNED_DUPLICATE_ID",
        "GLOSSARY_DUPLICATE_NAME",
        "GUIDELINE_UNKNOWN_TOOL",
        "GUIDELINE_UNKNOWN_RETRIEVER",
        "GUIDELINE_UNKNOWN_JOURNEY",
        "GUIDELINE_UNKNOWN_CANNED_RESPONSE",
    ):
        assert code in codes, code
    for issue in res["issues"]:
        assert {"code", "severity", "path", "message"} <= set(issue)
        assert issue["severity"] in {"error", "warning", "info"}


def test_journey_structure_checks__AC_AUDIT_03() -> None:
    d = _clean_definition()
    j = d["journeys"]["journeys"][0]
    j["entry_node"] = "s_missing"
    j["states"] = [
        {"id": "s1", "type": "fork", "transitions": []},  # fork 无出边
        {"id": "s2", "type": "tool", "tool_state": [], "transitions": [{"to": "ghost"}]},
        {"id": "s3", "type": "chat", "tool_state": ["bad_tool"], "retrievers": ["bad_rtr"], "transitions": []},
    ]
    res = audit_definition(d)
    codes = _codes(res)
    assert "JOURNEY_ENTRY_NOT_FOUND" in codes
    assert "STATE_FORK_NO_TRANSITIONS" in codes
    assert "STATE_TOOL_EMPTY" in codes
    assert "JOURNEY_TRANSITION_TARGET_MISSING" in codes
    assert "STATE_UNKNOWN_TOOL" in codes
    assert "STATE_UNKNOWN_RETRIEVER" in codes

    # 不可达状态（entry 存在时）
    d2 = _clean_definition()
    d2["journeys"]["journeys"][0]["entry_node"] = "s1"
    d2["journeys"]["journeys"][0]["states"][0]["transitions"] = [{"to": "s2"}]
    d2["journeys"]["journeys"][0]["states"].append({"id": "s_orphan", "type": "chat", "transitions": []})
    res2 = audit_definition(d2)
    orphan = [i for i in res2["issues"] if i["code"] == "JOURNEY_UNREACHABLE_STATE"]
    assert len(orphan) == 1 and orphan[0]["severity"] == "warning"


def test_guideline_retriever_variable_relationship_checks__AC_AUDIT_04() -> None:
    d = _clean_definition()
    g1 = d["guidelines"]["guidelines"][0]
    g1["action"] = ""
    d["guidelines"]["guidelines"].append(
        {
            "id": "gdl_2",
            "condition": "客户询问行业数据",
            "action": "另一个动作",
            "tools": [],
        }
    )
    d["guidelines"]["guidelines"].append(
        {
            "id": "gdl_3",
            "condition": "",
            "action": "空条件动作",
            "tools": [],
        }
    )
    r = d["retrievers"]["retrievers"][0]
    r["endpoint"] = ""
    r["dataset_ids"] = []
    r["api_key"] = ""
    r["global"] = True  # 又被 gdl_1 绑定
    d["variables"]["variables"][0]["tool"] = "unknown_tool"
    d["variables"]["variables"].append(
        {"id": "var_2", "name": "fresh", "type": "string", "freshness_rules": "1h"}
    )
    # 引用存在的 observation（obs_*）是合法关系实体，不应报 UNKNOWN_ENTITY
    d["relationships"]["relationships"].append(
        {"id": "rel_obs", "source": "gdl_1", "target": "obs_1", "kind": "priority"}
    )
    d["relationships"]["relationships"].append(
        {"id": "rel_bad", "source": "ghost", "target": "gdl_1", "kind": "unknown_kind"}
    )
    res = audit_definition(d)
    unknown = [
        i for i in res["issues"]
        if i["code"] == "RELATIONSHIP_UNKNOWN_ENTITY" and i["entity_id"] == "rel_bad"
    ]
    assert len(unknown) == 1  # 只有 ghost 报未知；obs_1 合法
    codes = _codes(res)
    for code in (
        "GUIDELINE_EMPTY_CONDITION",
        "GUIDELINE_EMPTY_ACTION",
        "GUIDELINE_CONDITION_DUPLICATE",
        "RETRIEVER_ENDPOINT_MISSING",
        "RETRIEVER_DATASET_MISSING",
        "RETRIEVER_API_KEY_MISSING",
        "RETRIEVER_GLOBAL_AND_BOUND",
        "VARIABLE_UNKNOWN_TOOL",
        "VARIABLE_FRESHNESS_WITHOUT_TOOL",
        "RELATIONSHIP_INVALID_KIND",
        "RELATIONSHIP_UNKNOWN_ENTITY",
    ):
        assert code in codes, code


@pytest.mark.asyncio
async def test_audit_endpoint_uses_body_or_stored_definition__AC_AUDIT_05() -> None:
    clean = _clean_definition()

    class FakeSvc:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        async def get(self, agent_id: str, version: str | None = None):
            self.calls.append((agent_id, version))
            if agent_id == "missing":
                return None
            if agent_id == "draft_only" and version == "draft":
                return {"definition": clean}
            if agent_id == "pub_only" and version is None:
                return {"definition": clean}
            if agent_id == "both" and version == "draft":
                return {"definition": {**clean, "guidelines": {"guidelines": []}}}
            return None

    class FakeReq:
        def __init__(self) -> None:
            self.app = SimpleNamespace(state=SimpleNamespace(agent_service=FakeSvc()))

    req = FakeReq()

    # 1) 传入 definition：直接审计该定义（不读取存储）
    bad = _clean_definition()
    bad["guidelines"]["guidelines"][0]["tools"] = ["no_such_tool"]
    res = await audit_agent("any", req, AgentAuditBody(definition=bad), ctx=None)  # type: ignore[arg-type]
    assert res["ok"] is False and "GUIDELINE_UNKNOWN_TOOL" in _codes(res)
    assert req.app.state.agent_service.calls == []

    # 2) 未传 definition：优先读草稿
    res2 = await audit_agent("draft_only", req, None, ctx=None)  # type: ignore[arg-type]
    assert res2["ok"] is True
    assert ("draft_only", "draft") in req.app.state.agent_service.calls

    # 3) 草稿不存在时回落到已发布（get 缺省版本）
    res3 = await audit_agent("pub_only", req, None, ctx=None)  # type: ignore[arg-type]
    assert res3["ok"] is True

    # 4) 不存在的 agent → 404
    with pytest.raises(HTTPException) as exc:
        await audit_agent("missing", req, None, ctx=None)  # type: ignore[arg-type]
    assert exc.value.status_code == 404


def test_relationship_accepts_remote_tool_id__AC_MPOD_09() -> None:
    d = _clean_definition()
    d["tools"]["tools"].append(
        {
            "id": "tool_lookup",
            "name": "customer_lookup",
            "type": "http",
            "source": "remote",
            "method": "GET",
            "url": "http://127.0.0.1:8300/customer/{customer_id}",
        }
    )
    # canonical 工具引用（ToolDef.id）不应被审计误报为未知实体
    d["relationships"]["relationships"].append(
        {"id": "rel_tool", "source": "gdl_1", "target": "tool_lookup", "kind": "reevaluation"}
    )
    res = audit_definition(d)
    assert not any(
        i["code"] == "RELATIONSHIP_UNKNOWN_ENTITY" and i["entity_id"] == "rel_tool"
        for i in res["issues"]
    )
