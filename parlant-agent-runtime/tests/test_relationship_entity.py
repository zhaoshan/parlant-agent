"""Relationship 实体解析验收测试（docs/specs/relationship-entity-resolution.md）。"""

from parlant.core.relationships import RelationshipEntityKind
from parlant.sdk import _Tag, _tool_ref_to_id

import app.services  # noqa: F401  先加载 services 包（避免 app.core ↔ app.services 循环导入）
from app.core.builder import AgentBuilder
from app.models.definition import ToolDef
from app.services.builtin_tools import BUILTIN_TOOLS, resolve_tool
from app.services.http_tools import register_remote_tools


def _builder() -> AgentBuilder:
    return AgentBuilder(None)  # type: ignore[arg-type]  # 仅调用纯解析方法，不触达 server


def test_guideline_observation_journey_entities__AC_REL_01() -> None:
    b = _builder()
    gids = {"gdl_1", "obs_1"}
    jids = {"jny_1"}
    ent = b._resolve_relationship_entity("obs_1", gids, jids, "@draft")
    assert ent is not None
    assert ent.kind == RelationshipEntityKind.GUIDELINE
    assert str(ent.id) == "obs_1@draft"

    ent2 = b._resolve_relationship_entity("jny_1", gids, jids, "")
    assert ent2 is not None and ent2.kind == RelationshipEntityKind.TAG_ALL
    assert str(ent2.id) == str(_Tag.for_journey_id("jny_1").id)  # type: ignore[arg-type]


def test_tool_entities_builtin_and_remote__AC_REL_02() -> None:
    # 内置工具
    b = _builder()
    ent = b._resolve_relationship_entity("tavily_search", set(), set(), "")
    assert ent is not None and ent.kind == RelationshipEntityKind.TOOL
    assert ent.id == _tool_ref_to_id(BUILTIN_TOOLS["tavily_search"])

    # remote 自定义工具（register_remote_tools 在 build() 中先于关系装配执行）
    remote = ToolDef(
        id="remote_lookup",
        name="remote_lookup",
        type="remote",
        source="remote",
        method="GET",
        url="http://127.0.0.1:8300/lookup/{customer_id}",
        description="remote lookup",
    )
    register_remote_tools([remote])
    ent2 = b._resolve_relationship_entity("remote_lookup", set(), set(), "")
    assert ent2 is not None and ent2.kind == RelationshipEntityKind.TOOL
    assert ent2.id == _tool_ref_to_id(resolve_tool("remote_lookup"))

    suffix_ent = b._resolve_relationship_entity("remote_lookup", set(), set(), "@draft")
    assert suffix_ent is not None and suffix_ent.id == ent2.id  # 工具实体全局共享，不带实例后缀


def test_unknown_ref_returns_none__AC_REL_03() -> None:
    b = _builder()
    assert b._resolve_relationship_entity("", set(), set(), "") is None
    assert b._resolve_relationship_entity("gdl_missing", {"gdl_1"}, set(), "") is None
    assert b._resolve_relationship_entity("no_such_tool", set(), set(), "") is None
