"""AgentDefinitionRepository——Agent 定义层仓储（MongoDB `agent_definitions`）。

由 parlant-agent-server **独占写**（定义层归属），runtime 侧降级为被动接收推送 + 启动拉取。

collection 文档结构：
    { agent_id, version, status, definition, created_at, updated_at, created_by }
- status: draft | published | archived
- 多版本并存；每个 agent_id 至多一个 published（发布时把旧 published 置 archived）。
- definition 存完整定义 JSON（与 agent-definition.json 同构）。

连接句柄由 `databases.MongoConnection` 注入；索引/操作均属本仓储职责。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import DuplicateKeyError

from app.databases import MongoConnection

STATUS_DRAFT = "draft"
STATUS_PUBLISHED = "published"
STATUS_ARCHIVED = "archived"

_COLLECTION = "agent_definitions"
_POINTER_COLLECTION = "agent_published_pointers"

# 逻辑删除墓碑：所有对外读过滤器。deleted_at 为 null 或缺失都视为未删除（Mongo 语义）。
_NOT_DELETED = {"deleted_at": None}


class AgentDefinitionRepository:
    def __init__(self, mongo: MongoConnection) -> None:
        self._col: AsyncIOMotorCollection = mongo.database[_COLLECTION]
        self._pointers: AsyncIOMotorCollection = mongo.database[_POINTER_COLLECTION]

    async def ensure_indexes(self) -> None:
        await self._col.create_index([("agent_id", 1), ("version", 1)], unique=True)
        await self._col.create_index([("agent_id", 1), ("status", 1)])
        await self._pointers.create_index([("agent_id", 1)], unique=True)

    async def ensure_published_pointers(self) -> int:
        """幂等迁移：为存量 `status=published` 但无指针文档的 Agent 补 published 指针。"""
        created = 0
        cursor = self._col.find({"status": STATUS_PUBLISHED, **_NOT_DELETED})
        async for doc in cursor:
            agent_id = doc.get("agent_id")
            version = doc.get("version")
            if not agent_id or not version:
                continue
            try:
                await self._pointers.update_one(
                    {"agent_id": agent_id},
                    {
                        "$setOnInsert": {
                            "agent_id": agent_id,
                            "published_version": version,
                            "updated_at": datetime.now(UTC),
                        }
                    },
                    upsert=True,
                )
                created += 1
            except DuplicateKeyError:
                continue
        return created

    # ------------------------------------------------------------ 写
    async def save(
        self,
        agent_id: str,
        definition: dict[str, Any],
        version: str,
        created_by: str = "system",
        status: str = STATUS_DRAFT,
    ) -> dict[str, Any]:
        """保存（覆盖同版本）一个定义版本；同时清除逻辑删除墓碑（覆盖即视为恢复/重建）。"""
        now = datetime.now(UTC)
        await self._col.update_one(
            {"agent_id": agent_id, "version": version},
            {
                "$set": {
                    "status": status,
                    "definition": definition,
                    "created_by": created_by,
                    "updated_at": now,
                },
                "$unset": {"deleted_at": ""},  # 覆盖保存 = 重建/恢复，去掉墓碑
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        return {"agent_id": agent_id, "version": version, "status": status}

    async def set_status(self, agent_id: str, version: str, status: str) -> bool:
        """切换版本状态；发布时把同 agent 其它 published 置 archived。"""
        res = await self._col.update_one(
            {"agent_id": agent_id, "version": version},
            {"$set": {"status": status, "updated_at": datetime.now(UTC)}},
        )
        if status == STATUS_PUBLISHED:
            await self._col.update_many(
                {"agent_id": agent_id, "version": {"$ne": version}, "status": STATUS_PUBLISHED},
                {"$set": {"status": STATUS_ARCHIVED, "updated_at": datetime.now(UTC)}},
            )
        return res.matched_count > 0

    async def delete_version(self, agent_id: str, version: str) -> bool:
        """物理删除单个版本文档（清理多余 draft / 历史版本）。"""
        res = await self._col.delete_one({"agent_id": agent_id, "version": version})
        return res.deleted_count > 0

    async def delete_versions_by_status(
        self, agent_id: str, status: str, exclude_version: str | None = None
    ) -> int:
        """按状态批量删除（用于"每 agent 只有一个 draft"的归一化）。

        `exclude_version`：排除的槽位（保存草稿时传当前 draft 槽）——此前全删会把当前
        槽位文档一并删掉，repo.save 再 upsert 出全新文档，created_at/updated_at 每次
        保存都被重置为同一时刻（updated_at 看起来"从不更新"，创建时间也丢失）。
        """
        query: dict[str, Any] = {"agent_id": agent_id, "status": status}
        if exclude_version:
            query["version"] = {"$ne": exclude_version}
        res = await self._col.delete_many(query)
        return res.deleted_count

    async def delete_agent_all(self, agent_id: str) -> int:
        """物理彻底删除一个 agent 的全部版本——不可恢复（逻辑删除见 ``soft_delete_agent``）。"""
        res = await self._col.delete_many({"agent_id": agent_id})
        return res.deleted_count

    async def soft_delete_agent(self, agent_id: str) -> int:
        """逻辑删除一个 agent：给全部版本文档打 `deleted_at` 墓碑，定义保留在库、可恢复。"""
        res = await self._col.update_many(
            {"agent_id": agent_id},
            {"$set": {"deleted_at": datetime.now(UTC), "updated_at": datetime.now(UTC)}},
        )
        return res.matched_count

    async def exists(self, agent_id: str) -> bool:
        """该 agent_id 是否已有"未删除"的任意版本（create 查重用；逻辑删除后不算存在，可重建）。"""
        query = {"agent_id": agent_id, **_NOT_DELETED}
        return await self._col.count_documents(query, limit=1) > 0

    # ------------------------------------------------------------ 发布指针（多 pod 条件切换）
    async def get_published_version(self, agent_id: str) -> str | None:
        """读 published 指针；无指针文档时回退到 status=published 文档（兼容旧数据）。"""
        ptr = await self._pointers.find_one({"agent_id": agent_id})
        if ptr:
            return ptr.get("published_version")
        doc = await self._col.find_one(
            {"agent_id": agent_id, "status": STATUS_PUBLISHED, **_NOT_DELETED},
            sort=[("updated_at", -1)],
        )
        return doc.get("version") if doc else None

    async def switch_published_pointer(
        self,
        agent_id: str,
        expected_version: str | None,
        target_version: str,
    ) -> bool:
        """条件更新 published 指针（CAS）：仅当当前指针等于 expected_version 时才切到 target。

        成功时同步维护 definitions.status（target=published、其它 archived），保持旧 UI/查询兼容。
        返回 False 表示并发冲突（调用方应 409，不覆盖）。
        """
        now = datetime.now(UTC)
        if expected_version is None:
            pointer_filter: dict[str, Any] = {
                "agent_id": agent_id,
                "$or": [
                    {"published_version": None},
                    {"published_version": {"$exists": False}},
                ],
            }
        else:
            pointer_filter = {"agent_id": agent_id, "published_version": expected_version}

        res = await self._pointers.update_one(
            pointer_filter,
            {"$set": {"agent_id": agent_id, "published_version": target_version, "updated_at": now}},
        )
        switched = res.matched_count == 1
        if not switched and expected_version is None:
            try:
                await self._pointers.insert_one(
                    {"agent_id": agent_id, "published_version": target_version, "updated_at": now}
                )
                switched = True
            except DuplicateKeyError:
                switched = False
        if not switched and expected_version is not None:
            # 旧数据兼容：无指针文档（仅 status=published），首次切换时按状态文档校验后补建
            has_pointer = await self._pointers.find_one({"agent_id": agent_id})
            if has_pointer is None:
                current = await self._col.find_one(
                    {"agent_id": agent_id, "status": STATUS_PUBLISHED, **_NOT_DELETED}
                )
                if current and current.get("version") == expected_version:
                    try:
                        await self._pointers.insert_one(
                            {
                                "agent_id": agent_id,
                                "published_version": target_version,
                                "updated_at": now,
                            }
                        )
                        switched = True
                    except DuplicateKeyError:
                        switched = False
        if not switched:
            return False

        await self._col.update_one(
            {"agent_id": agent_id, "version": target_version},
            {"$set": {"status": STATUS_PUBLISHED, "updated_at": now}},
        )
        await self._col.update_many(
            {
                "agent_id": agent_id,
                "version": {"$ne": target_version},
                "status": STATUS_PUBLISHED,
            },
            {"$set": {"status": STATUS_ARCHIVED, "updated_at": now}},
        )
        return True

    # ------------------------------------------------------------ 读
    async def get(self, agent_id: str, version: str) -> dict[str, Any] | None:
        return await self._col.find_one({"agent_id": agent_id, "version": version, **_NOT_DELETED})

    async def get_published(self, agent_id: str) -> dict[str, Any] | None:
        version = await self.get_published_version(agent_id)
        if version:
            doc = await self._col.find_one(
                {"agent_id": agent_id, "version": version, **_NOT_DELETED}
            )
            if doc:
                return doc
        # 指针损坏/文档缺失兜底：退回 status=published
        return await self._col.find_one(
            {"agent_id": agent_id, "status": STATUS_PUBLISHED, **_NOT_DELETED}, sort=[("updated_at", -1)]
        )

    async def list_published(self) -> list[dict[str, Any]]:
        """全部 published 定义（供 runtime 启动拉取）。"""
        cursor = self._col.find({"status": STATUS_PUBLISHED, **_NOT_DELETED}).sort("updated_at", -1)
        return await cursor.to_list(length=500)

    async def list_others_latest(self, exclude_agent_id: str) -> list[dict[str, Any]]:
        """其它每个 agent 的最新定义（跨 Agent 定义层 id 冲突预检用）。

        取每个 agent 最新更新的一份定义（不限状态），返回 `[{"agent_id", "definition"}]`。
        """
        pipeline = [
            {"$match": {"agent_id": {"$ne": exclude_agent_id}, **_NOT_DELETED}},
            {"$sort": {"updated_at": -1}},
            {"$group": {"_id": "$agent_id", "latest": {"$first": "$$ROOT"}}},
        ]
        return [
            {"agent_id": g["_id"], "definition": g["latest"].get("definition", {})}
            async for g in self._col.aggregate(pipeline)
        ]

    async def list_versions(self, agent_id: str) -> list[dict[str, Any]]:
        cursor = self._col.find({"agent_id": agent_id, **_NOT_DELETED}).sort("updated_at", -1)
        return [
            {
                "version": d["version"],
                "status": d["status"],
                "created_by": d.get("created_by"),
                "created_at": d.get("created_at"),
                "updated_at": d.get("updated_at"),
            }
            for d in await cursor.to_list(length=100)
        ]

    @staticmethod
    def _select_listing_versions(
        docs: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """从某 agent 的全部版本文档选出列表展示用「最新定义」与 published。

        `set_status` 归档旧版本时会更新其 `updated_at`，不能按 updated_at 直接取 docs[0]
        （否则旧 archived 版本会覆盖新 published 的名称/描述）。优先级：draft > published > 其余最新。
        """
        published = next((d for d in docs if d.get("status") == STATUS_PUBLISHED), None)
        draft = next((d for d in docs if d.get("status") == STATUS_DRAFT), None)
        if draft is not None:
            return draft, published
        if published is not None:
            return published, published
        docs_sorted = sorted(
            docs,
            key=lambda d: d["updated_at"].isoformat() if d.get("updated_at") else "",
            reverse=True,
        )
        return docs_sorted[0], None

    async def list_agents(self) -> list[dict[str, Any]]:
        """列出全部 agent 及其当前 published/draft 版本概要。

        `name` 取最新版本定义里的 `agent.name`（侧栏下拉等 UI 展示用；旧定义
        可能缺失，回退 agent_id）。
        """
        pipeline = [
            {"$match": _NOT_DELETED},
            {"$sort": {"updated_at": -1}},
            {"$group": {"_id": "$agent_id", "docs": {"$push": "$$ROOT"}}},
        ]
        out = []
        async for grp in self._col.aggregate(pipeline):
            docs = grp["docs"]
            latest, published = self._select_listing_versions(docs)
            out.append(
                {
                    "agent_id": grp["_id"],
                    "name": (
                        latest.get("definition", {}).get("agent", {}).get("name")
                        or grp["_id"]
                    ),
                    "description": latest.get("definition", {}).get("agent", {}).get("description"),
                    "published_version": published["version"] if published else None,
                    "latest_version": latest["version"],
                    "latest_status": latest["status"],
                    "updated_at": latest.get("updated_at"),
                    # 组件统计：对「最新定义」（草稿优先，无草稿即已发布）计数，与首页卡片/详情展示一致
                    "summary": self._summary_counts(latest.get("definition") or {}),
                }
            )
        return out

    @staticmethod
    def _summary_counts(d: dict[str, Any]) -> dict[str, int]:
        """组件计数（与 services.agents 详情 summary 同语义；不含 relationship/observation/retriever）。"""
        journeys = (d.get("journeys") or {}).get("journeys") or []
        return {
            "guidelines": len((d.get("guidelines") or {}).get("guidelines") or []),
            "journeys": len(journeys),
            "states": sum(len(j.get("states") or []) for j in journeys),
            "variables": len((d.get("variables") or {}).get("variables") or []),
            "glossary": len((d.get("glossary") or {}).get("glossary") or []),
            "canned_responses": len((d.get("canned_responses") or {}).get("responses") or []),
            "tools": len((d.get("tools") or {}).get("tools") or []),
        }