"""认证 BFF：`POST /api/auth/login` 本地账号转发 IAM + `GET /sso/authorize` 企业/个人 SSO 跳转 + `GET /me`。

定位：令牌**签发权在 IAM**（RS256 私钥持有方），本服务不做校验、只转发/跳转——后续请求的验签
由 `GatewayProvider` 完成。走 BFF 而非 web 直连 IAM 的理由：保持 server 是前端唯一入口、
CORS 只放 5173、IAM 留在内网（与 langfuse 代理取数同一姿态，见 traces 路由）。

三种登录（doc11 §1/§3）：
- 本地账号：`POST /login`——转发 IAM `POST /api/v1/auth/token`（验密在 IAM，本服务不碰密码/user 库）。
- 企业/个人 SSO：`GET /sso/authorize`——302 到 IAM OIDC authorize（浏览器顶层导航，不触发 CORS）；
  IAM 验 IdP 后 302 回前端 `?access_token=`（query 传输，见 /me 说明）。
- `GET /me`：受保护的当前用户信息（供 SSO 登录后验证 tenantId/roles；不入 /api/auth 白名单），
  `Depends(get_context)` 只做 401 门槛，任意已认证用户可看自己，不按权限点卡（doc11 §4.3）。

并发/安全：`iam_token_url`/`iam_sso_base` 未配置时对应入口 503/不展示（说明性错误）；IAM 非 2xx 原样转发。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import base64
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.authz import AuthorizationContext, get_context
from app.config import get_settings

router = APIRouter(prefix="/api/auth", tags=["auth"])
# 受保护路由（不入 /api/auth 白名单）：中间件对 /api/auth/* 免认证，若把 /me 放里面会无鉴权裸奔（doc11 §4.3）。
me_router = APIRouter(prefix="/api", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str | None = "bearer"
    expires_in: int | None = None
    user: dict[str, Any] | None = None
    refresh_token: str | None = None  # 静默刷新（doc11 附录A）：IAM 轮换返回的新 refresh；可能为空


class RefreshBody(BaseModel):
    refresh_token: str


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginBody) -> LoginResponse:
    """把登录凭据转发 IAM `POST {iam_token_url}`，回传 access_token。"""
    settings = get_settings()
    if not settings.iam_token_url:
        raise HTTPException(
            503,
            "IAM 未配置（server .env 缺 IAM_TOKEN_URL）：无法登录；"
            "开发/联调可改用登录页的「粘贴已有令牌」入口。",
        )
    # trust_env=False：本机 macOS 系统代理会劫持 127.0.0.1 请求回 502（既有坑，CLAUDE.md §5.4）
    async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
        try:
            resp = await client.post(
                settings.iam_token_url,
                # IAM 密码字段线上 base64（PasswordCodecs 约定，docs/user-manual/05）：编码非加密，机密性由 TLS 承担
                json={"username": body.username,
                      "password": base64.b64encode(body.password.encode("utf-8")).decode("ascii")},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"IAM 不可达：{type(exc).__name__}: {exc}") from None
    if resp.status_code != 200:
        # 原样转发 IAM 的报错（错误码/文案对用户有意义，如 401 用户名或密码错误）
        detail: str | None = None
        try:
            err = resp.json()
            detail = err.get("detail") or err.get("message") or err.get("error")
        except ValueError:
            pass
        raise HTTPException(resp.status_code, detail or f"IAM 返回 {resp.status_code}")

    data = resp.json()
    payload = data.get("data") or data  # IAM 统一信封：透出 data（兼容未套信封响应）
    token = payload.get("access_token") or payload.get("token")
    if not token:
        raise HTTPException(502, "IAM 返回成功但缺 access_token")
    return LoginResponse(
        access_token=token,
        token_type=payload.get("token_type") or "bearer",
        expires_in=payload.get("expires_in"),
        user=payload.get("user") or None,
        refresh_token=payload.get("refresh_token"),
    )


@router.post("/refresh", response_model=LoginResponse)
async def refresh(body: RefreshBody) -> LoginResponse:
    """静默刷新（doc11 附录A）：把 refresh_token 转发 IAM 换新 access+refresh（轮换）。

    公开（`/api/auth` 白名单）：access 过期时 web 用它续期拿「带当前角色」的新 token；
    refresh 有效性校验在 IAM（作废/过期→非 2xx 原样转发）。server 验签层无需改动（新 token 自带当前权限）。
    """
    settings = get_settings()
    base = settings.iam_token_url.rstrip("/")
    url = settings.iam_refresh_url or (base.rsplit("/token", 1)[0] + "/refresh" if settings.iam_token_url else "")
    if not url:
        raise HTTPException(503, "IAM 未配置（缺 IAM_TOKEN_URL/IAM_REFRESH_URL）：无法刷新令牌")
    async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
        try:
            resp = await client.post(url, json={"refresh_token": body.refresh_token})
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"IAM 不可达：{type(exc).__name__}: {exc}") from None
    if resp.status_code != 200:
        # 原样转发 IAM 报错（401=refresh 失效/过期，前端据此清凭证走重登）
        detail: str | None = None
        try:
            err = resp.json()
            detail = err.get("detail") or err.get("message") or err.get("error")
        except ValueError:
            pass
        raise HTTPException(resp.status_code, detail or f"IAM 返回 {resp.status_code}")
    data = resp.json()
    payload = data.get("data") or data  # IAM 统一信封：透出 data（兼容未套信封响应）
    token = payload.get("access_token") or payload.get("token")
    if not token:
        raise HTTPException(502, "IAM 返回成功但缺 access_token")
    return LoginResponse(
        access_token=token,
        token_type=payload.get("token_type") or "bearer",
        expires_in=payload.get("expires_in"),
        user=payload.get("user") or None,
        refresh_token=payload.get("refresh_token"),
    )


def _iam_auth_base() -> str:
    """从 iam_token_url 推导 IAM `/api/v1/auth` 基座（与 /refresh 同款推导）。"""
    settings = get_settings()
    if not settings.iam_token_url:
        return ""
    return settings.iam_token_url.rstrip("/").rsplit("/token", 1)[0]


async def _forward_iam(method: str, url: str, authorization: str, json_body: dict | None = None) -> dict:
    """转发 IAM 认证端点：Bearer 原样透传（验签在 IAM JwtAuth），统一信封拆 data。"""
    if not url:
        raise HTTPException(503, "IAM 未配置（缺 IAM_TOKEN_URL）：无法调用租户端点")
    async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:  # trust_env=False：CLAUDE.md §5.4
        try:
            resp = await client.request(method, url, headers={"Authorization": authorization}, json=json_body)
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"IAM 不可达：{type(exc).__name__}: {exc}") from None
    if resp.status_code != 200:
        detail: str | None = None
        try:
            err = resp.json()
            detail = err.get("detail") or err.get("message") or err.get("error")
        except ValueError:
            pass
        raise HTTPException(resp.status_code, detail or f"IAM 返回 {resp.status_code}")
    data = resp.json()
    return data.get("data") or data


@router.get("/memberships")
async def memberships(request: Request) -> dict[str, Any]:
    """当前用户的租户成员列表（BFF 转发 IAM `GET /memberships`）：首页租户切换菜单的数据源。

    位于 `/api/auth` 白名单内（中间件免认证），但 IAM 侧 JwtAuth 仍验 Bearer——
    token 由 request() 客户端自动附带、此处原样透传；未带/无效 token 由 IAM 401 原样转发。
    """
    base = _iam_auth_base()
    return await _forward_iam("GET", f"{base}/memberships" if base else "", request.headers.get("authorization", ""))


class SwitchTenantBody(BaseModel):
    membership_id: str


@router.post("/switch-tenant", response_model=LoginResponse)
async def switch_tenant(body: SwitchTenantBody, request: Request) -> LoginResponse:
    """租户切换（BFF 转发 IAM `POST /switch-tenant`）：用目标 membership 重签新 access+refresh。

    令牌仍单租户语义（IAM docs/04 §3.4）：切换 = 重签，非多租户令牌。前端拿到新 token 后
    整页回 '/'，各页面数据（Agent 列表按租户隔离）自然以新租户重取。
    """
    base = _iam_auth_base()
    payload = await _forward_iam(
        "POST",
        f"{base}/switch-tenant" if base else "",
        request.headers.get("authorization", ""),
        {"membership_id": body.membership_id},
    )
    token = payload.get("access_token") or payload.get("token")
    if not token:
        raise HTTPException(502, "IAM 返回成功但缺 access_token")
    return LoginResponse(
        access_token=token,
        token_type=payload.get("token_type") or "bearer",
        expires_in=payload.get("expires_in"),
        user=payload.get("user") or None,
        refresh_token=payload.get("refresh_token"),
    )


@router.get("/sso/authorize")
async def sso_authorize(tenant_id: str = "tenant-org-a") -> RedirectResponse:
    """302 到 IAM OIDC authorize（企业=tenant-org-a / 个人=PLATFORM）。

    ⚠️ 历史定位（doc11 形态 A→B 演进，2026-10-11 起已闲置）：本端点诞生于 parlant **自带 Login 页**
    时代——web 点「企业 SSO」经它 302 到 IdP 登录。形态 B 把登录页收归 IAM hub（unify-iam-web）后，
    浏览器登录改由 `AuthBootstrap` 直接跳 `iam_hub_base` 的 hub 页发起，**不再经过本端点**（web 侧已无调用）。
    现保留作「形态 A 直连 IAM」的 BFF 能力（curl / 未来直连入口仍可一键发起 SSO），无副作用。

    浏览器顶层导航到 IAM（不触发 CORS）；IAM 验 IdP → 302 回前端 `/login?access_token=`。
    `iam_sso_base` 未配置时返回 503（前端据此不展示 SSO 入口，避免裸 404）。
    """
    settings = get_settings()
    if not settings.iam_sso_base:
        raise HTTPException(503, "IAM SSO 未配置（server .env 缺 IAM_SSO_BASE）：无法发起 SSO 登录")
    url = f"{settings.iam_sso_base.rstrip('/')}/api/v1/auth/oidc/authorize?tenant_id={quote(tenant_id)}"
    return RedirectResponse(url, status_code=302)


@router.get("/mode")
async def auth_mode() -> dict[str, Any]:
    """公开返回当前认证模式（`/api/auth` 白名单内免认证，web 启动分流用，doc11 形态 B）。

    - `dev`：web **免登录直进**——写入占位会话（`dev_user`，server 不校验），不走登录页。
    - `gateway`：web 无 token 时跳 `hub_base`（IAM 统一登录 hub）登录，hub 回跳带 `?access_token`。
    """
    settings = get_settings()
    return {
        "mode": settings.auth_mode,
        "dev_user": "dev-admin",  # dev 模式 web 注入的占位身份（与 DevProvider 一致）
        "hub_base": settings.iam_hub_base or "",
    }


@me_router.get("/me")
async def me(ctx: AuthorizationContext = Depends(get_context)) -> dict[str, Any]:
    """当前登录用户信息（claims 翻译后返回）。

    SSO 登录后（尤其个人账号）用 `tenant_id` 确认落在 PERSONAL/企业租户、`roles` 装配是否正确；
    `Depends(get_context)` 由中间件产出的已认证上下文提供，只做 401 门槛。
    """
    return {
        "user_id": ctx.user_id,
        "tenant_id": ctx.tenant_id,
        "membership_id": ctx.membership_id,
        "roles": sorted(ctx.roles),
        "permissions": sorted(ctx.permissions),
    }