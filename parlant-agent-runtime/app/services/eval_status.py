"""评估状态登记处：旅程评估就绪状态（模拟对话门禁 + 失败快速暴露）。

背景（2026-11 评估管线加固）：
- 零预加载后评估全走 loader 后台任务，"旅程分叉表是否就绪"此前无任何可查询状态——
  模拟对话可能在分叉缺失时发起 → 旅程静默卡死（10-21 投顾卡节点 3 事故）；
- 这里按**实例**（published 无后缀 / @draft 带后缀）登记每个旅程的评估状态，server
  建模拟会话前经 `GET /internal/agents/{id}/eval-status` 查询，未就绪则拒绝（409）。

状态语义：
- pending   已调度/评估中（loader create_task 时置位）
- completed 评估完成（issues = eval_quality 语义质检告警，非空也属完成，仅告警）
- failed    评估异常（超时/错误）
- blocked   模型护栏拒绝：缓存 miss 且当前对话模型不在验证名单——宁可不评也不让
            幻觉元数据落缓存（fail-closed，对话模型可随意换的前提）
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class JourneyEval:
    status: str  # pending / completed / failed / blocked
    issues: list[str] = field(default_factory=list)
    detail: str = ""


# instance_id → {journey_id: JourneyEval}（进程内瞬态：重启后随重新加载重建）
_ENTRIES: dict[str, dict[str, JourneyEval]] = {}
_LOCK = threading.Lock()

# 共享状态（Redis；仅保存状态摘要，不保存业务数据）
_SHARED_REDIS: Any = None
_SHARED_TTL = 86400
_KEY_PREFIX = "parlant:eval:status:"
_PERSIST_TASKS: set[asyncio.Task[Any]] = set()


def mark(instance_id: str, journey_id: str, status: str, issues: list[str] | None = None, detail: str = "") -> None:
    with _LOCK:
        _ENTRIES.setdefault(instance_id, {})[journey_id] = JourneyEval(status=status, issues=issues or [], detail=detail)


def mark_all_pending(instance_id: str, journey_ids: list[str]) -> None:
    with _LOCK:
        entry = _ENTRIES.setdefault(instance_id, {})
        for jid in journey_ids:
            entry[jid] = JourneyEval(status="pending")


def drop_instance(instance_id: str) -> None:
    with _LOCK:
        for key in [k for k in _ENTRIES if k == instance_id or k.startswith(f"{instance_id}#")]:
            _ENTRIES.pop(key, None)


def get_status(instance_id: str) -> dict:
    """server 门禁查询：ready = 全部旅程 completed（无旅程 = 就绪）+ 明细/汇总。

    未登记（实例未加载/未知）与已登记但无旅程必须区分：前者返回 loaded=False、
    ready=False，避免 LB 打到未加载实例的 pod 时返回 ready=True 误放行。
    """
    with _LOCK:
        known = instance_id in _ENTRIES
        journeys = {
            jid: {"status": e.status, "issues": e.issues, "detail": e.detail}
            for jid, e in _ENTRIES.get(instance_id, {}).items()
        }
    summary: dict[str, int] = {"pending": 0, "completed": 0, "failed": 0, "blocked": 0}
    for j in journeys.values():
        summary[j["status"]] = summary.get(j["status"], 0) + 1
    if not known:
        return {
            "agent_id": instance_id,
            "loaded": False,
            "ready": False,
            "journeys": {},
            "summary": summary,
            "detail": "instance_not_loaded",
        }
    ready = all(j["status"] == "completed" for j in journeys.values()) if journeys else True
    return {"agent_id": instance_id, "loaded": True, "ready": ready, "journeys": journeys, "summary": summary}


async def configure_shared_redis(redis_url: str, ttl_seconds: int = 86400) -> None:
    """初始化共享 eval_status 后端（Redis 不可用/未配置时仅用本地状态，记录告警）。"""
    global _SHARED_REDIS, _SHARED_TTL
    _SHARED_TTL = max(60, int(ttl_seconds))
    if not redis_url:
        return
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=3.0,
        )
        await client.ping()
    except Exception as exc:  # noqa: BLE001 - 共享状态不可用降级本地，不影响启动
        logger.warning("共享 eval_status Redis 不可用（降级本地状态）：%s: %s", type(exc).__name__, exc)
        return
    _SHARED_REDIS = client


async def close_shared_redis() -> None:
    global _SHARED_REDIS
    if _SHARED_REDIS is not None:
        try:
            await _SHARED_REDIS.aclose()
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭 eval_status Redis 失败：%s", exc)
        _SHARED_REDIS = None


def _local_payload(instance_id: str) -> dict[str, Any] | None:
    with _LOCK:
        if instance_id not in _ENTRIES:
            return None
        journeys = {
            jid: {"status": e.status, "issues": e.issues, "detail": e.detail}
            for jid, e in _ENTRIES.get(instance_id, {}).items()
        }
    return {"agent_id": instance_id, "loaded": True, "journeys": journeys}


async def persist_instance(instance_id: str) -> None:
    """把本地状态合并写入 Redis 共享键（非 pending 优先，避免 pending 覆盖完成态）。"""
    client = _SHARED_REDIS
    if client is None:
        return
    payload = _local_payload(instance_id)
    if payload is None:
        return
    try:
        existing = await _read_shared(instance_id)
        if existing:
            merged = {
                str(k): v
                for k, v in (existing.get("journeys") or {}).items()
                if isinstance(v, dict)
            }
            for jid, j in (payload.get("journeys") or {}).items():
                cur = merged.get(jid)
                if cur is None or _rank(j) >= _rank(cur):
                    merged[jid] = j
            payload = {"agent_id": instance_id, "loaded": True, "journeys": merged}
        await client.set(
            f"{_KEY_PREFIX}{instance_id}",
            json.dumps(payload, ensure_ascii=False),
            ex=_SHARED_TTL,
        )
    except Exception as exc:  # noqa: BLE001 - 状态共享失败不影响评估主链路
        logger.warning("persist eval_status 失败 instance=%s: %s: %s", instance_id, type(exc).__name__, exc)


def schedule_persist(instance_id: str) -> None:
    """有界后台持久化（失败仅告警；完成后自动回收 task 引用）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(persist_instance(instance_id))
    _PERSIST_TASKS.add(task)
    task.add_done_callback(_PERSIST_TASKS.discard)


