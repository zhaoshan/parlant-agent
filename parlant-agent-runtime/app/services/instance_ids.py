"""实例标识与草稿缓存命名空间工具（与 server `instance_ids` 约定一致）。"""

from __future__ import annotations


def draft_cache_namespace(agent_id: str, fingerprint: str) -> str:
    """草稿本地/共享评估缓存命名空间（按 agent + 草稿内容指纹隔离）。"""
    return f"draft:{agent_id}:{fingerprint}"
