"""旅程 index → 节点名称解析验收测试（规格：docs/specs/journey-label-resolution.md）。"""

from typing import Any

from app.models.definition import parse_definition
from app.utils.journey_labels import JourneyLabelResolver, journey_labels


def _state(
    sid: str,
    *,
    title: str = "",
    description: str = "",
    transitions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": sid,
        "type": "chat",
        "title": title,
        "description": description,
        "chat_state": "你好",
        "transitions": transitions or [],
    }


def _tr(eid: str, to: str, condition: str = "") -> dict[str, Any]:
    return {"transition_id": eid, "condition": condition, "to": to}


def _definition(states: list[dict[str, Any]], entry: str = ""):
    return parse_definition(
        {
            "agent": {"id": "a1", "name": "A"},
            "journeys": {
                "journeys": [
                    {
                        "id": "jny_1",
                        "title": "测试旅程",
                        "entry_node": entry or states[0]["id"],
                        "states": states,
                    }
                ]
            },
        }
    )


def _journey(states: list[dict[str, Any]], entry: str = ""):
    return _definition(states, entry).journeys.journeys[0]


def test_bfs_index_and_order__AC_JLABEL_01() -> None:
    j = _journey(
        [
            _state("s1", title="入口", transitions=[_tr("e1", "s2"), _tr("e2", "s3")]),
            _state("s2", title="节点二", transitions=[_tr("e3", "s4")]),
            _state("s3", title="节点三"),
            _state("s4", title="节点四"),
        ],
        entry="s1",
    )
    assert journey_labels(j) == {
        "1": "node1",
        "2": "入口",
        "3": "节点二",
        "4": "节点三",
        "5": "节点四",
    }


def test_label_precedence_and_fallback__AC_JLABEL_02() -> None:
    j = _journey(
        [
            _state("s1", title="  带空格  ", transitions=[_tr("e1", "s2"), _tr("e2", "s3")]),
            _state("s2", title="", description="  描述文字  "),
            _state("s3", title="", description=""),
        ],
        entry="s1",
    )
    labels = journey_labels(j)
    assert labels["1"] == "node1"  # 虚拟根无名称 → node{index}
    assert labels["2"] == "带空格"
    assert labels["3"] == "描述文字"
    assert labels["4"] == "node4"


def test_label_truncation_at_12__AC_JLABEL_03() -> None:
    exactly_12 = "一二三四五六七八九十甲乙"
    thirteen = "一二三四五六七八九十甲乙丙"
    assert len(exactly_12) == 12 and len(thirteen) == 13
    j = _journey(
        [
            _state("s1", title=exactly_12, transitions=[_tr("e1", "s2")]),
            _state("s2", title=thirteen),
        ],
        entry="s1",
    )
    labels = journey_labels(j)
    assert labels["2"] == exactly_12  # 恰好 12 不截断
    assert labels["3"] == "一二三四五六七八九十甲…"  # 前 11 字 + 省略号
    assert len(labels["3"]) == 12


def test_cycles_duplicate_edges_and_unreachable_states__AC_JLABEL_04() -> None:
    j = _journey(
        [
            _state(
                "s1",
                title="入口",
                transitions=[
                    _tr("e1", "s1"),  # 自环
                    _tr("e2", "s2"),
                    _tr("e2", "s2"),  # 同 (edge, target) 重复边
                ],
            ),
            _state("s2", title="第二", transitions=[_tr("e3", "s1")]),
            _state("s3", title="孤岛"),  # 不可达
        ],
        entry="s1",
    )
    labels = journey_labels(j)
    assert labels == {"1": "node1", "2": "入口", "3": "第二"}
    assert "孤岛" not in labels.values()


def test_resolver_suffix_and_missing__AC_JLABEL_05() -> None:
    defn = _definition(
        [
            _state("s1", title="入口", transitions=[_tr("e1", "s2")]),
            _state("s2", title="结束步"),
        ],
        entry="s1",
    )
    resolver = JourneyLabelResolver()
    expected = {"1": "node1", "2": "入口", "3": "结束步"}
    assert resolver.labels("jny_1", defn) == expected
    assert resolver.labels("jny_1@draft", defn) == expected
    assert resolver.labels("jny_unknown", defn) == {}
    assert resolver.labels("jny_1", None) == {}