async def drop_instance_shared(instance_id: str) -> None:
    client = _SHARED_REDIS
    if client is None:
        return
    try:
        keys = [f"{_KEY_PREFIX}{instance_id}"]
        # 草稿按 fingerprint 派生状态键也一并清理
        if instance_id.endswith("@draft"):
            try:
                async for k in client.scan_iter(match=f"{_KEY_PREFIX}{instance_id}#*", count=100):
                    keys.append(str(k))
            except Exception as exc:  # noqa: BLE001 - scan 失败仍清理基础键
                logger.warning("扫描草稿评估状态键失败 instance=%s: %s", instance_id, exc)
        await client.delete(*keys)
    except Exception as exc:  # noqa: BLE001
        logger.warning("删除共享 eval_status 失败 instance=%s: %s", instance_id, exc)


async def _read_shared(instance_id: str) -> dict[str, Any] | None:
    client = _SHARED_REDIS
    if client is None:
        return None
    try:
        raw = await client.get(f"{_KEY_PREFIX}{instance_id}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取共享 eval_status 失败 instance=%s: %s", instance_id, exc)
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def _rank(journey: dict[str, Any]) -> int:
    status = journey.get("status")
    if status == "pending":
        return 1
    if status in ("completed", "failed", "blocked"):
        return 2
    return 0


def _build_merged(instance_id: str, journeys: dict[str, dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, int] = {"pending": 0, "completed": 0, "failed": 0, "blocked": 0}
    for j in journeys.values():
        st = str(j.get("status") or "")
        summary[st] = summary.get(st, 0) + 1
    ready = all(j.get("status") == "completed" for j in journeys.values()) if journeys else True
    return {
        "agent_id": instance_id,
        "loaded": True,
        "ready": ready,
        "journeys": journeys,
        "summary": summary,
    }


def status_key(instance_id: str, draft_fingerprint: str = "") -> str:
    """草稿评估状态按 fingerprint 独立键（草稿变更后旧 completed 不误导新指纹门禁）。"""
    if instance_id.endswith("@draft") and draft_fingerprint:
        return f"{instance_id}#{draft_fingerprint}"
    return instance_id


async def get_status_shared(
    instance_id: str, *, status_key_override: str | None = None
) -> dict[str, Any]:
    """跨 pod 合并查询：本地状态 + Redis 共享状态（取进度较新的条目）。

    `status_key_override` 用于草稿按 fingerprint 隔离的状态键；返回的 agent_id 保持原实例 id。
    """
    lookup = status_key_override or instance_id
    local = get_status(lookup)
    local["agent_id"] = instance_id
    shared = await _read_shared(lookup)
    if not shared:
        return local
    merged: dict[str, dict[str, Any]] = {
        str(k): v for k, v in (shared.get("journeys") or {}).items() if isinstance(v, dict)
    }
    for jid, j in (local.get("journeys") or {}).items():
        existing = merged.get(jid)
        if existing is None or _rank(j) >= _rank(existing):
            merged[jid] = j
    loaded = bool(local.get("loaded") or shared.get("loaded"))
    if not loaded:
        return local
    return _build_merged(instance_id, merged)
