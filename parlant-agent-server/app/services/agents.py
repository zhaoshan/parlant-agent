"""Agent 元数据服务：定义 CRUD / 版本 / 发布编排（server 独占写定义层）。

- 校验：当前只做**轻量结构校验**（有 agent.id/version）；深度校验由 runtime 在
  load 时兜底（422 透传）。`agent-definition.json` 的 pydantic 模型抽共享包
  （server/runtime/web 三方共用）留待阶段4 前落地（见 plan 阶段3 任务 3.2）。
- 发布链路：取目标版本定义 -> RuntimeClient.load_agent 推送 runtime 热加载
  -> 成功才 set_status(published)（旧 published 自动置 archived）；
  runtime 加载失败抛 PublishError（不改状态）。
"""

from __future__ import annotations

import logging
import time
from typing import Any, ClassVar

import httpx

from app.boundary import RuntimeClient
from app.config import get_settings
from app.repository import (
    STATUS_ARCHIVED,
    STATUS_DRAFT,
    STATUS_PUBLISHED,
    AgentDefinitionRepository,
)
from app.services.instance_ids import instance_id_for, versioned_definition
from app.services.publish_lock import PublishLock, PublishLockError

logger = logging.getLogger(__name__)

DEFAULT_VERSION = "1.0.0"


