"""版本化实例标识工具（多 pod 前置，Phase 1）。

规则（docs/06-dev-process/14-runtime多pod-HA评估.md §2.2）：
- 逻辑 Agent id：定义层 `agent.id`（如 `onb-xxx`），永久稳定；
- 运行实例 id：`{agent_id}@{version}`（published 版本）或 `{agent_id}@draft`；
- 进 runtime 的加载定义副本由 `versioned_definition` 生成（仅覆盖 `agent.id/version`），
  定义层持久化的定义仍保留逻辑 `agent.id`，避免污染构建页/版本 diff。
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

DRAFT_VERSION = "draft"


def instance_id_for(agent_id: str, version: str) -> str:
    """逻辑 agent_id + 版本号 → 运行实例 id。"""
    return f"{agent_id}@{version}"


def parse_instance_id(instance_id: str) -> tuple[str, str | None]:
    """实例 id → (逻辑 agent_id, 版本号)；无 `@` 返回 (instance_id, None) 兼容旧裸实例。"""
    if "@" not in instance_id:
        return instance_id, None
    logical, version = instance_id.split("@", 1)
    return logical, version or None


def versioned_definition(
    definition: dict[str, Any], agent_id: str, version: str
) -> dict[str, Any]:
    """生成进 runtime 的版本化定义副本（深拷贝，不改定义层原对象）。"""
    out = copy.deepcopy(definition)
    agent = out.setdefault("agent", {})
    agent["id"] = instance_id_for(agent_id, version)
    agent["version"] = version
    return out


def definition_fingerprint(definition: dict[str, Any]) -> str:
    """定义内容指纹（草稿变更感知 / 草稿评估缓存命名空间，与前端指纹同法）。"""
    raw = json.dumps(definition, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
