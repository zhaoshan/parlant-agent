"""web widget 渠道（阶段5 §5.8 第一步，docs/03-production/07-web-widget渠道接入.md）。

两个 router：
- `widget_public_router`（`/api/widget/*`）：**公开端点**（免用户鉴权，authz 白名单），
  以渠道 key + widget_token 自鉴权——
    POST /init                        校验 key + Origin↔域名白名单 → 建/复用会话
    POST /sessions/{id}/events        访客发消息（source=customer 全链路与线上同）
    GET  /sessions/{id}/events        SSE 透传（旁路落 session_messages，同主路由模式）
    GET  /sessions/{id}/messages      历史消息（会话恢复渲染）
- `widget_admin_router`（`/api/agents/{id}/widgets/*`）：部署实例 CRUD（AGENT_BUILD），
  web 管理台 /deploy 页用。

安全模型：
- public_key 公开（嵌入代码可见，同 Intercom publishable key）——防滥用靠
  **域名白名单**：init 时取浏览器 `Origin` 头（浏览器强制、JS 不可伪造）比对
  allowed_domains；非浏览器客户端可伪造 Origin，此边界接受（速率限制列后续项）。
- widget_token = HMAC_SHA256(deployment.secret, session_id)[:32]：无状态会话令牌，
  防止"key 公开 + session_id 泄露"组合下的会话越权读写；重启不失效、多 pod 安全。
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.authz import AGENT_BUILD, AuthorizationContext, require
from app.config import get_settings

widget_public_router = APIRouter(prefix="/api/widget", tags=["widget"])
widget_admin_router = APIRouter(prefix="/api/agents/{agent_id}/widgets", tags=["widget-admin"])


# ============================================================ 工具
def _widget_repo(request: Request) -> Any:
    return request.app.state.widget_deployment_repository


def _svc(request: Request) -> Any:
    return request.app.state.session_service


def _make_token(secret: str, session_id: str) -> str:
    """无状态会话令牌：HMAC(secret, session_id) 截断 32 位。"""
    return hmac.new(secret.encode(), session_id.encode(), hashlib.sha256).hexdigest()[:32]


def _origin_allowed(origin: str | None, allowed_domains: list[str]) -> bool:
    """Origin 头 host 对域名白名单（支持 *.example.com 后缀匹配；白名单空=不限制）。

    Origin 形如 https://biz.example.com:443——取 hostname 比对。非浏览器客户端可
    伪造 Origin，此校验防的是"key 被抄到别的站点上用"（浏览器场景），为设计边界。
    """
    if not allowed_domains:
        return True
    if not origin:
        return False
    host = (urlparse(origin).hostname or "").lower()
    if not host:
        return False
    for d in allowed_domains:
        d = d.strip().lower()
        if not d:
            continue
        if d.startswith("*."):
            suffix = d[2:]
            if host == suffix or host.endswith("." + suffix):
                return True
        elif host == d:
            return True
    return False


async def _load_deployment(request: Request, key: str) -> dict[str, Any]:
    """key → 部署实例（含 secret）；不存在/停用 → 403。"""
    dep = await _widget_repo(request).get_by_key(key)
    if not dep or not dep.get("enabled"):
        raise HTTPException(status_code=403, detail="无效的渠道 key 或部署已停用")
    return dep


async def _check_session_access(
    request: Request, key: str, session_id: str, token: str
) -> dict[str, Any]:
    """events/messages 公共校验：key 有效 + token 匹配 + 会话归属该部署实例。"""
    dep = await _load_deployment(request, key)
    expected = _make_token(dep["secret"], session_id)
    if not hmac.compare_digest(expected, token or ""):
        raise HTTPException(status_code=403, detail="无效的会话令牌")
    ledger = await _svc(request)._repo.get(session_id)
    if not ledger or ledger.get("deployment_id") != dep["deployment_id"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"deployment": dep, "ledger": ledger}


# ============================================================ 公开端点
class WidgetInitBody(BaseModel):
    key: str
    user_id: str = Field(min_length=1, max_length=64, description="业务方用户标识（即 customer_id）")
    user_name: str | None = Field(default=None, max_length=128)
    resume_session_id: str | None = None
    resume_token: str | None = None  # 恢复会话必须出示原 token（防"知道 session_id 即冒领"）


@widget_public_router.post("/init")
async def widget_init(request: Request) -> dict[str, Any]:
    """widget 初始化：校验 key+域名白名单 → 建/复用会话 → 返回会话凭证与外观。

    这是 widget 链路中**唯一跨域调用**（loader 在宿主页发起，Origin 头可信）；
    之后聊天流量全部在 server 托管的 iframe 内同源进行。

    手动 `request.json()` 而非 Pydantic body 注入：loader 以 `Content-Type: text/plain`
    发送（浏览器"简单请求"免 preflight），FastAPI 对非 application/json 的 body
    不做 JSON 解析会直接 422（2026-12-01 实测）。
    """
    try:
        body = WidgetInitBody(**(await request.json()))
    except Exception as exc:  # noqa: BLE001 - JSON 解析/字段校验失败统一 422
        raise HTTPException(status_code=422, detail=f"请求体非法：{exc}") from exc
    dep = await _load_deployment(request, body.key)
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not _origin_allowed(origin, dep.get("allowed_domains") or []):
        raise HTTPException(status_code=403, detail="当前站点域名不在该部署的白名单内")

    svc = _svc(request)
    session_id: str | None = None
    resumed = False

    # 会话恢复：归属该部署 + 台账有效（未结束/未超时）+ **出示原 token** 才复用——
    # 缺 token 校验会让"知道 session_id 的人经 init 冒领新 token"（key 是公开的）。
    if body.resume_session_id and body.resume_token:
        expected = _make_token(dep["secret"], body.resume_session_id)
        if hmac.compare_digest(expected, body.resume_token):
            ledger = await svc._repo.get(body.resume_session_id)
            if (
                ledger
                and ledger.get("deployment_id") == dep["deployment_id"]
                and ledger.get("valid")
            ):
                session_id = body.resume_session_id
                resumed = True

    if not session_id:
        await svc.create_customer(body.user_name or body.user_id, customer_id=body.user_id)
        out = await svc.create_session(
            dep["agent_id"],
            customer_id=body.user_id,
            user_id=body.user_id,
            source="web_widget",
            mode="published",
            deployment_id=dep["deployment_id"],
        )
        session_id = out["session"]["id"]

    return {
        "session_id": session_id,
        "widget_token": _make_token(dep["secret"], session_id),
        "appearance": dep.get("appearance") or {},
        "resumed": resumed,
    }


class WidgetEventBody(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    request_id: str | None = None
    user_name: str | None = None


@widget_public_router.post("/sessions/{session_id}/events")
async def widget_post_event(
    session_id: str, body: WidgetEventBody, request: Request, key: str, token: str
) -> dict[str, Any]:
    """访客发消息：组装 customer 事件走 SessionService.post_event（落库/台账/静默语义全复用）。"""
    access = await _check_session_access(request, key, session_id, token)
    if access["ledger"].get("status") != "active":
        raise HTTPException(status_code=409, detail="会话已结束，请刷新页面开始新会话")
    payload = {
        "kind": "message",
        "source": "customer",
        "message": body.message,
        "metadata": {
            "request_id": body.request_id or "",
            "user_id": access["ledger"].get("user_id"),
            "user_name": body.user_name or "",
        },
    }
    try:
        return await _svc(request).post_event(session_id, payload)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"发送失败：{exc}") from exc


@widget_public_router.get("/sessions/{session_id}/messages")
async def widget_messages(
    session_id: str, request: Request, key: str, token: str
) -> dict[str, Any]:
    """历史消息（会话恢复时渲染）。"""
    await _check_session_access(request, key, session_id, token)
    return await _svc(request).get_messages(session_id)


@widget_public_router.get("/sessions/{session_id}/events")
async def widget_stream_events(
    session_id: str, request: Request, key: str, token: str
) -> StreamingResponse:
    """SSE 透传（EventSource 无法带 header，key/token 走 query）。"""
    await _check_session_access(request, key, session_id, token)
    params = dict(request.query_params)
    min_offset = int(params.get("min_offset") or 0)
    wait_for_data = int(params.get("wait_for_data") or 60)
    service = _svc(request)

    async def _relay_with_recording() -> Any:
        from app.routers.sessions import _maybe_record_frame  # 复用主路由旁路记录

        buf = b""
        async for chunk in service.stream_events(
            session_id, min_offset=min_offset, wait_for_data=wait_for_data
        ):
            buf += chunk
            while b"\n\n" in buf:
                frame, buf = buf.split(b"\n\n", 1)
                if frame:
                    await _maybe_record_frame(service, session_id, frame)
                    yield frame + b"\n\n"
        if buf.strip():
            await _maybe_record_frame(service, session_id, buf)
            yield buf

    return StreamingResponse(
        _relay_with_recording(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ============================================================ 管理端点（web 管理台）
class WidgetDeploymentBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    allowed_domains: list[str] = Field(default_factory=list)
    appearance: dict[str, Any] | None = None
    enabled: bool | None = None


def _embed_code(public_key: str) -> str:
    base = get_settings().widget_public_base_url.rstrip("/")
    return (
        f'<script src="{base}/widget/loader.js"\n'
        f'        data-key="{public_key}"\n'
        f'        data-user-id="USER_ID"  <!-- 必填：替换为业务方登录用户ID -->\n'
        f'        data-user-name="USER_NAME" async></script>'
    )


def _admin_view(dep: dict[str, Any]) -> dict[str, Any]:
    return {**dep, "embed_code": _embed_code(dep["public_key"])}


@widget_admin_router.get("")
async def list_widgets(
    agent_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    deps = await _widget_repo(request).list_by_agent(agent_id)
    # 实例统计（会话数/最近活跃）：按 user_sessions.deployment_id 聚合（失败不影响列表）
    stats: dict[str, dict[str, Any]] = {}
    try:
        stats = await request.app.state.session_repository.stats_by_deployment(agent_id)
    except Exception:  # noqa: BLE001
        stats = {}
    decks = [{**_admin_view(d), **stats.get(d["deployment_id"], {})} for d in deps]
    return {"deployments": decks, "count": len(decks)}


@widget_admin_router.post("")
async def create_widget(
    agent_id: str,
    body: WidgetDeploymentBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    dep = await _widget_repo(request).create(
        agent_id=agent_id,
        name=body.name,
        allowed_domains=body.allowed_domains,
        appearance=body.appearance,
    )
    return _admin_view(dep)


@widget_admin_router.put("/{deployment_id}")
async def update_widget(
    agent_id: str,
    deployment_id: str,
    body: WidgetDeploymentBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    dep = await _widget_repo(request).update(
        agent_id,
        deployment_id,
        name=body.name,
        allowed_domains=body.allowed_domains,
        appearance=body.appearance,
        enabled=body.enabled,
    )
    if not dep:
        raise HTTPException(status_code=404, detail="部署实例不存在")
    return _admin_view(dep)


@widget_admin_router.delete("/{deployment_id}")
async def delete_widget(
    agent_id: str,
    deployment_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    ok = await _widget_repo(request).delete(agent_id, deployment_id)
    if not ok:
        raise HTTPException(status_code=404, detail="部署实例不存在")
    return {"deleted": True, "deployment_id": deployment_id}