class PublishError(Exception):
    """发布/回滚失败（runtime 加载失败等），携带 HTTP 状态与详情。"""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class AgentDefinitionService:
    def __init__(
        self,
        agent_repo: AgentDefinitionRepository,
        runtime_client: RuntimeClient,
        *,
        publish_lock: PublishLock | None = None,
    ) -> None:
        self._repo = agent_repo
        self._runtime = runtime_client
        self._publish_lock = publish_lock or PublishLock()

    # ------------------------------------------------------------ 校验（轻量）
    @staticmethod
    def _extract_identity(data: dict[str, Any]) -> tuple[str, str]:
        """轻量结构校验：要求顶层有 agent.id（version 缺省 1.0.0）。"""
        agent = data.get("agent")
        if not isinstance(agent, dict) or not agent.get("id"):
            raise ValueError("定义缺少 agent.id")
        return str(agent["id"]), str(agent.get("version") or DEFAULT_VERSION)

    # 定义层提供、进引擎**全局**存储的实体 id（多 Agent 必须全局唯一；@draft 实例虽由
    # loader 加后缀隔离，published 无后缀直接进全局存储）。variable/glossary/canned
    # 的 id 由 SDK 随机生成、tool 按名注册（同名视为复用），均不在此预检范围。
    _ID_KIND_LABELS: ClassVar[dict[str, str]] = {
        "journey": "journey id (jny_*)",
        "state": "state id (sta_*)",
        "guideline": "guideline id (gdl_*)",
        "observation": "observation id (obs_*)",
    }

    @classmethod
    def _extract_definition_ids(cls, data: dict[str, Any]) -> dict[str, set[str]]:
        """提取定义层提供的全局存储 id：journey / state / guideline / observation。"""
        def _ids(section: str, key: str) -> set[str]:
            items = (data.get(section) or {}).get(key) or []
            return {str(i["id"]) for i in items if isinstance(i, dict) and i.get("id")}

        def _ids_from(items: Any) -> set[str]:
            return {str(i["id"]) for i in items or [] if isinstance(i, dict) and i.get("id")}

        journeys = _ids("journeys", "journeys")
        states: set[str] = set()
        for j in (data.get("journeys") or {}).get("journeys") or []:
            states |= _ids_from(j.get("states"))
        return {
            "journey": journeys,
            "state": states,
            "guideline": _ids("guidelines", "guidelines"),
            "observation": _ids("observations", "observations"),
        }

    async def _check_cross_agent_id_conflicts(self, agent_id: str, data: dict[str, Any]) -> None:
        """跨 Agent 定义层 id 冲突预检（导入即报错）。

        journey/state/guideline/observation 进引擎全局存储，多 Agent 必须全局唯一；
        加载器在发布/热加载时也会兜底拦截（撞号报错），这里把报错提前到导入/save。
        """
        mine = self._extract_definition_ids(data)
        others = await self._repo.list_others_latest(agent_id)
        by_kind: dict[str, list[tuple[str, str]]] = {}
        for other in others:
            theirs = self._extract_definition_ids(other["definition"])
            for kind, ids in mine.items():
                for x in sorted(ids):
                    if x in theirs[kind]:
                        by_kind.setdefault(kind, []).append((x, other["agent_id"]))
        if not by_kind:
            return
        parts = [
            f"{self._ID_KIND_LABELS[kind]}[{', '.join(x for x, _ in v)}] 已被 Agent '{v[0][1]}' 使用"
            for kind, v in by_kind.items()
        ]
        raise ValueError(
            "定义层 id 与现有 Agent 冲突（进引擎全局存储，须全局唯一）："
            + "；".join(parts)
            + "。请改用全局唯一 id（建议带 agent 专属前缀）后重新保存。"
        )

    # ------------------------------------------------------------ 写
    DRAFT_VERSION = "draft"  # 草稿固定槽位（每 agent 一个）

    async def save(
        self,
        data: dict[str, Any],
        created_by: str = "api",
        strict: bool = False,
    ) -> dict[str, Any]:
        """保存为草稿：固定落到 `draft` 槽位，并清理其它 draft —— 保证每 agent 只有一个草稿。

        `strict=True`（创建 Agent 专用）：agent_id 已存在则拒绝（本端点同时被「构建保存草稿」
        复用，故查重只在创建路径开启，避免误伤对既有 agent 的草稿更新）。
        """
        agent_id, _ = self._extract_identity(data)
        if strict and await self._repo.exists(agent_id):
            raise ValueError(f"agent_id '{agent_id}' 已存在，不能重复创建")
        await self._check_cross_agent_id_conflicts(agent_id, data)
        # 归一化：只删历史遗留的其它 draft 文档，保留当前槽位原地更新——
        # 全删会让 repo.save 重建文档，created_at 被每次保存重置、updated_at 恒等于 created_at
        await self._repo.delete_versions_by_status(agent_id, STATUS_DRAFT, exclude_version=self.DRAFT_VERSION)
        return await self._repo.save(agent_id, data, self.DRAFT_VERSION, created_by=created_by,
                                     status=STATUS_DRAFT)

    # ------------------------------------------------------------ 读
    async def list_agents(self) -> list[dict[str, Any]]:
        """列表：`loaded` 表示“存在 published 版本、可由任意 pod 按需加载服务”。

        多 pod/Service DNS 下不再查询 runtime `list_loaded`（仅单 pod 诊断，LB 下会误判）；
        `list_loaded` 也不再参与任何加载/卸载/覆盖决策。
        """
        infos = await self._repo.list_agents()
        return [{**info, "loaded": bool(info.get("published_version"))} for info in infos]

    async def get(self, agent_id: str, version: str | None = None) -> dict[str, Any] | None:
        """取定义详情；`version` 指定时取该版本（版本对比/diff 用），缺省取 published（无则最新）。"""
        doc = (
            await self._repo.get(agent_id, version)
            if version
            else await self._repo.get_published(agent_id) or await self._latest(agent_id)
        )
        if not doc:
            return None
        d = doc["definition"]
        return {
            "agent_id": agent_id,
            "version": doc["version"],
            "status": doc["status"],
            "loaded": doc.get("status") == STATUS_PUBLISHED,
            "summary": {
                "guidelines": len(d.get("guidelines", {}).get("guidelines", [])),
                "journeys": len(d.get("journeys", {}).get("journeys", [])),
                "states": sum(
                    len(j.get("states", [])) for j in d.get("journeys", {}).get("journeys", [])
                ),
                "variables": len(d.get("variables", {}).get("variables", [])),
                "glossary": len(d.get("glossary", {}).get("glossary", [])),
                "canned_responses": len(d.get("canned_responses", {}).get("responses", [])),
                "tools": len(d.get("tools", {}).get("tools", [])),
            },
            "definition": d,
        }

    async def list_versions(self, agent_id: str) -> list[dict[str, Any]]:
        return await self._repo.list_versions(agent_id)

    # ------------------------------------------------------------ 发布 / 回滚 / 停用
    async def publish(self, agent_id: str, version: str | None = None) -> dict[str, Any]:
        """发布当前草稿：发布锁 + 版本化实例 load(wait_eval) + 条件切 published 指针。

        流程：获取按 agent 的发布锁 → 取 draft 槽 → 定目标版本 → 推
        `{agent_id}@{target}` 到 runtime（任意 pod，Service DNS）同步等待评估 →
        条件更新 Mongo published 指针（失败 409 不切指针）→ 清空草稿槽。
        """
        try:
            async with self._publish_lock.hold(agent_id):
                return await self._publish_locked(agent_id, version)
        except PublishLockError as exc:
            raise PublishError(exc.status_code, exc.detail) from exc

    async def _publish_locked(self, agent_id: str, version: str | None) -> dict[str, Any]:
        doc = await self._repo.get(agent_id, self.DRAFT_VERSION)
        if not doc:
            doc = await self._latest_draft(agent_id)  # 兼容：迁移前残留在其它版本号的草稿
        if not doc:
            raise PublishError(404, f"agent '{agent_id}' 没有草稿可发布")

        if version:
            target = version
            if await self._repo.get(agent_id, target):
                raise PublishError(409, f"版本 '{target}' 已存在")
        else:
            published = await self._repo.get_published(agent_id)
            target = self._next_version((published or {}).get("version"))
        expected_version = (await self._repo.get_published(agent_id) or {}).get("version")
        target_existed = await self._repo.get(agent_id, target) is not None

        definition = dict(doc["definition"])
        definition.setdefault("agent", {})["version"] = target
        instance_id = instance_id_for(agent_id, target)
        runtime_def = versioned_definition(definition, agent_id, target)

        resp = await self._load_ready(agent_id, instance_id, runtime_def)
        await self._repo.save(
            agent_id, definition, target, created_by="api", status=STATUS_ARCHIVED
        )
        switched = await self._repo.switch_published_pointer(agent_id, expected_version, target)
        if not switched:
            if not target_existed:
                await self._repo.delete_version(agent_id, target)
            raise PublishError(409, f"Agent '{agent_id}' 发布指针已被并发更新，请重试")
        await self._repo.delete_version(agent_id, self.DRAFT_VERSION)
        return {
            "agent_id": agent_id,
            "version": target,
            "instance_id": instance_id,
            "loaded_agent": resp["loaded_agent"],
        }

    async def rollback(self, agent_id: str, version: str) -> dict[str, Any]:
        """回滚到历史版本：发布锁 + 版本化实例 load(wait_eval) + 条件切指针。"""
        try:
            async with self._publish_lock.hold(agent_id):
                doc = await self._repo.get(agent_id, version)
                if not doc:
                    raise PublishError(404, f"agent '{agent_id}' 版本 '{version}' 不存在")
                expected_version = (await self._repo.get_published(agent_id) or {}).get("version")
                instance_id = instance_id_for(agent_id, version)
                runtime_def = versioned_definition(doc["definition"], agent_id, version)
                resp = await self._load_ready(agent_id, instance_id, runtime_def)
                switched = await self._repo.switch_published_pointer(agent_id, expected_version, version)
                if not switched:
                    raise PublishError(409, f"Agent '{agent_id}' 发布指针已被并发更新，请重试")
                await self._repo.delete_version(agent_id, self.DRAFT_VERSION)
                return {
                    "agent_id": agent_id,
                    "version": version,
                    "instance_id": instance_id,
                    "loaded_agent": resp["loaded_agent"],
                }
        except PublishLockError as exc:
            raise PublishError(exc.status_code, exc.detail) from exc

    async def unload(self, agent_id: str) -> bool:
        resp = await self._runtime.unload_agent(agent_id)
        return bool(resp.get("unloaded"))

    async def delete_version(self, agent_id: str, version: str) -> dict[str, Any]:
        """物理删除单个版本文档（清理多余 draft / 历史版本）；不允许删当前 published。"""
        doc = await self._repo.get(agent_id, version)
        if not doc:
            return {"deleted": False, "agent_id": agent_id, "version": version}
        if doc["status"] == STATUS_PUBLISHED:
            return {
                "deleted": False,
                "agent_id": agent_id,
                "version": version,
                "error": "不能删除当前已发布版本，请先发布其它版本或归档",
            }
        ok = await self._repo.delete_version(agent_id, version)
        return {"deleted": ok, "agent_id": agent_id, "version": version}

    async def delete_agent(self, agent_id: str) -> dict[str, Any]:
        """逻辑删除（设置页「删除当前 Agent」）：卸载运行时实体 + 给定义层打 `deleted_at` 墓碑。

        定义**保留在 Mongo、可恢复**，只是从列表/查询中隐藏；服务端 `strict` 创建视其为不存在。
        """
        # 多 pod 下不再随机调某个 pod unload（可能卸载到其它副本/误伤）；按需加载实例
        # 由 LRU/显式控制面处理，逻辑删除只隐藏定义层。
        matched = await self._repo.soft_delete_agent(agent_id)
        return {"agent_id": agent_id, "deleted": True, "soft": True, "versions_marked": matched}

    # ------------------------------------------------------------ 内部
    async def _latest_draft(self, agent_id: str) -> dict[str, Any] | None:
        """找任意 draft 状态的版本（兼容迁移前残留在其它版本号的草稿）。"""
        for v in await self._repo.list_versions(agent_id):
            if v.get("status") == STATUS_DRAFT:
                return await self._repo.get(agent_id, v["version"])
        return None

    @staticmethod
    def _next_version(current: str | None) -> str:
        """从当前已发布版本递增 patch（major.minor.patch）；无则 1.0.0。"""
        if not current:
            return "1.0.0"
        try:
            parts = [int(p) for p in str(current).split(".")[:3]]
            parts += [0] * (3 - len(parts))
        except ValueError:
            return "1.0.0"
        parts[2] += 1
        return ".".join(str(n) for n in parts)

    @staticmethod
    def _assert_eval_ready(resp: dict[str, Any]) -> None:
        status = resp.get("eval_status")
        if isinstance(status, dict) and status.get("ready") is False:
            journeys = status.get("journeys") or {}
            parts = [
                f"{jid}:{info.get('status')}"
                for jid, info in journeys.items()
                if isinstance(info, dict) and info.get("status") != "completed"
            ]
            detail = "；".join(parts) or str(status.get("detail") or "评估未就绪")
            raise PublishError(422, f"评估未通过/被阻止：{detail}")

    async def _load_ready(
        self, agent_id: str, instance_id: str, definition: dict[str, Any]
    ) -> dict[str, Any]:
        """推送到任意 runtime pod 同步等待评估，校验 ready 并记录 eval_wait_ms。"""
        started = time.monotonic()
        try:
            resp = await self._runtime.load_agent(instance_id, definition, wait_eval=True)
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:400] if exc.response is not None else str(exc)
            raise PublishError(exc.response.status_code if exc.response else 500, detail) from exc
        except httpx.HTTPError as exc:
            raise PublishError(500, f"runtime 不可达：{exc}") from exc
        elapsed = time.monotonic() - started
        settings = get_settings()
        warn_after = float(getattr(settings, "publish_eval_warn_seconds", 60.0) or 60.0)
        if elapsed > warn_after:
            logger.warning(
                "[publish] 评估等待耗时较长 agent=%s instance=%s eval_wait_ms=%.0f",
                agent_id,
                instance_id,
                elapsed * 1000,
            )
        self._assert_eval_ready(resp)
        return resp

    async def _resolve(self, agent_id: str, version: str | None) -> dict[str, Any] | None:
        if version:
            return await self._repo.get(agent_id, version)
        return await self._repo.get_published(agent_id) or await self._latest(agent_id)

    async def _latest(self, agent_id: str) -> dict[str, Any] | None:
        versions = await self._repo.list_versions(agent_id)
        if not versions:
            return None
        return await self._repo.get(agent_id, versions[0]["version"])