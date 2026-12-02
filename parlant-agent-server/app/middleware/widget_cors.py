"""WidgetCORS 中间件：只作用于 `/api/widget/` 前缀的跨域放行（web widget 渠道）。

背景：widget 的 init 调用由宿主页（业务方站点，域名不定）上的 loader.js 发起，
全局 CORSMiddleware 的显式源列表无法表达"每部署实例动态域名白名单"。

设计：
- 固定 `Access-Control-Allow-Origin: *`——**不回显 Origin、永不开 credentials**
  （key 即凭证，widget API 无 cookie 语义）；真正的访问控制在 init 的
  Origin↔域名白名单硬校验（app/routers/widget.py），CORS 只是让浏览器放行响应。
- **必须注册在全局 CORSMiddleware 之后**（add_middleware 后注册者更外层）：
  Starlette CORSMiddleware 对不在列表内的 Origin 的 preflight 直接 400 短路、
  不下传——内层方案会被拦截（2026-12-01 方案评审确认）。
- 绝不使用 allow_origin_regex 放宽全局 CORSMiddleware：其与 allow_credentials=True
  组合会让任意站点携带凭据跨域调全部 /api/*，打穿 doc09 §4.3 的收紧配置。
"""

from __future__ import annotations

from typing import Any, Callable

_PREFIX = "/api/widget/"
_CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-methods", b"POST, GET, OPTIONS"),
    (b"access-control-allow-headers", b"Content-Type"),
    (b"access-control-max-age", b"3600"),
]


class WidgetCorsMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http" or not scope.get("path", "").startswith(_PREFIX):
            await self.app(scope, receive, send)
            return

        # 预检：直接 200 短路（不下传——全局 CORSMiddleware 对未知 Origin 会 400）
        if scope.get("method") == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-length", b"0"), *_CORS_HEADERS],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        # 普通响应：追加 ACAO:*（内层已带 allow-origin 头则不重复——避免 localhost:5173
        # 等全局列表内的源出现重复 ACAO 头被浏览器拒绝）
        async def _send_with_cors(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = message.setdefault("headers", [])
                if not any(k.lower() == b"access-control-allow-origin" for k, _ in headers):
                    headers.append((b"access-control-allow-origin", b"*"))
            await send(message)

        await self.app(scope, receive, _send_with_cors)
