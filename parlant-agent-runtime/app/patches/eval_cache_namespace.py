"""评估缓存命名空间（Phase 2）：按实例/草稿 fingerprint 隔离缓存键。

- published `{agent_id}@{version}`：hash 保持内容寻址（不含命名空间；旅程 id 已带 @version）；
- draft `@draft`：hash 前缀 `draft:{agent_id}:{fingerprint}:`，隔离本地 L1 evaluation_cache.json
  （否则仅改 journey action/description 时结构签名不变会命中旧评估），也便于上传共享
  发布缓存时过滤掉草稿条目。
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import xxhash

_NAMESPACE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "eval_cache_namespace", default=""
)

_PATCHED = False


def current_eval_cache_namespace() -> str:
    return _NAMESPACE.get()


@contextmanager
def eval_cache_namespace(namespace: str) -> Iterator[None]:
    token = _NAMESPACE.set(namespace or "")
    try:
        yield
    finally:
        _NAMESPACE.reset(token)


def scoped_cache_key(base_hash: str) -> str:
    ns = current_eval_cache_namespace()
    return f"{ns}:{base_hash}" if ns else base_hash


def _guideline_hash_with_namespace(
    self: Any,
    g: Any,
    tool_ids: Any,
    journey_state_propositions: bool,
    properties_proposition: bool,
) -> str:
    tool_ids_str = ",".join(str(tool_id) for tool_id in tool_ids) if tool_ids else ""
    base = xxhash.xxh3_128_hexdigest(
        f"{g.condition or ''}:{g.action or ''}:{tool_ids_str}:{journey_state_propositions}:{properties_proposition}".encode()
    )
    return scoped_cache_key(base)


def install_eval_cache_namespace_patch() -> None:
    """幂等安装：指南 hash 支持命名空间前缀（旅程 hash 在 journey_hash_stable 内统一处理）。"""
    global _PATCHED
    if _PATCHED:
        return
    from parlant.sdk import _CachedEvaluator

    from app.patches.patch_guard import assert_anchor

    assert_anchor(_CachedEvaluator, "_hash_guideline_evaluation_request", patch="eval-cache-namespace")
    _CachedEvaluator._hash_guideline_evaluation_request = _guideline_hash_with_namespace  # type: ignore[method-assign]
    _PATCHED = True
