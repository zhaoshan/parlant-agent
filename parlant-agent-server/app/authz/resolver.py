"""IAM JWT 瘦身后的权限解析器（unify-iam-server docs/09 Step 2 双读模式）。

背景（2026-11-19 IAM Step 4 已实施）：新签发 token **不再携带 `permissions` claim**
（令牌 6.9KB → 0.9KB，与权限点数量解耦），业务侧须改用
`GET /api/v1/auth/authorization`（Bearer 懒解析，无业务参数）实时解析当前授权：

- 缓存键 = `(membershipId, token.ver)`——权限变更 bump token_version → 新 token 带新
  ver → 新键自然未命中重新解析；旧键由 LRU/TTL 淘汰（docs/09 §3.5，无额外失效机制）。
- **双读期（Step 2/3）**：端点成功 → 用端点结果，与 claims 快照不一致时 WARN（最强
  契约回归信号）；端点不可达/非 200 → 回落 claims 快照（兼容瘦身前已签发、仍带
  permissions 的旧 token）；端点 401（TOKEN_STALE：ver 落后/成员停用）→ 抛 401 交
  前端静默刷新重试（docs/09 §5.5 既定语义）。
- roles 一并由端点返回（`RbacResult`，与签发同源 resolver，docs/09 §5.5）。

本地验签（JWKS/RS256）不变——解析的只是"授权视图"，判权凭证仍是验签过的 token。
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict

import httpx

from app.authz.errors import AuthError

logger = logging.getLogger(__name__)


class PermissionResolver:
    """按 (membershipId, token.ver) 缓存的 IAM 授权解析（端点 URL 空=关闭）。"""

    def __init__(
        self,
        *,
        authorization_url: str,
        timeout: float = 3.0,
        max_entries: int = 10_000,
        ttl_seconds: float = 300.0,
        negative_ttl_seconds: float = 30.0,
    ) -> None:
        self._url = authorization_url.rstrip("/")
        self._timeout = timeout
        self._max = max_entries
        self._ttl = ttl_seconds
        self._neg_ttl = negative_ttl_seconds
        # key=(membership_id, token_ver) → (写入单调时, roles|None, permissions|None)；
        # None=负缓存（端点不可用期间的回落快照，短 TTL 防 IAM 故障时每请求 +3s）
        self._cache: "OrderedDict[tuple[str, int], tuple[float, frozenset | None, frozenset | None]]" = OrderedDict()
        self._lock = threading.Lock()

        if self._url:
            logger.info(
                "[authz] 权限解析启用：%s（缓存键 (membershipId, token.ver)，TTL %ds，负缓存 %ds）",
                self._url, ttl_seconds, negative_ttl_seconds,
            )
        else:
            logger.info("[authz] 权限解析未启用（无 authorization URL），权限取 JWT claims 快照")

    @property
    def enabled(self) -> bool:
        return bool(self._url)

    def _store_negative(self, key: "tuple[str, int]") -> None:
        """端点不可用结果短 TTL 缓存（30s），防 IAM 故障期间每请求 +3s 且打满日志。"""
        with self._lock:
            self._cache[key] = (time.monotonic(), None, None)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max:
                self._cache.popitem(last=False)

    def resolve(
        self,
        *,
        membership_id: str | None,
        token_ver: int,
        claims_roles: frozenset[str],
        claims_permissions: frozenset[str],
        bearer: str,
    ) -> "tuple[frozenset[str], frozenset[str]]":
        """返回 (roles, permissions)。端点 401 → AuthError(401)；不可用 → 回落 claims。"""
        if not self.enabled or not membership_id:
            return claims_roles, claims_permissions
        key = (membership_id, token_ver)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                age = time.monotonic() - hit[0]
                if hit[1] is not None and age <= self._ttl:
                    self._cache.move_to_end(key)
                    return hit[1], hit[2]
                if hit[1] is None and age <= self._neg_ttl:
                    self._cache.move_to_end(key)
                    return claims_roles, claims_permissions
        try:
            resp = httpx.get(
                self._url,
                headers={"Authorization": f"Bearer {bearer}"},
                timeout=self._timeout,
                trust_env=False,  # 直连防 macOS 系统代理劫持（CLAUDE.md §5.4，versions.py 同款）
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "[authz] IAM 权限解析不可达（%s），回落 claims 快照: %s", self._url, exc
            )
            self._store_negative(key)
            return claims_roles, claims_permissions
        if resp.status_code == 401:
            # IAM-AUTH-015 TOKEN_STALE（ver 落后/成员停用/删除）：按 docs/09 §5.5
            # "401 → refresh → 重试"语义上交，前端静默刷新换带新 ver 的 token 后重试。
            raise AuthError(401, "授权已变更或失效，请刷新后重试")
        if resp.status_code != 200:
            logger.warning(
                "[authz] IAM 权限解析返回 %s，回落 claims 快照: %s",
                resp.status_code, resp.text[:120],
            )
            self._store_negative(key)
            return claims_roles, claims_permissions
        logger.info(
            "[authz] 权限解析实时外呼 membership=%s ver=%s → %d 权限点（已更新缓存）",
            membership_id, token_ver, len(payload_permissions := (body := resp.json()).get("data", body).get("permissions") or []),
        )
        payload = body.get("data") or body  # IAM 统一信封：透出 data（兼容未套信封响应）
        roles = frozenset(payload.get("roles") or [])
        permissions = frozenset(payload.get("permissions") or [])
        if claims_permissions and permissions != claims_permissions:
            # 双读期比对告警（docs/09 Step 3）：不一致 = IAM 侧 RBAC 解析与签发快照漂移
            logger.warning(
                "[authz] 权限双读不一致 membership=%s ver=%s：claims=%d 条 vs 端点=%d 条，按端点为准",
                membership_id, token_ver, len(claims_permissions), len(permissions),
            )
        with self._lock:
            self._cache[key] = (time.monotonic(), roles, permissions)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max:
                self._cache.popitem(last=False)
        return roles, permissions
