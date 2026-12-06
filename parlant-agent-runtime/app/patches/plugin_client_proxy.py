"""插件工具客户端禁用系统代理（trust_env=False）。

背景：parlant `PluginClient.__aenter__`（plugins.py）用默认 `trust_env=True` 创建
AsyncClient——httpx 经 `urllib.getproxies()` 读到 **macOS 系统代理**（:7899）后，会把
发往本地工具服务（127.0.0.1:8818）的请求转给代理 → `httpx.ConnectError: All connection
attempts failed`（2026-12-06 实测：变量通道调 get_customer_profile 全线失败，traceback
走 `httpcore/_async/http_proxy.py`）。

不能用进程级 `NO_PROXY` 环境变量兜底：`getproxies()` 的环境变量分支一旦非空（哪怕只有
no_proxy）就不再回落 macOS 系统配置，会让 litellm 等**真正需要系统代理的出口**静默变直连。
本 patch 只关插件工具这一个客户端——它只连本地工具服务，本无代理需求（CLAUDE.md §5.4
同款处置）。上游若给 PluginClient 加 trust_env 参数/默认直连，可整文件删除本 patch。
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import structlog

logger = structlog.get_logger()

_PATCHED = False


async def _aenter_no_proxy(self: Any) -> Any:
    """与上游 __aenter__ 唯一差异：trust_env=False（不读系统/环境代理）。"""
    self._http_client = await httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(int(os.environ.get("PARLANT_TOOL_TIMEOUT", 120))),
        trust_env=False,  # 本地工具服务直连：系统代理会劫持 127.0.0.1（CLAUDE.md §5.4）
    ).__aenter__()
    return self


def install_plugin_client_no_proxy() -> None:
    """幂等安装：替换 `PluginClient.__aenter__` 为 trust_env=False 版本。"""
    global _PATCHED
    if _PATCHED:
        return
    from parlant.core.services.tools.plugins import PluginClient

    from app.patches.patch_guard import assert_anchor

    assert_anchor(PluginClient, "__aenter__", patch="plugin-client-no-proxy",
                  hint="上游若已支持 trust_env 配置，可整文件删除本 patch。")
    PluginClient.__aenter__ = _aenter_no_proxy
    _PATCHED = True
    logger.info("[plugin-client] 已安装 trust_env=False patch（本地工具服务调用不被系统代理劫持）")
