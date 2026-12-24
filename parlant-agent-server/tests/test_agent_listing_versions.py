"""Agent 列表版本选择验收测试（docs/specs/agent-listing-versions.md）。"""

from __future__ import annotations

from datetime import UTC, datetime

from app.repository.agent_definition_repository import (
    STATUS_ARCHIVED,
    STATUS_DRAFT,
    STATUS_PUBLISHED,
    AgentDefinitionRepository,
)


def _doc(version: str, status: str, name: str, updated: datetime) -> dict:
    return {
        "version": version,
        "status": status,
        "updated_at": updated,
        "definition": {"agent": {"id": "a", "name": name, "description": f"desc-{name}"}},
    }


def test_listing_prefers_published_over_newer_archived__AC_LIST_01() -> None:
    t_old = datetime(2026, 12, 24, 8, 53, 15, tzinfo=UTC)
    t_new = datetime(2026, 12, 24, 8, 53, 16, tzinfo=UTC)
    docs = [
        _doc("1.0.0", STATUS_ARCHIVED, "旧名称", t_new),
        _doc("1.0.1", STATUS_PUBLISHED, "智能问财", t_old),
    ]
    latest, published = AgentDefinitionRepository._select_listing_versions(docs)
    assert latest["version"] == "1.0.1"
    assert latest["definition"]["agent"]["name"] == "智能问财"
    assert published is not None and published["version"] == "1.0.1"


def test_listing_prefers_draft_but_keeps_published_version__AC_LIST_02() -> None:
    t1 = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
    docs = [
        _doc("1.0.0", STATUS_PUBLISHED, "已发布名", t1),
        _doc("draft", STATUS_DRAFT, "草稿名", t2),
    ]
    latest, published = AgentDefinitionRepository._select_listing_versions(docs)
    assert latest["version"] == "draft"
    assert latest["definition"]["agent"]["name"] == "草稿名"
    assert published is not None and published["version"] == "1.0.0"
