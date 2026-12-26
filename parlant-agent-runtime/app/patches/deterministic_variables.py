"""ContextVariableStore 确定性变量 ID（多 pod / 多版本隔离，Phase 0）。

问题：Parlant `ContextVariableDocumentStore.create_variable` 通过 IdGenerator 每次
生成带计数后缀的 id（同进程重复创建同一变量会得到不同 id）；共享 Mongo 变量 store
在多 pod 重载/按需加载时会导致变量 id 漂移与客户值失配。

方案：按 `name + sorted(tags)` 计算确定性 id；创建时幂等：
- 已存在确定性 id：更新元数据、同步 tags，保留 values；
- 否则尝试按 name + 精确 tag 集合复用旧随机 id 变量（兼容存量数据，保留客户值）；
- 仍无：用确定性 id 创建变量与 tag 关联。

必须在 p.Server 装配前安装（`app.main.install_runtime_patches`）。
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import xxhash
from parlant.core.common import ItemNotFoundError, UniqueId, xxh3_checksum
from parlant.core.context_variables import (
    ContextVariable,
    ContextVariableDocumentStore,
    ContextVariableId,
)
from parlant.core.persistence.common import ObjectId
from parlant.core.tags import TagId
from parlant.core.tools import ToolId

from app.patches.patch_guard import assert_anchor

_PATCHED = False
_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def deterministic_variable_id(name: str, tags: Sequence[TagId] | None) -> ContextVariableId:
    """按变量名 + 排序 tag 集合生成 10 位确定性 id（与 Parlant id 字母表一致）。"""
    tag_key = ",".join(sorted(str(t) for t in (tags or [])))
    digest = xxhash.xxh3_128(f"{name}|{tag_key}".encode()).digest()
    b64 = base64.urlsafe_b64encode(digest).decode()
    value = "".join(c for c in b64 if c in _ALPHABET)[:10]
    if len(value) < 10:
        value = (xxhash.xxh3_128_hexdigest(f"{name}|{tag_key}".encode()) + "0" * 10)[:10]
    return ContextVariableId(value)


async def _create_variable_deterministic(
    self: Any,
    name: str,
    description: str | None = None,
    creation_utc: datetime | None = None,
    tool_id: ToolId | None = None,
    freshness_rules: str | None = None,
    tags: Sequence[TagId] | None = None,
) -> ContextVariable:
    """幂等创建/更新变量：确定性 id 优先，兼容旧随机 id（不丢客户值）。"""
    tag_list = list(tags or [])
    tag_set = {str(t) for t in tag_list}
    async with self._lock.writer_lock:
        det_id = deterministic_variable_id(name, tag_list)
        existing = await self._variable_collection.find_one(
            filters={"id": {"$eq": det_id}}
        )
        if existing is None:
            # 兼容存量随机 id：按 name + 精确 tag 集合匹配旧变量，保留其 id/values
            candidates = await self._variable_collection.find(
                filters={"name": {"$eq": name}}
            )
            for doc in candidates:
                assocs = await self._variable_tag_association_collection.find(
                    filters={"variable_id": {"$eq": doc["id"]}}
                )
                if {str(a["tag_id"]) for a in assocs} == tag_set:
                    existing = doc
                    break

        if existing is not None:
            existing_id = existing["id"]
            await self._variable_collection.update_one(
                filters={"id": {"$eq": existing_id}},
                params={
                    "name": name,
                    "description": description,
                    "tool_id": tool_id.to_string() if tool_id else None,
                    "freshness_rules": freshness_rules,
                },
            )
            assocs = await self._variable_tag_association_collection.find(
                filters={"variable_id": {"$eq": existing_id}}
            )
            existing_tags = {str(a["tag_id"]) for a in assocs}
            for tag_id in tag_list:
                if str(tag_id) in existing_tags:
                    continue
                assoc_id = ObjectId(
                    self._id_generator.generate(xxh3_checksum(f"{existing_id}{tag_id}"))
                )
                await self._variable_tag_association_collection.insert_one(
                    document={
                        "id": assoc_id,
                        "version": self.VERSION.to_string(),
                        "creation_utc": datetime.now(UTC).isoformat(),
                        "variable_id": existing_id,
                        "tag_id": tag_id,
                    }
                )
            for assoc in assocs:
                if str(assoc["tag_id"]) not in tag_set:
                    await self._variable_tag_association_collection.delete_one(
                        filters={"id": {"$eq": assoc["id"]}}
                    )
            doc = await self._variable_collection.find_one(
                filters={"id": {"$eq": existing_id}}
            )
            if doc is None:
                raise ItemNotFoundError(item_id=UniqueId(str(existing_id)))
            return await self._deserialize_context_variable(context_variable_document=doc)

        creation_utc = creation_utc or datetime.now(UTC)
        variable = ContextVariable(
            id=det_id,
            name=name,
            description=description,
            creation_utc=creation_utc,
            tool_id=tool_id,
            freshness_rules=freshness_rules,
            tags=tag_list,
        )
        await self._variable_collection.insert_one(
            document=self._serialize_context_variable(variable)
        )
        for tag_id in tag_list:
            await self._variable_tag_association_collection.insert_one(
                document={
                    "id": ObjectId(
                        self._id_generator.generate(xxh3_checksum(f"{det_id}{tag_id}"))
                    ),
                    "version": self.VERSION.to_string(),
                    "creation_utc": datetime.now(UTC).isoformat(),
                    "variable_id": det_id,
                    "tag_id": tag_id,
                }
            )
        return variable


def install_deterministic_variable_ids() -> None:
    """幂等安装：替换 `ContextVariableDocumentStore.create_variable`。"""
    global _PATCHED
    if _PATCHED:
        return
    assert_anchor(
        ContextVariableDocumentStore,
        "create_variable",
        patch="deterministic-variable-ids",
        hint="上游若已支持显式变量 id/幂等创建，可改为直接传 id 并删除本 patch。",
    )
    ContextVariableDocumentStore.create_variable = _create_variable_deterministic  # type: ignore[method-assign]
    _PATCHED = True
