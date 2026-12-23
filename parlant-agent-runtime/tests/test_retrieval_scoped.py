"""检索器作用域触发验收测试（规格：docs/specs/retriever-scoped-triggering.md）。"""

from types import SimpleNamespace
from typing import Any

from app.extensions import retrieval
from app.models.definition import parse_definition


class _Guideline:
    def __init__(self, gid: str, metadata: dict[str, Any] | None = None) -> None:
        self.id = gid
        self.metadata = metadata or {}


class _Match:
    """最小 GuidelineMatch fake（可哈希，供 tool_enabled_guideline_matches 作 key）。"""

    def __init__(self, gid: str, metadata: dict[str, Any] | None = None) -> None:
        self.guideline = _Guideline(gid, metadata)


def _retriever(
    rid: str,
    *,
    is_global: bool = False,
    status: str = "active",
    endpoint: str = "https://rag.example.com/api/v1",
    api_key: str = "ragflow-test-key",
    dataset_ids: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": rid,
        "type": "ragflow_http",
        "title": rid,
        "endpoint": endpoint,
        "api_key": api_key,
        "dataset_ids": dataset_ids if dataset_ids is not None else ["ds_1"],
        "global": is_global,
        "status": status,
    }


def _guideline(gid: str, retrievers: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": gid,
        "condition": "c",
        "action": "a",
        "retrievers": retrievers or [],
    }


def _defn(
    *,
    guidelines: list[dict[str, Any]] | None = None,
    observations: list[dict[str, Any]] | None = None,
    journeys: list[dict[str, Any]] | None = None,
    retrievers: list[dict[str, Any]] | None = None,
) -> Any:
    return parse_definition(
        {
            "agent": {"id": "a1", "name": "A"},
            "guidelines": {"guidelines": guidelines or []},
            "observations": {"observations": observations or []},
            "journeys": {"journeys": journeys or []},
            "retrievers": {"retrievers": retrievers or []},
        }
    )


def _install(monkeypatch: Any, definition: Any) -> None:
    class _Registry:
        def definition(self, agent_id: str) -> Any:
            return definition

    monkeypatch.setattr(retrieval, "get_runtime", lambda: SimpleNamespace(registry=_Registry()))


def _ctx(
    *,
    ordinary: list[_Match] | None = None,
    tool_enabled: list[_Match] | None = None,
    message: str | None = "查询行业数据",
    message_present: bool = True,
) -> Any:
    state = SimpleNamespace(
        ordinary_guideline_matches=list(ordinary or []),
        tool_enabled_guideline_matches={m: [] for m in (tool_enabled or [])},
    )
    last = SimpleNamespace(content=message) if message_present else None
    interaction = SimpleNamespace(last_customer_message=last)
    return SimpleNamespace(
        agent=SimpleNamespace(id="a1@draft"), state=state, interaction=interaction
    )


def test_active_global_retrievers_filters_unconfigured__AC_RETR_01(monkeypatch: Any) -> None:
    monkeypatch.delenv("RAGFLOW_API_KEY", raising=False)
    defn = _defn(
        retrievers=[
            _retriever("rtr_ok", is_global=True),
            _retriever("rtr_disabled", is_global=True, status="disabled"),
            _retriever("rtr_no_endpoint", is_global=True, endpoint=""),
            _retriever("rtr_no_dataset", is_global=True, dataset_ids=[]),
            _retriever("rtr_no_key", is_global=True, api_key=""),
            _retriever("rtr_scoped", is_global=False),
        ]
    )
    _install(monkeypatch, defn)
    ids = [r.id for r in retrieval._active_global_retrievers("a1@draft")]
    assert ids == ["rtr_ok"]


def test_guideline_scoped_trigger_and_suffix_norm__AC_RETR_02(monkeypatch: Any) -> None:
    defn = _defn(
        guidelines=[
            _guideline("gdl_a", ["rtr_g"]),
            _guideline("gdl_b", ["rtr_o"]),
            _guideline("gdl_c", ["rtr_none"]),
        ],
        observations=[{"id": "obs_a", "condition": "c", "retrievers": ["rtr_obs"]}],
        retrievers=[
            _retriever("rtr_g"),
            _retriever("rtr_o"),
            _retriever("rtr_obs"),
        ],
    )
    _install(monkeypatch, defn)

    # 命中指南带 @draft 后缀，需剥后缀匹配定义层 id
    res = retrieval._scoped_retrievers(
        _ctx(ordinary=[_Match("gdl_a@draft"), _Match("obs_a")])
    )
    assert [(r.id, trig) for r, trig in res] == [
        ("rtr_g", "guideline:gdl_a"),
        ("rtr_obs", "guideline:obs_a"),
    ]

    # tool_enabled_guideline_matches 中的命中同样生效
    res2 = retrieval._scoped_retrievers(_ctx(tool_enabled=[_Match("gdl_b@1.0.3")]))
    assert [(r.id, trig) for r, trig in res2] == [("rtr_o", "guideline:gdl_b")]


