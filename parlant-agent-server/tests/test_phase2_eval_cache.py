"""Phase 2 server 共享评估缓存验收测试（MinIO 快照合并/校验/草稿过滤）。"""

from __future__ import annotations

import pytest

from app.services.eval_cache import EvalCacheError, EvalCacheService
from app.services.publish_lock import PublishLock


class _FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def get_bytes(self, bucket: str, key: str) -> bytes:
        try:
            return self.objects[(bucket, key)]
        except KeyError:
            err = Exception("NoSuchKey")
            err.response = {"Error": {"Code": "NoSuchKey"}}  # type: ignore[attr-defined]
            raise err

    def put_bytes(self, bucket: str, key: str, data: bytes, _ct: str = "") -> None:
        self.objects[(bucket, key)] = data


@pytest.mark.asyncio
async def test_eval_cache_snapshot_merge_and_draft_filter__AC_MPOD_16() -> None:
    storage = _FakeStorage()
    svc = EvalCacheService(storage, "eval-bucket", max_entries=10)  # type: ignore[arg-type]
    # 空快照
    snap = await svc.get_snapshot()
    assert snap["guidelines"] == [] and snap["journeys"] == []

    # 合并草稿条目被过滤；内容寻址条目按 id 幂等合并
    r1 = await svc.merge(
        guidelines=[{"id": "g1", "properties": {"a": 1}}, {"id": "draft:a1:fp:g9"}],
        journeys=[{"id": "j1", "node_properties": {}}],
    )
    assert r1["guidelines"] == 1 and r1["journeys"] == 1
    r2 = await svc.merge(guidelines=[{"id": "g1", "properties": {"a": 1}}, {"id": "g2"}], journeys=[])
    assert r2["guidelines"] == 2 and r2["checksum"] != r1["checksum"]
    snap2 = await svc.get_snapshot()
    assert [d["id"] for d in snap2["guidelines"]] == ["g1", "g2"]
    assert all(not d["id"].startswith("draft:") for d in snap2["guidelines"])

    # 非法条目/超上限校验
    with pytest.raises(EvalCacheError) as exc:
        await svc.merge(guidelines=[{"no_id": 1}], journeys=[])
    assert exc.value.status_code == 422
    with pytest.raises(EvalCacheError) as exc2:
        await svc.merge(guidelines=[{"id": f"g{i}"} for i in range(10)], journeys=[])
    assert exc2.value.status_code == 413


@pytest.mark.asyncio
async def test_eval_cache_merge_lock_conflict__AC_MPOD_16() -> None:
    """锁被占用时合并返回 409（不破坏已有快照）；合并成功后内存快照立即更新。"""
    storage = _FakeStorage()
    lock = PublishLock()  # 进程内锁
    svc = EvalCacheService(storage, "b", snapshot_lock=lock)  # type: ignore[arg-type]
    async with lock.hold("__eval_cache_snapshot__"):
        with pytest.raises(EvalCacheError) as exc:
            await svc.merge(guidelines=[{"id": "g1"}], journeys=[])
        assert exc.value.status_code == 409
    # 释放后可合并；随后 get_snapshot 直接命中内存缓存（无需再次读对象存储）
    r = await svc.merge(guidelines=[{"id": "g1"}], journeys=[])
    assert r["guidelines"] == 1
    snap = await svc.get_snapshot()
    assert [d["id"] for d in snap["guidelines"]] == ["g1"]
