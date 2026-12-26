"""启动降级策略纯函数（多 pod 前置：生产禁用示例定义降级）。"""

from __future__ import annotations


def should_load_sample_fallback(
    *,
    fetch_failed: bool,
    published_count: int,
    allow_sample_fallback: bool,
) -> bool:
    """只有「拉取 server 失败且显式允许」才加载本地示例；server 可达但无 published 不应加载示例。"""
    return bool(fetch_failed and published_count == 0 and allow_sample_fallback)