def test_journey_state_scoped_trigger__AC_RETR_03(monkeypatch: Any) -> None:
    defn = _defn(
        journeys=[
            {
                "id": "jny_1",
                "entry_node": "sta_1",
                "states": [
                    {
                        "id": "sta_1",
                        "type": "chat",
                        "chat_state": "hi",
                        "retrievers": ["rtr_s"],
                        "transitions": [],
                    }
                ],
            }
        ],
        retrievers=[_retriever("rtr_s")],
    )
    _install(monkeypatch, defn)

    # 带 edge id 的节点指南 id
    m1 = _Match(
        "journey_node:sta_1@draft:e1",
        {"journey_node": {"journey_id": "jny_1@draft"}},
    )
    res = retrieval._scoped_retrievers(_ctx(tool_enabled=[m1]))
    assert [(r.id, trig) for r, trig in res] == [("rtr_s", "journey_state:sta_1")]

    # 不带 edge id 的节点指南 id
    m2 = _Match("journey_node:sta_1", {"journey_node": {"journey_id": "jny_1"}})
    res2 = retrieval._scoped_retrievers(_ctx(ordinary=[m2]))
    assert [(r.id, trig) for r, trig in res2] == [("rtr_s", "journey_state:sta_1")]


def test_scoped_dedupes_same_retriever__AC_RETR_04(monkeypatch: Any) -> None:
    defn = _defn(
        guidelines=[_guideline("gdl_a", ["rtr_x"]), _guideline("gdl_b", ["rtr_x"])],
        journeys=[
            {
                "id": "jny_1",
                "entry_node": "sta_1",
                "states": [
                    {
                        "id": "sta_1",
                        "type": "chat",
                        "chat_state": "hi",
                        "retrievers": ["rtr_x"],
                        "transitions": [],
                    }
                ],
            }
        ],
        retrievers=[_retriever("rtr_x")],
    )
    _install(monkeypatch, defn)
    m_state = _Match("journey_node:sta_1", {"journey_node": {"journey_id": "jny_1"}})
    res = retrieval._scoped_retrievers(
        _ctx(ordinary=[_Match("gdl_a@draft"), _Match("gdl_b@draft")], tool_enabled=[m_state])
    )
    assert len(res) == 1
    assert res[0][0].id == "rtr_x"
    assert res[0][1] == "guideline:gdl_a"  # 保留首个命中的 trigger


def test_global_retriever_excluded_from_scoped__AC_RETR_05(monkeypatch: Any) -> None:
    defn = _defn(
        guidelines=[_guideline("gdl_a", ["rtr_global", "rtr_scoped"])],
        retrievers=[_retriever("rtr_global", is_global=True), _retriever("rtr_scoped")],
    )
    _install(monkeypatch, defn)
    ctx = _ctx(ordinary=[_Match("gdl_a")])
    assert [r.id for r in retrieval._active_global_retrievers("a1@draft")] == ["rtr_global"]
    res = retrieval._scoped_retrievers(ctx)
    assert [(r.id, trig) for r, trig in res] == [("rtr_scoped", "guideline:gdl_a")]


def test_scoped_no_definition_or_invalid_bindings__AC_RETR_06(monkeypatch: Any) -> None:
    monkeypatch.delenv("RAGFLOW_API_KEY", raising=False)
    # 定义不存在
    _install(monkeypatch, None)
    assert retrieval._scoped_retrievers(_ctx(ordinary=[_Match("gdl_a")])) == []

    # 没有任何绑定
    _install(monkeypatch, _defn(guidelines=[_guideline("gdl_a")], retrievers=[_retriever("rtr_x")]))
    assert retrieval._scoped_retrievers(_ctx(ordinary=[_Match("gdl_a")])) == []

    # 绑定未知 id / 停用 / 配置不全 → 全部忽略
    defn = _defn(
        guidelines=[_guideline("gdl_a", ["rtr_missing", "rtr_off", "rtr_bad"])],
        retrievers=[
            _retriever("rtr_off", status="disabled"),
            _retriever("rtr_bad", api_key=""),
        ],
    )
    _install(monkeypatch, defn)
    assert retrieval._scoped_retrievers(_ctx(ordinary=[_Match("gdl_a")])) == []

    # 畸形 journey_node 指南 id 不抛异常
    bad_node = _Match("not-a-node-guideline", {"journey_node": {"journey_id": "jny_1"}})
    assert retrieval._scoped_retrievers(_ctx(ordinary=[bad_node])) == []


def test_last_customer_query_trim_and_missing__AC_RETR_07() -> None:
    assert retrieval._last_customer_query(_ctx(message="  查询行业数据  ")) == "查询行业数据"
    assert retrieval._last_customer_query(_ctx(message_present=False)) == ""
    assert retrieval._last_customer_query(_ctx(message=None)) == ""


def test_base_id_strips_instance_suffix__AC_RETR_08() -> None:
    assert retrieval._base_id("gdl_x@draft") == "gdl_x"
    assert retrieval._base_id("jny_abc") == "jny_abc"
    assert retrieval._base_id("sta_a@1.0.3") == "sta_a"
    assert retrieval._base_id("a@b@c") == "a"
