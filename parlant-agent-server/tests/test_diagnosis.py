"""会话诊断验收测试（docs/specs/session-diagnosis.md）。"""

import asyncio
import copy
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException

from app.config.settings import Settings
from app.routers.diagnosis import latest_diagnosis, start_diagnosis
from app.services.diagnosis import (
    DiagnosisError,
    DiagnosisService,
    _definition_brief,
    _journey_trigger_conditions,
    _trigger_guideline_ids,
    compute_definition_hash,
    deterministic_checks,
    summarize_observations,
)


class FakeDiagnosisRepo:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self._seq = 0

    async def create(self, data: dict[str, Any]):
        self._seq += 1
        did = data.get("id") or f"diag_{self._seq}"
        row = {
            "id": did,
            "progress": {},
            "result": None,
            "error": None,
            "model": "",
            **copy.deepcopy(data),
        }
        self.rows[did] = row
        return copy.deepcopy(row)

    async def get(self, did: str):
        row = self.rows.get(did)
        return copy.deepcopy(row) if row else None

    async def latest_for_session(self, session_id: str):
        rows = [r for r in self.rows.values() if r.get("session_id") == session_id]
        if not rows:
            return None
        rows.sort(key=lambda r: r["id"])
        return copy.deepcopy(rows[-1])

    async def find_active(self, session_id: str):
        for r in self.rows.values():
            if r.get("session_id") == session_id and r.get("status") in ("pending", "running"):
                return copy.deepcopy(r)
        return None

    async def update(self, did: str, data: dict[str, Any]):
        if did not in self.rows:
            return None
        self.rows[did].update(copy.deepcopy(data))
        return copy.deepcopy(self.rows[did])

    async def fail_interrupted(self) -> int:
        n = 0
        for r in self.rows.values():
            if r.get("status") in ("pending", "running"):
                r["status"] = "failed"
                r["error"] = "服务重启中断，请重新发起诊断"
                n += 1
        return n


class FakeSessionRepo:
    def __init__(self, ledgers: dict[str, dict[str, Any]]) -> None:
        self.ledgers = ledgers

    async def get(self, session_id: str):
        row = self.ledgers.get(session_id)
        return copy.deepcopy(row) if row else None


class FakeMessageRepo:
    def __init__(self, messages: dict[str, list[dict[str, Any]]]) -> None:
        self.messages = messages

    async def list_by_session(self, session_id: str):
        return copy.deepcopy(self.messages.get(session_id, []))


class FakeAgentRepo:
    def __init__(self) -> None:
        self.versions: dict[tuple[str, str], dict[str, Any]] = {}
        self.published: dict[str, tuple[str, dict[str, Any]]] = {}

    async def get(self, agent_id: str, version: str):
        item = self.versions.get((agent_id, version))
        if not item:
            return None
        return {"agent_id": agent_id, "version": version, "definition": copy.deepcopy(item)}

    async def get_published(self, agent_id: str):
        item = self.published.get(agent_id)
        if not item:
            return None
        version, definition = item
        return {"agent_id": agent_id, "version": version, "definition": copy.deepcopy(definition)}


class FakeLangfuse:
    def __init__(self, observations: dict[str, list[dict[str, Any]]] | None = None, fail: set[str] | None = None):
        self.configured = True
        self.observations = observations or {}
        self.fail = fail or set()

    async def get_trace_observations(self, trace_id: str):
        if trace_id in self.fail:
            raise RuntimeError("langfuse down")
        return copy.deepcopy(self.observations.get(trace_id, []))


class FakeSkillService:
    def __init__(self, sop: str | None = None) -> None:
        self.sop = sop

    async def get_system_skill_text(self, name: str):
        assert name == "session_diagnosis"
        return self.sop


def _definition(desc: str = "行业分析Agent") -> dict[str, Any]:
    return {
        "agent": {"id": "a1", "name": "测试Agent", "description": desc},
        "guidelines": {
            "guidelines": [
                {"id": "gdl_1", "condition": "询问指数点位", "action": "调用工具查询", "priority": 100}
            ]
        },
    }


