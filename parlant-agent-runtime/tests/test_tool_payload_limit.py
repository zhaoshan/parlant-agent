"""工具结果回传上限 patch 验收测试（docs/specs/evidence-fusion.md AC-EVID-18）。"""

from __future__ import annotations

import pytest
from parlant.core.services.tools import plugins
from pydantic import ValidationError

from app.config.settings import Settings
from app.patches import tool_payload_limit as tpl


def test_resolve_payload_limit_kb_defaults_and_invalid__AC_EVID_18() -> None:
    assert tpl.resolve_payload_limit_kb(None, env={}) == 512
    assert tpl.resolve_payload_limit_kb(None, env={"PARLANT_TOOL_RESULT_MAX_PAYLOAD_KB": "1024"}) == 1024
    assert tpl.resolve_payload_limit_kb(256) == 256
    assert tpl.resolve_payload_limit_kb("512", env={}) == 512
    # 非法/非正数回退默认
    for bad in ("abc", "0", "-5", ""):
        assert tpl.resolve_payload_limit_kb(bad, env={}) == 512


def test_install_tool_payload_limit_sets_parlant_constant__AC_EVID_18(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugins, "TOOL_RESULT_MAX_PAYLOAD_KB", 16)
    resolved = tpl.install_tool_payload_limit(512)
    assert resolved == 512
    # 运行期实际读取的 SDK 模块常量已被更新（不再因 16KB 上限拒绝大 JSON 技能结果）
    assert plugins.TOOL_RESULT_MAX_PAYLOAD_KB == 512
    # 非法配置仍回退默认
    tpl.install_tool_payload_limit("bad")  # type: ignore[arg-type]
    assert plugins.TOOL_RESULT_MAX_PAYLOAD_KB == 512


def test_settings_parlant_tool_result_max_payload_kb__AC_EVID_18() -> None:
    cfg = Settings(
        mongo_uri="mongodb://127.0.0.1:27017/test",
        qdrant_url="http://127.0.0.1:6333",
        parlant_tool_result_max_payload_kb=1024,
    )
    assert cfg.parlant_tool_result_max_payload_kb == 1024
    with pytest.raises(ValidationError):
        Settings(
            mongo_uri="mongodb://127.0.0.1:27017/test",
            qdrant_url="http://127.0.0.1:6333",
            parlant_tool_result_max_payload_kb=8,
        )