def _messages(trace_id: str = "tr1") -> list[dict[str, Any]]:
    return [
        {"id": 1, "role": "customer", "request_id": "req1", "content": "中证医疗指数现在多少点", "event_offset": 0, "message_id": "m1"},
        {"id": 2, "role": "agent", "request_id": "req1", "content": "当前点位 6827.54", "trace_id": trace_id, "event_offset": 1, "message_id": "m2", "sender_type": "ai"},
    ]


def _observations() -> list[dict[str, Any]]:
    return [
        {"id": "span-gm", "type": "SPAN", "name": "guideline_matcher", "output": json.dumps({"matched": [{"id": "gdl_1"}]})},
        {"id": "span-tool", "type": "TOOL", "name": "tool:invoke_skill", "output": json.dumps({"status": "ok", "output_empty": True, "output": "", "warnings": ["SKILL_EMPTY_OUTPUT"]})},
        {"id": "span-rtr", "type": "RETRIEVER", "name": "retriever:行业研报知识库", "output": json.dumps({"results": [], "note": "无命中"})},
    ]


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "mongo_uri": "mongodb://localhost:27017/parlant",
        "qdrant_url": "http://localhost:6333",
        "diagnosis_llm_model": "openai/test-diag-model",
        "diagnosis_llm_base_url": "https://diag.example.test/v1",
        "diagnosis_llm_api_key": "test-key",
        "diagnosis_timeout_seconds": 10,
        "diagnosis_max_turns": 20,
    }
    base.update(overrides)
    return Settings(**base)


def _build(
    *,
    ledger: dict[str, Any] | None = None,
    messages: list[dict[str, Any]] | None = None,
    observations: dict[str, list[dict[str, Any]]] | None = None,
    fail_traces: set[str] | None = None,
    definition: dict[str, Any] | None = None,
    settings: Settings | None = None,
    sop: str | None = None,
):
    defn = definition or _definition()
    sid = (ledger or {}).get("session_id", "s1")
    repo = FakeDiagnosisRepo()
    sessions = FakeSessionRepo({sid: ledger or {"session_id": sid, "agent_id": "a1", "agent_instance_id": "a1@draft", "agent_version": "draft", "agent_status": "draft"}})
    msg_repo = FakeMessageRepo({sid: messages if messages is not None else _messages()})
    agents = FakeAgentRepo()
    agents.versions[("a1", "draft")] = defn
    agents.versions[("a1", "1.0.3")] = defn
    agents.published["a1"] = ("1.0.3", defn)
    lf = FakeLangfuse(observations or {"tr1": _observations()}, fail_traces)
    svc = DiagnosisService(
        cast(Any, repo),
        cast(Any, sessions),
        cast(Any, msg_repo),
        cast(Any, agents),
        lf,
        settings or _settings(),
        skill_service=FakeSkillService(sop),
    )
    return svc, repo, sessions, msg_repo, agents, lf


async def _wait_done(repo: FakeDiagnosisRepo, did: str, timeout: float = 3.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        row = await repo.get(did)
        if row and row["status"] in ("completed", "failed"):
            return row
        await asyncio.sleep(0.01)
    raise AssertionError(f"诊断未在 {timeout}s 内结束：{await repo.get(did)}")


@pytest.mark.asyncio
async def test_start_creates_record_and_reuses_active__AC_DIAG_01(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, repo, _sessions, _msg, _agents, _lf = _build()
    gate = asyncio.Event()

    async def blocking_llm(_sys: str, _user: str) -> str:
        await gate.wait()
        return json.dumps({"turns": [], "summary": "ok"})

    monkeypatch.setattr(svc, "_call_llm", blocking_llm)

    res = await svc.start("s1", requested_by="u1")
    assert res["reused"] is False
    did = res["diagnosis"]["id"]
    row = await repo.get(did)
    assert row["status"] in ("pending", "running")
    assert row["agent_id"] == "a1"
    assert row["agent_status"] == "draft" and row["agent_version"] == "draft"
    assert row["definition_hash"] == compute_definition_hash(_definition())
    assert row["turn_count"] == 1 and row["message_count"] == 2
    assert row["last_message_offset"] == 1
    assert row["requested_by"] == "u1"

    # 同会话 active 状态再次发起 → 复用
    res2 = await svc.start("s1")
    assert res2["reused"] is True and res2["diagnosis"]["id"] == did
    assert len(repo.rows) == 1

    gate.set()
    done = await _wait_done(repo, did)
    assert done["status"] == "completed"

    # 会话不存在 → 404
    with pytest.raises(DiagnosisError) as exc:
        await svc.start("no_such_session")
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_version_metadata_draft_and_published__AC_DIAG_02(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_llm(_sys: str, _user: str) -> str:
        return json.dumps({"turns": [], "summary": "ok"})

    published_ledger = {
        "session_id": "s2",
        "agent_id": "a1",
        "agent_instance_id": "a1",
        "agent_version": "1.0.3",
        "agent_status": "published",
    }
    svc, repo, *_ = _build(ledger=published_ledger, messages=_messages())
    monkeypatch.setattr(svc, "_call_llm", fake_llm)
    res = await svc.start("s2")
    row = await repo.get(res["diagnosis"]["id"])
    assert row["agent_status"] == "published"
    assert row["agent_version"] == "1.0.3"
    assert row["definition_hash"] == compute_definition_hash(_definition())
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "completed"

    # 草稿实例会话（instance 带 @draft 但 ledger version 为空）也识别为 draft
    draft_ledger = {"session_id": "s3", "agent_id": "a1", "agent_instance_id": "a1@draft"}
    svc2, repo2, *_ = _build(ledger=draft_ledger, messages=[])
    monkeypatch.setattr(svc2, "_call_llm", fake_llm)
    res2 = await svc2.start("s3")
    row2 = await repo2.get(res2["diagnosis"]["id"])
    assert row2["agent_status"] == "draft" and row2["agent_version"] == "draft"
    await _wait_done(repo2, res2["diagnosis"]["id"])


@pytest.mark.asyncio
async def test_missing_diagnosis_model_marks_failed__AC_DIAG_03() -> None:
    svc, repo, *_ = _build(settings=_settings(diagnosis_llm_model="", diagnosis_llm_base_url=""))
    res = await svc.start("s1")
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "failed"
    assert "未配置诊断模型" in (done["error"] or "")
    assert done["finished_at"] is not None


@pytest.mark.asyncio
async def test_run_merges_deterministic_and_llm_issues__AC_DIAG_04(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, repo, *_ = _build(sop="SYSTEM SOP 指令")
    captured: dict[str, str] = {}

    async def fake_llm(system_prompt: str, user_prompt: str) -> str:
        captured["system"] = system_prompt
        captured["user"] = user_prompt
        return json.dumps(
            {
                "turns": [
                    {
                        "turn_index": 1,
                        "verdict": "issue",
                        "issues": [
                            {
                                "type": "LLM_HALLUCINATION",
                                "severity": "error",
                                "title": "编造了未在证据中的点位",
                                "detail": "工具返回空结果但回复给出具体数字",
                                "evidence": ["span:span-tool"],
                                "suggestion": "无工具数据时如实说明",
                            }
                        ],
                    }
                ],
                "summary": "第 1 轮工具空结果但回复给出了数值",
            }
        )

    monkeypatch.setattr(svc, "_call_llm", fake_llm)
    res = await svc.start("s1")
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "completed", done
    result = done["result"]
    assert result["summary"] == "第 1 轮工具空结果但回复给出了数值"
    assert result["sop_source"] == "system-skill:session_diagnosis"
    assert captured["system"].startswith("SYSTEM SOP 指令")
    assert "引擎约定与证据约束" in captured["system"]
    payload = json.loads(captured["user"])
    assert payload["agent_definition"]["agent"]["id"] == "a1"
    assert payload["turns"][0]["turn_index"] == 1
    turn = result["turns"][0]
    types = {i["type"] for i in turn["issues"]}
    assert {"TOOL_EMPTY", "RETRIEVER_EMPTY", "LLM_HALLUCINATION"} <= types
    assert turn["verdict"] == "issue"
    assert result["overall"]["verdict"] == "issue"
    assert result["overall"]["issue_count"] == len(turn["issues"])
    assert turn["issues"][-1]["evidence"] == ["span:span-tool"]


def test_deterministic_checks_and_trace_degraded__AC_DIAG_05() -> None:
    round_info = {
        "turn_index": 1,
        "request_id": "req1",
        "trace_id": "tr1",
        "user_message": "问题",
        "assistant_messages": [{"message_id": "m2", "content": "回答"}],
    }
    observations = [
        {"id": "t1", "type": "TOOL", "name": "tool:invoke_skill", "output": json.dumps({"status": "failed", "error_code": "SKILL_TIMEOUT", "error": "超时"})},
        {"id": "t2", "type": "TOOL", "name": "tool:tavily_search", "output": json.dumps({"status": "ok", "output_empty": True, "output": ""})},
        {"id": "r1", "type": "RETRIEVER", "name": "retriever:kb", "output": json.dumps({"results": [], "note": "无命中"})},
        {"id": "g1", "type": "GENERATION", "name": "gen_ai.chat", "input": "x" * 60001},
        {"id": "gm", "type": "SPAN", "name": "guideline_matcher", "output": json.dumps({"matched": []})},
    ]
    issues = deterministic_checks(round_info, observations, _definition())
    codes = {i["type"] for i in issues}
    for code in ("TOOL_ERROR", "TOOL_EMPTY", "RETRIEVER_EMPTY", "PROMPT_OVERFLOW", "GUIDELINE_MISSED"):
        assert code in codes, code
    for i in issues:
        assert i["evidence"] and i["title"] and i["severity"] in ("error", "warning", "info")

    # 空回复
    empty_issues = deterministic_checks(
        {**round_info, "assistant_messages": [{"content": "   "}]}, [], _definition()
    )
    assert {i["type"] for i in empty_issues} == {"EMPTY_REPLY"}


@pytest.mark.asyncio
async def test_trace_degraded_still_completes__AC_DIAG_05(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, repo, *_ = _build(fail_traces={"tr1"})

    async def fake_llm(_sys: str, _user: str) -> str:
        return json.dumps({"turns": [{"turn_index": 1, "verdict": "ok", "issues": []}], "summary": "降级完成"})

    monkeypatch.setattr(svc, "_call_llm", fake_llm)
    res = await svc.start("s1")
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "completed"
    assert done["result"]["summary"] == "降级完成"


def test_judge_json_parsing_and_failure__AC_DIAG_06(monkeypatch: pytest.MonkeyPatch) -> None:
    fenced = '```json\n{"turns": [], "summary": "ok"}\n```'
    assert DiagnosisService._parse_judge_json(fenced) == {"turns": [], "summary": "ok"}
    wrapped = '以下是结果：\n{"turns": [], "summary": "ok"} 结束'
    assert DiagnosisService._parse_judge_json(wrapped)["summary"] == "ok"
    with pytest.raises(DiagnosisError) as exc:
        DiagnosisService._parse_judge_json("not a json at all")
    assert exc.value.status_code == 502


@pytest.mark.asyncio
async def test_bad_judge_json_marks_failed__AC_DIAG_06(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, repo, *_ = _build()

    async def bad_llm(_sys: str, _user: str) -> str:
        return "not json"

    monkeypatch.setattr(svc, "_call_llm", bad_llm)
    res = await svc.start("s1")
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "failed"
    assert "JSON" in (done["error"] or "")


@pytest.mark.asyncio
async def test_latest_reports_version_and_new_message_freshness__AC_DIAG_07(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, repo, _sessions, msg_repo, agents, _lf = _build()

    async def fake_llm(_sys: str, _user: str) -> str:
        return json.dumps({"turns": [], "summary": "ok"})

    monkeypatch.setattr(svc, "_call_llm", fake_llm)
    res = await svc.start("s1")
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "completed"

    latest = await svc.latest("s1")
    assert latest is not None
    assert latest["is_draft"] is True
    assert latest["is_current_version"] is True
    assert latest["has_new_messages"] is False

    # 草稿定义更新 → is_current_version false
    agents.versions[("a1", "draft")] = _definition("草稿已变更")
    latest2 = await svc.latest("s1")
    assert latest2["is_current_version"] is False
    assert latest2["current_definition_hash"] != latest2["definition_hash"]

    # 新增消息 → has_new_messages true
    msg_repo.messages["s1"].append(
        {"id": 3, "role": "customer", "request_id": "req2", "content": "新的问题", "event_offset": 2, "message_id": "m3"}
    )
    latest3 = await svc.latest("s1")
    assert latest3["has_new_messages"] is True
    assert latest3["current_message_count"] == 3

    # 正式版本会话：当前已发布版本变化 → is_current_version false
    pub_ledger = {"session_id": "s2", "agent_id": "a1", "agent_instance_id": "a1", "agent_version": "1.0.3", "agent_status": "published"}
    svc2, repo2, _s2, _m2, agents2, _lf2 = _build(ledger=pub_ledger, messages=_messages())
    monkeypatch.setattr(svc2, "_call_llm", fake_llm)
    res2 = await svc2.start("s2")
    await _wait_done(repo2, res2["diagnosis"]["id"])
    latest_pub = await svc2.latest("s2")
    assert latest_pub["is_draft"] is False and latest_pub["is_current_version"] is True
    agents2.published["a1"] = ("1.0.4", _definition("新版"))
    latest_pub2 = await svc2.latest("s2")
    assert latest_pub2["is_current_version"] is False


@pytest.mark.asyncio
async def test_diagnosis_router_status_and_latest__AC_DIAG_08() -> None:
    class FakeSvc:
        def __init__(self) -> None:
            self.started: list[tuple[str, str | None]] = []

        async def start(self, session_id: str, requested_by: str | None = None):
            self.started.append((session_id, requested_by))
            if session_id == "missing":
                raise DiagnosisError(404, "会话不存在")
            return {"diagnosis": {"id": "diag_1", "session_id": session_id, "status": "pending"}, "reused": False}

        async def latest(self, session_id: str):
            return {"id": "diag_1", "session_id": session_id, "status": "completed"} if session_id == "s1" else None

    svc = FakeSvc()
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(diagnosis_service=svc)))
    ctx = SimpleNamespace(user_id="u1")

    res = await start_diagnosis("s1", req, ctx)  # type: ignore[arg-type]
    assert res["reused"] is False and res["diagnosis"]["status"] == "pending"
    assert svc.started == [("s1", "u1")]

    latest = await latest_diagnosis("s1", req, ctx)  # type: ignore[arg-type]
    assert latest == {"diagnosis": {"id": "diag_1", "session_id": "s1", "status": "completed"}}
    latest_none = await latest_diagnosis("s_none", req, ctx)  # type: ignore[arg-type]
    assert latest_none == {"diagnosis": None}

    with pytest.raises(HTTPException) as exc:
        await start_diagnosis("missing", req, ctx)  # type: ignore[arg-type]
    assert exc.value.status_code == 404


def test_summarize_observations_preserves_multi_items__AC_DIAG_10() -> None:
    tavily_results = [
        {"title": f"标题{i}", "url": f"https://example.test/{i}", "content": "x" * 300}
        for i in range(4)
    ]
    # 关键证据放在第 5 条（旧实现前 1200 字符会被截掉）
    tavily_results.append(
        {
            "title": "北京证券交易所修订发布交易规则",
            "url": "https://www.bse.cn/important_news/200028215.html",
            "content": "2026年4月24日，北交所修订发布《北京证券交易所交易规则》",
        }
    )
    tavily_out = json.dumps({"results": tavily_results}, ensure_ascii=False)
    assert len(tavily_out) > 1500  # 旧实现前 1200 字符会丢失第 2 条关键证据

    nested_skill_out = json.dumps(
        {
            "status": "ok",
            "skill": "eastmoney_financial_search",
            "exit_code": 0,
            "output": json.dumps(
                {
                    "data": {
                        "llmSearchResponse": {
                            "data": [
                                {"title": "无关", "content": "x" * 2000, "date": "2026-01-01"},
                                {
                                    "title": "北京证券交易所修订发布交易规则",
                                    "content": "2026年4月24日修订发布",
                                    "date": "2026-04-24",
                                    "source": "北京证券交易所",
                                },
                            ]
                        }
                    }
                },
                ensure_ascii=False,
            ),
        },
        ensure_ascii=False,
    )
    many_items = json.dumps(
        {"results": [{"title": f"t{i}", "content": "c"} for i in range(20)]},
        ensure_ascii=False,
    )
    observations = [
        {"id": "t1", "type": "TOOL", "name": "tool:tavily_search", "output": tavily_out},
        {"id": "t2", "type": "TOOL", "name": "tool:invoke_skill", "output": nested_skill_out},
        {"id": "t3", "type": "TOOL", "name": "tool:many", "output": many_items},
        {
            "id": "r1",
            "type": "RETRIEVER",
            "name": "retriever:行业研报知识库",
            "output": json.dumps(
                {"results": [{"content": "研报片段内容", "source": "doc.pdf", "score": 0.88}]},
                ensure_ascii=False,
            ),
        },
    ]
    summary = summarize_observations(observations)
    text = json.dumps(summary, ensure_ascii=False)
    assert "2026年4月24日" in text
    assert "2026-04-24" in text

    tavily_summary = summary["tools"][0]["output"]
    assert tavily_summary["item_count"] == 5
    assert len(tavily_summary["items"]) == 5
    assert not tavily_summary["truncated"]

    many_summary = summary["tools"][2]["output"]
    assert many_summary["item_count"] == 20
    assert len(many_summary["items"]) == 10
    assert many_summary["truncated"] is True

    retriever = summary["retrievers"][0]
    assert retriever["hit_count"] == 1
    assert retriever["results"][0]["content"] == "研报片段内容"


@pytest.mark.asyncio
async def test_definition_triggers_tool_fields_and_false_positive_filters__AC_DIAG_11(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defn = {
        "agent": {"id": "a1", "name": "测试Agent", "description": "desc"},
        "guidelines": {
            "guidelines": [
                {"id": "gdl_1", "condition": "询问产品", "action": "推荐产品", "priority": 100}
            ]
        },
        "journeys": {
            "journeys": [
                {
                    "id": "jny_1",
                    "title": "流程",
                    "triggers": ["客户请求投资建议、理财咨询、产品推荐或资产配置建议"],
                    "priority": 100,
                    "composition_mode": "fluid",
                    "entry_node": "sta_1",
                    "states": [
                        {"id": "sta_1", "title": "入口", "type": "chat", "transitions": []}
                    ],
                }
            ]
        },
        "tools": {"tools": [{"id": "get_products", "name": "get_products", "description": "产品"}]},
    }
    obs = [
        {
            "id": "gm",
            "type": "SPAN",
            "name": "guideline_matcher",
            "output": json.dumps(
                {
                    "matched": [
                        {
                            "id": "Y9brdM6Iqf",
                            "condition": "客户请求投资建议、理财咨询、产品推荐或资产配置建议",
                            "action": "",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
        },
        {
            "id": "tp",
            "type": "TOOL",
            "name": "tool:get_products",
            "output": json.dumps(
                {
                    "status": 200,
                    "data": {
                        "risk_level": "C3",
                        "count": 1,
                        "products": [
                            {
                                "id": "p_005",
                                "name": "混合型基金（平衡）",
                                "risk_level": "C3",
                                "type": "混合型基金",
                                "expected_return": "5.2%",
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            ),
        },
        {"id": "gen", "type": "GENERATION", "name": "gen_ai.chat", "input": "x" * 41155},
    ]

    # 工具列表项保留通用标量字段（id/risk_level/expected_return 等），不再只见 name
    summary = summarize_observations(obs)
    items = summary["tools"][0]["output"]["items"]
    assert items == [
        {
            "name": "混合型基金（平衡）",
            "id": "p_005",
            "risk_level": "C3",
            "type": "混合型基金",
            "expected_return": "5.2%",
        }
    ]
    # 命中指南详情 + 旅程 triggers 可识别 SDK 生成的触发器指南
    assert summary["matched_guideline_details"][0]["condition"] == "客户请求投资建议、理财咨询、产品推荐或资产配置建议"
    assert _trigger_guideline_ids(
        summary, _journey_trigger_conditions(defn)
    ) == ["Y9brdM6Iqf"]
    brief = _definition_brief(defn)
    assert brief["journeys"][0]["triggers"] == ["客户请求投资建议、理财咨询、产品推荐或资产配置建议"]
    assert brief["engine_notes"]

    captured: dict[str, str] = {}

    async def fake_llm(system_prompt: str, user_prompt: str) -> str:
        captured["system"] = system_prompt
        captured["user"] = user_prompt
        return json.dumps(
            {
                "turns": [
                    {
                        "turn_index": 1,
                        "verdict": "issue",
                        "issues": [
                            {
                                "type": "OTHER",
                                "severity": "info",
                                "title": "命中指南 Y9brdM6Iqf 未出现在被测 Agent 定义摘要中",
                                "detail": "Y9brdM6Iqf 无法核验",
                                "evidence": ["turn:1/evidence.matched_guidelines"],
                            },
                            {
                                "type": "PROMPT_OVERFLOW",
                                "severity": "info",
                                "title": "prompt 膨胀",
                                "detail": "41155 字符存在膨胀风险",
                                "evidence": ["turn:1/evidence.prompt_max_chars=41155"],
                            },
                            {
                                "type": "LLM_INSTRUCTION_VIOLATION",
                                "severity": "warning",
                                "title": "真实问题",
                                "detail": "回复违反命中指南要求",
                                "evidence": ["turn:1"],
                            },
                            {
                                "type": "OTHER",
                                "severity": "info",
                                "title": "命中指南 ZZZunknown 未出现在定义中",
                                "detail": "未知指南 ZZZunknown 无法核验",
                                "evidence": ["turn:1"],
                            },
                        ],
                    }
                ],
                "summary": "测试",
            },
            ensure_ascii=False,
        )

    expected_user_prompt = ""

    async def _capture(system_prompt: str, user_prompt: str) -> str:
        nonlocal expected_user_prompt
        expected_user_prompt = user_prompt
        return await fake_llm(system_prompt, user_prompt)

    svc, repo, *_ = _build(definition=defn, observations={"tr1": obs})
    monkeypatch.setattr(svc, "_call_llm", _capture)
    res = await svc.start("s1")
    done = await _wait_done(repo, res["diagnosis"]["id"])
    assert done["status"] == "completed", done
    result = done["result"]
    issues = result["turns"][0]["issues"]
    titles = [i["title"] for i in issues]
    # 触发器指南误报被过滤；真实问题与真正未知指南保留；未超阈值 PROMPT_OVERFLOW 被过滤
    assert not any("Y9brdM6Iqf" in t for t in titles)
    assert "真实问题" in titles
    assert any("ZZZunknown" in t for t in titles)
    assert not any(i["type"] == "PROMPT_OVERFLOW" for i in issues)

    assert "引擎约定与证据约束" in captured["system"]
    payload = json.loads(expected_user_prompt)
    assert payload["agent_definition"]["journeys"][0]["triggers"] == [
        "客户请求投资建议、理财咨询、产品推荐或资产配置建议"
    ]
    ev = payload["turns"][0]["evidence"]
    assert ev["journey_trigger_guidelines"] == ["Y9brdM6Iqf"]
    assert ev["matched_guideline_details"][0]["condition"] == "客户请求投资建议、理财咨询、产品推荐或资产配置建议"
