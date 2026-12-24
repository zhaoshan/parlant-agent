"""会话代理服务（阶段3.3+）：转发 Parlant 会话 REST + SSE 透传 + MySQL 台账/消息历史写入。

定位（对照 plan 阶段3 任务 3.3/3.4/3.9 与 docs/06-dev-process/01/09）：
- runtime（Parlant REST）是**会话/事件事实源**；本服务只是代理 + 用户维度索引。
- 创建会话：转发 `POST /sessions`，成功后往 MySQL `user_sessions` 落一行（3.4 闭环）。
- **消息级历史（session_messages，3.9 增强）**：用户提问记一条、Agent 每次回复记一条；
  流式输出"首条插入、完成更新"（幂等 upsert 按 session_id+message_id）；前端生成的
  request_id 供同一次提问的用户消息 + Agent 多条回复共用。
- 发消息/SSE：原样转发/透传；SSE 透传侧**旁路解析** ai_agent 消息事件落库（含 trace_id）。
- 按用户查会话列表：读 MySQL 台账（web /sessions 页 3.10）。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import HTTPException

from app.boundary import RuntimeClient
from app.repository import (
    AgentDefinitionRepository,
    SessionMessageRepository,
    UserSessionRepository,
)
from app.utils.log_format import log_info, log_warning


class SessionService:
    def __init__(
        self,
        runtime: RuntimeClient,
        session_repo: UserSessionRepository,
        message_repo: SessionMessageRepository | None = None,
        agent_repo: AgentDefinitionRepository | None = None,
    ) -> None:
        self._runtime = runtime
        self._repo = session_repo
        self._msg_repo = message_repo
        self._agent_repo = agent_repo
        # session_id -> 前端生成的最新 request_id（SSE 侧给 Agent 回复共用）
        self._pending_requests: dict[str, str] = {}
        self._agent_names: dict[str, str] = {}  # agent_id -> name（惰性缓存）
        # 草稿试跑实例管理（@draft 独立实例）
        self._draft_loaded: dict[str, str] = {}  # {agent_id}@draft -> 已加载时的草稿定义指纹
        self._draft_sessions: dict[str, str] = {}  # draft 会话 session_id -> 归属 agent_id

    # ------------------------------------------------------------ 客户（代理）
    async def create_customer(
        self,
        name: str,
        customer_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """幂等创建客户：customer_id 已存在则返回现有记录（模拟对话弹窗复用已有客户）。"""
        if customer_id:
            try:
                existing = await self._runtime.list_customers()
                hit = next((c for c in existing if c.get("id") == customer_id), None)
                if hit:
                    return hit
            except Exception:  # noqa: BLE001 - 列表查询失败不阻断创建
                pass
        try:
            return await self._runtime.create_customer(name, customer_id, metadata, tags)
        except httpx.HTTPStatusError as exc:
            # 并发/竞态兜底：恰好同时创建同 id 时，已存在则返回现有
            if exc.response is not None and "already exists" in exc.response.text:
                try:
                    existing = await self._runtime.list_customers()
                    hit = next(
                        (c for c in existing if customer_id and c.get("id") == customer_id),
                        None,
                    )
                    if hit:
                        return hit
                except Exception:  # noqa: BLE001
                    pass
            raise

    async def list_customers(self) -> list[dict[str, Any]]:
        return await self._runtime.list_customers()

    # ------------------------------------------------------------ 会话（代理 + 台账）
    DRAFT_SUFFIX = "@draft"

    async def create_session(
        self,
        agent_id: str,
        customer_id: str,
        user_id: str | None = None,
        title: str | None = None,
        source: str = "online",
        mode: str = "published",
        variables: dict[str, Any] | None = None,
        deployment_id: str | None = None,
    ) -> dict[str, Any]:
        """转发 runtime 建会话；支持草稿试跑（mode=draft → 独立 @draft 实例，不影响线上）。

        会话实际绑定 agent_instance_id（线上=agent_id；草稿={agent_id}@draft），
        台账记录 agent_version/agent_status 以便校验"变更是否生效"。

        `variables`（可选）：按变量**名**做客户维度覆盖（key=customer.id，覆盖 journey/Agent
        构建默认值）。在实例就绪（草稿已加载 / 线上已加载）后、建会话前写入 runtime ——
        保证覆盖落在本次会话绑定的实例上；任何覆盖失败不阻断会话创建，结果并入响应。
        """
        if mode == "draft":
            # 1) 确保草稿实例已按最新 draft 定义加载（独立实例，线上实体不动）
            await self._ensure_draft_instance(agent_id)
            instance_id = f"{agent_id}{self.DRAFT_SUFFIX}"
            version, status = "draft", "draft"
        else:
            instance_id = agent_id
            version = await self._published_version(agent_id)
            status = "published"
            # 启动零预加载后，首次建会话需确保 published agent 已加载进 runtime
            # （parlant create_session 会 read_agent，未加载抛 ItemNotFoundError）
            await self._ensure_published_instance(agent_id)
        # 模拟对话门禁（2026-11 评估管线加固）：版本实例的旅程评估未就绪（评估中/失败/
        # 被模型护栏阻止）时拒绝建会话——分叉条件表缺失会让旅程静默卡死（10-21 投顾
        # 卡节点 3 事故）。仅拦截 simulate；online 线上不拦（避免评估抖动影响真实用户，
        # 退化由 eval_quality 质检告警暴露）。
        if source == "simulate":
            await self._assert_eval_ready(instance_id)
        # 1.5) 变量覆盖（可选；best-effort，实例未加载/变量名缺失都不阻断建会话）
        overrides: dict[str, Any] | None = None
        if variables:
            try:
                overrides = await self._runtime.override_variables(
                    instance_id, customer_id, variables
                )
            except Exception as exc:  # noqa: BLE001 - 覆盖失败不阻断会话创建
                overrides = {"error": f"变量覆盖失败：{exc}"}
        # 2) 绑定实例建会话
        session = await self._runtime.create_session(instance_id, customer_id, title)
        # 3) 落台账（记录实例/版本/状态 + 初始变量生效快照）
        ledger = None
        try:
            ledger = await self._repo.create(
                user_id=user_id or customer_id,
                session_id=session["id"],
                agent_id=agent_id,
                agent_instance_id=instance_id,
                agent_version=version,
                agent_status=status,
                title=session.get("title") or title,
                source=source,
                initial_variables=await self._build_initial_variables(agent_id, mode, version, variables),
                deployment_id=deployment_id,
            )
            if mode == "draft":
                self._draft_sessions[session["id"]] = agent_id
        except Exception as exc:  # noqa: BLE001 - 台账失败不应阻断会话
            ledger = {"error": f"台账写入失败：{exc}"}
        out: dict[str, Any] = {"session": session, "ledger": ledger}
        if overrides:
            out["variable_overrides"] = overrides
        return out

    async def _published_version(self, agent_id: str) -> str | None:
        try:
            doc = await self._agent_repo.get_published(agent_id)
            return doc.get("version") if doc else None
        except Exception:  # noqa: BLE001
            return None

    async def _build_initial_variables(
        self,
        agent_id: str,
        mode: str,
        version: str | None,
        overrides: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """会话发起时的变量生效初始快照：`{变量名: {"value": 生效值, "source": "override"|"default"}}`。

        生效值 = 弹窗覆盖（override，记修改后值）；未改 → Agent 构建默认（default）。
        定义取当前生效版本：draft 模式→草稿定义；published→已发布定义；取不到/无变量返回 None。
        快照失败不阻断建会话（best-effort）。
        """
        if not self._agent_repo:
            return None
        try:
            doc = (
                await self._agent_repo.get(agent_id, "draft")
                if mode == "draft"
                else await self._agent_repo.get_published(agent_id)
            )
            if not doc:
                return None
            def_vars = ((doc.get("definition") or {}).get("variables") or {}).get("variables") or []
            snapshot: dict[str, Any] = {}
            overrides = overrides or {}
            for v in def_vars:
                name = v.get("name")
                if not name:
                    continue
                snapshot[name] = (
                    {"value": overrides[name], "source": "override"}
                    if name in overrides
                    else {"value": v.get("default_value"), "source": "default"}
                )
            # 兜底：弹窗里可能有定义之外的变量名（标 override 记录）
            for name, value in overrides.items():
                if name not in snapshot:
                    snapshot[name] = {"value": value, "source": "override"}
            return snapshot or None
        except Exception as exc:  # noqa: BLE001 - 快照失败不阻断建会话
            log_warning(logging.getLogger(__name__), "session-service", f"初始变量快照失败 agent={agent_id}: {type(exc).__name__} {exc}")
            return None

    # ------------------------------------------------------------ 草稿实例管理
    async def _ensure_draft_instance(self, agent_id: str) -> None:
        """按**最新** draft 定义以 `{agent_id}@draft` 独立实例加载进 runtime。

        幂等 + **草稿变更感知**：每次新建草稿会话都比对当前草稿定义的内容指纹；
        若与已加载实例的指纹不同（Agent 构建里改过并保存），则重载最新草稿，
        确保新草稿会话用的运行时 Agent 是编辑后的最新版，而非编辑前的旧实例。
        局限：@draft 是共享实例（per agent），重载会影响仍在进行的旧草稿会话的后续消息。
        """
        instance_id = f"{agent_id}{self.DRAFT_SUFFIX}"
        # 取最新 draft 定义
        doc = None
        if self._agent_repo:
            versions = await self._agent_repo.list_versions(agent_id)
            for v in versions:
                if v.get("status") == "draft":
                    doc = await self._agent_repo.get(agent_id, v["version"])
                    break
        if not doc:
            raise ValueError(f"agent '{agent_id}' 没有草稿定义可试跑")
        definition = dict(doc["definition"])
        # 内容指纹（同一版本号被重复保存草稿时内容也会变，用定义 JSON 指纹而非版本号）
        import hashlib
        import json as _json

        fingerprint = hashlib.sha256(
            _json.dumps(definition, sort_keys=True, ensure_ascii=False, default=str).encode()
        ).hexdigest()
        # 复用缓存前先向 runtime 确认真实加载状态：runtime 重启会清空 @draft（transient 存储），
        # 若只靠本地指纹缓存判断，会误以为实例还在而跳过加载 → 绑定 @draft 建会话 404。
        loaded_in_runtime = False
        try:
            loaded_in_runtime = instance_id in {
                a.get("agent_id") for a in (await self._runtime.list_loaded()).get("agents", [])
            }
        except Exception:  # noqa: BLE001 - 查不到则按未加载处理（走 load，失败会显式抛）
            loaded_in_runtime = False
        if loaded_in_runtime and self._draft_loaded.get(instance_id) == fingerprint:
            return  # 实例确实在 runtime 且草稿未变，复用
        # 关键：后缀 id 作为独立实体加载（registry.load 按 definition.agent.id 建实体）
        suffixed = dict(definition)
        suffixed.setdefault("agent", {})["id"] = instance_id
        await self._runtime.load_agent(instance_id, suffixed)
        self._draft_loaded[instance_id] = fingerprint

    async def _ensure_published_instance(self, agent_id: str) -> None:
        """确保 published agent 已在 runtime 加载（未加载则按最新 published 定义补加载）。

        背景（2026-10-21）：runtime 启动改为**零预加载**（HTTP ready 后后台加载），且
        runtime 重启会清空 transient 的已加载实体——首次建会话/发消息时 agent 可能尚未
        加载。parlant `app_modules.sessions.create` 会 `read_agent`，未加载则
        ItemNotFoundError。此处幂等：已加载直接返回；未加载从定义层取最新 published
        定义推给 runtime。加载失败**显式抛出**（建会话需要 agent，失败应阻断而非静默）。
        """
        if not self._agent_repo:
            raise ValueError(f"agent '{agent_id}' 无定义层可加载（agent_repo 未配置）")
        loaded_in_runtime = False
        try:
            loaded_in_runtime = agent_id in {
                a.get("agent_id")
                for a in (await self._runtime.list_loaded()).get("agents", [])
            }
        except Exception:  # noqa: BLE001 - 查不到则按未加载处理（走 load，失败会显式抛）
            loaded_in_runtime = False
        if loaded_in_runtime:
            return
        doc = await self._agent_repo.get_published(agent_id)
        if not doc:
            raise ValueError(f"agent '{agent_id}' 没有已发布定义可加载")
        definition = dict(doc["definition"])
        await self._runtime.load_agent(agent_id, definition)

    async def _assert_eval_ready(self, instance_id: str) -> None:
        """模拟对话门禁：实例旅程评估全部 completed 才放行，否则 409 列出拦截原因。"""
        try:
            st = await self._runtime.eval_status(instance_id)
        except Exception as exc:  # noqa: BLE001 - 状态查询失败降级放行，不阻断模拟
            log_warning(logging.getLogger(__name__), "session-service", f"评估状态查询失败（降级放行）{instance_id}: {exc}")
            return
        if st.get("ready", True):
            return
        journeys = st.get("journeys") or {}
        parts: list[str] = []
        for status, label in (("pending", "评估中"), ("failed", "评估失败"), ("blocked", "被模型护栏阻止")):
            n = sum(1 for v in journeys.values() if v.get("status") == status)
            if n:
                parts.append(f"{n} 个旅程{label}")
        hint = ""
        if any(v.get("status") == "blocked" for v in journeys.values()):
            hint = "；当前模型未通过评估验证——请切回 SiliconFlow DeepSeek-V4-Flash 或预热 evaluation_cache"
        elif any(v.get("status") == "pending" for v in journeys.values()):
            hint = "；评估仍在后台进行，请稍后重试"
        raise HTTPException(
            status_code=409,
            detail=f"该版本评估未就绪，暂不能发起模拟对话：{'、'.join(parts)}{hint}",
        )

    async def eval_status(self, agent_id: str, mode: str = "published") -> dict[str, Any]:
        """评估就绪状态查询（前端模拟弹窗轮询，2026-11 评估管线加固）。

        先确保实例已加载（草稿含指纹比对——草稿变更会触发重载重新评估），再查 runtime
        逐旅程状态；任何环节失败返回 ready=False + error 而非 500（轮询友好）。
        """
        instance_id = f"{agent_id}{self.DRAFT_SUFFIX}" if mode == "draft" else agent_id
        try:
            if mode == "draft":
                await self._ensure_draft_instance(agent_id)
            else:
                await self._ensure_published_instance(agent_id)
            return await self._runtime.eval_status(instance_id)
        except Exception as exc:  # noqa: BLE001 - 轮询查询永不 500
            return {"agent_id": instance_id, "ready": False, "journeys": {}, "error": str(exc)}

    async def _release_draft_instance(self, agent_id: str) -> None:
        """无活跃草稿会话时立即卸载 @draft 实例。"""
        instance_id = f"{agent_id}{self.DRAFT_SUFFIX}"
        if instance_id not in self._draft_loaded:
            return
        remaining = sum(1 for a in self._draft_sessions.values() if a == agent_id)
        if remaining > 0:
            return
        try:
            await self._runtime.unload_agent(instance_id)
        except Exception as exc:  # noqa: BLE001
            log_warning(logging.getLogger(__name__), "session-service", f"卸载草稿实例失败 {instance_id}: {exc}")
        finally:
            self._draft_loaded.pop(instance_id, None)

    async def get_session(self, session_id: str) -> dict[str, Any]:
        """会话详情：runtime 为准，附 MySQL 台账用户维度字段。"""
        session = await self._runtime.get_session(session_id)
        ledger = await self._repo.get(session_id)
        return {"session": session, "ledger": ledger}

    async def list_sessions(
        self,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        source: str | None = None,
        session_id_like: str | None = None,
        status_filter: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        """会话列表（MySQL 台账，含有效性/来源渠道；条件可空）。"""
        rows = await self._repo.list(
            user_id=user_id,
            agent_id=agent_id,
            source=source,
            session_id_like=session_id_like,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )
        return {"sessions": rows, "count": len(rows)}

    async def close_session(self, session_id: str, reason: str = "normal") -> dict[str, Any]:
        """客户/用户主动关闭会话（台账侧标记结束）；若为草稿试跑会话，结束后释放 @draft 实例。"""
        ok = await self._repo.close(session_id, reason=reason)
        await self._after_session_ended(session_id)
        if not ok:
            return {"closed": False, "session_id": session_id}
        return {"closed": True, "session_id": session_id, "reason": reason}

    # ------------------------------------------------------------ 人工转交（M1，docs/03-production/03-人工转交.md）
    async def handoff(self, session_id: str, *, reason: str | None = None, actor: str = "tool") -> dict[str, Any]:
        """触发人工转交：runtime 切 manual（幂等）+ 台账镜像 + 入队（队列=派生查询，无需独立入队）。

        供三处共用：内置工具 transfer_to_human（经 /api/internal/*，actor="tool"）、
        转接卡片、坐席台（M2）。mode 真值在 runtime 会话 store；台账冗余镜像便于队列查询。
        已 manual 时直接返回（重复转交无副作用）。
        """
        # 1) runtime 当前 mode（不存在则 404 透传）
        session = await self._runtime.get_session(session_id)
        current_mode = (session or {}).get("mode", "auto")
        already = current_mode == "manual"
        if not already:
            await self._runtime.patch_session(session_id, mode="manual")
        # 2) 台账镜像：auto→manual 开新回合（重置认领状态）；已 manual 只镜像不动认领
        await self._repo.set_handoff(session_id, mode="manual", new_episode=not already)
        log_info(logging.getLogger(__name__), "session-service", f"人工转交 session={session_id} actor={actor} reason={reason!r} already={already}")
        return {"session_id": session_id, "mode": "manual", "already_manual": already, "reason": reason}

    async def return_to_ai(self, session_id: str) -> dict[str, Any]:
        """交还 AI：runtime 切回 auto + 台账写 returned_at（保留 human_agent_id 作处理人记录）。"""
        await self._runtime.patch_session(session_id, mode="auto")
        await self._repo.set_handoff(session_id, mode="auto")
        log_info(logging.getLogger(__name__), "session-service", f"交还 AI session={session_id}")
        return {"session_id": session_id, "mode": "auto"}

    # ------------------------------------------------------------ 坐席台（M2）
    async def claim_handoff(self, session_id: str, human_agent_id: str) -> dict[str, Any]:
        """坐席认领：DB 原子 UPDATE（WHERE human_agent_id IS NULL）防抢单，失败=已被他人认领。"""
        ok = await self._repo.claim_handoff(session_id, human_agent_id)
        if not ok:
            ledger = await self._repo.get(session_id)
            if not ledger:
                raise HTTPException(status_code=404, detail=f"会话 {session_id} 不存在")
            if ledger.get("mode") != "manual":
                raise HTTPException(status_code=409, detail="该会话不在人工服务状态（可能已交还 AI）")
            raise HTTPException(
                status_code=409,
                detail=f"会话已被坐席 {ledger.get('human_agent_id')} 认领",
            )
        log_info(logging.getLogger(__name__), "session-service", f"坐席认领 session={session_id} by={human_agent_id}")
        return {"session_id": session_id, "human_agent_id": human_agent_id, "claimed": True}

    async def handoff_queue(
        self,
        *,
        scope: str,
        human_agent_id: str | None = None,
    ) -> dict[str, Any]:
        """坐席台队列：pending（待接管）/ mine（我接入的）/ closed（已结束）。

        每条会话附带最近一条客户消息作预览（联 session_messages）。
        """
        if scope not in ("pending", "mine", "closed"):
            raise HTTPException(status_code=422, detail="scope 必须是 pending|mine|closed")
        rows = await self._repo.list_handoff(scope=scope, human_agent_id=human_agent_id)
        # 队列预览：最近一条客户消息（一条查询取回，避免 N+1）
        if self._msg_repo and rows:
            previews = await self._msg_repo.latest_customer_messages(
                [r["session_id"] for r in rows]
            )
            for r in rows:
                p = previews.get(r["session_id"])
                if p:
                    r["preview"] = p.get("content", "")[:80]
                    r["preview_at"] = p.get("created_at")
        return {"sessions": rows, "count": len(rows)}

    async def delete_session(self, session_id: str) -> dict[str, Any]:
        """删除会话台账 + 消息历史（前端列表删除）；若为草稿试跑会话，删除后释放 @draft 实例。"""
        deleted_ledger = await self._repo.delete(session_id)
        await self._after_session_ended(session_id)
        deleted_msgs = False
        if self._msg_repo:
            try:
                await self._msg_repo.delete_by_session(session_id)
                deleted_msgs = True
            except Exception as exc:  # noqa: BLE001
                self._note_ledger_error(session_id, exc)
        return {"deleted": deleted_ledger or deleted_msgs, "session_id": session_id}

    async def _after_session_ended(self, session_id: str) -> None:
        """会话关闭/删除后的清理：若为草稿试跑会话 → 无剩余活跃时立即卸载 @draft 实例。"""
        agent_id = self._draft_sessions.pop(session_id, None)
        if agent_id:
            try:
                await self._release_draft_instance(agent_id)
            except Exception as exc:  # noqa: BLE001
                self._note_ledger_error(session_id, exc)

    async def post_event(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """转发发消息/事件；customer/human 消息落消息记录并 touch 台账。"""
        # 草稿会话兜底：runtime 重启会清空 @draft 实例（transient 存储），且本进程重启后
        # _draft_sessions 登记也会丢；发消息前按台账补加载实例，否则引擎
        # read_agent('{agent_id}@draft') 抛 ItemNotFoundError、消息无响应。
        kind = payload.get("kind")
        source = payload.get("source")
        is_customer_msg = kind == "message" and source == "customer"
        # 人工坐席消息（M1 人工转交）：显式 human_agent / 无痕代发 on_behalf_of_ai_agent
        HUMAN_SOURCES = {"human_agent", "human_agent_on_behalf_of_ai_agent"}
        is_human_msg = kind == "message" and source in HUMAN_SOURCES
        if is_customer_msg or is_human_msg:
            # 人工消息同样需要实例在线：runtime 重启后 @draft 丢失时，坐席回复也会
            # read_agent 失败（事件创建走 _load_context），与客户消息同一兜底。
            await self._ensure_session_instance(session_id)
        # 显式人工消息必须带 participant.display_name（parlant api/sessions.py:1849 强校验）；
        # 坐席身份经 metadata（query 参数注入）传到这里，组装成事件 participant。
        if kind == "message" and source == "human_agent" and "participant" not in payload:
            meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            payload["participant"] = {
                "id": meta.get("user_id"),
                "display_name": meta.get("user_name") or meta.get("user_id") or "人工客服",
            }
        # 前端 request_id：写入事件 metadata（随事件留存 runtime），并登记 pending 供 SSE 关联 Agent 回复
        request_id = payload.get("metadata", {}).get("request_id") if isinstance(payload.get("metadata"), dict) else None
        event = await self._runtime.post_event(session_id, payload)
        if is_customer_msg or is_human_msg:
            self._pending_requests[session_id] = request_id or self._gen_request_id()
            try:
                await self._repo.touch(
                    session_id,
                    last_message_at=datetime.now(UTC).replace(tzinfo=None),
                )
            except Exception as exc:  # noqa: BLE001
                self._note_ledger_error(session_id, exc)
            if self._msg_repo:
                try:
                    if is_customer_msg:
                        await self.record_customer_message(session_id, payload, request_id or self._pending_requests[session_id], event)
                    else:
                        await self.record_human_message(session_id, payload, request_id or self._pending_requests[session_id], event)
                except Exception as exc:  # noqa: BLE001 - 消息记录失败不阻断转发
                    self._note_ledger_error(session_id, exc)
        return event

    async def _ensure_session_instance(self, session_id: str) -> None:
        """按台账绑定补加载会话的 Agent 实例（主要针对 @draft：runtime 重启后实例丢失）。

        幂等：实例已在 runtime 且草稿指纹未变时 `_ensure_draft_instance` 直接返回；
        本方法同时把会话重新登记进 `_draft_sessions`，保证关闭/删除后能正确释放实例
        （本进程重启会丢 `_draft_sessions` 登记，但台账里 agent_instance_id 仍在）。
        """
        try:
            ledger = await self._repo.get(session_id)
        except Exception:  # noqa: BLE001 - 查不到台账不阻断转发
            return
        instance = (ledger or {}).get("agent_instance_id")
        agent_id = (ledger or {}).get("agent_id")
        if not instance or not agent_id:
            return
        if not instance.endswith(self.DRAFT_SUFFIX):
            # published 兜底：runtime 重启或后台加载未完成 → 按需补加载（幂等）
            try:
                await self._ensure_published_instance(agent_id)
            except Exception as exc:  # noqa: BLE001 - 补加载失败不阻断转发（runtime 会回 404）
                self._note_ledger_error(session_id, exc)
            return
        # 不能因 _draft_sessions 缓存而跳过：_ensure_draft_instance 内部会向 runtime
        # list_loaded 确认真实加载状态（runtime 重启会清空 @draft；仅靠本地缓存会误判
        # "已加载"而跳过 → 后台任务 read_agent('...@draft') 仍 ItemNotFoundError）。
        # 缓存 _draft_sessions 只用于关闭/删除后的释放登记。
        try:
            await self._ensure_draft_instance(agent_id)
            self._draft_sessions[session_id] = agent_id
        except Exception as exc:  # noqa: BLE001 - 草稿加载失败不阻断转发（runtime 会回 404）
            self._note_ledger_error(session_id, exc)

    async def list_by_user(self, user_id: str, limit: int = 100) -> dict[str, Any]:
        """按用户查会话列表（MySQL 台账；3.4/3.10）。"""
        rows = await self._repo.list_by_user(user_id, limit=limit)
        return {"user_id": user_id, "sessions": rows, "count": len(rows)}

    # ------------------------------------------------------------ 消息级历史（session_messages）
    async def record_customer_message(
        self,
        session_id: str,
        payload: dict[str, Any],
        request_id: str,
        event: dict[str, Any],
    ) -> dict[str, Any] | None:
        """用户提问记一条（role=customer）。用户提问通常无 langfuse trace_id → 留空。
        无标题会话：首条客户提问自动作为标题（截断 30 字，落台账）——用户进线直接提问时
        列表也能展示内容而非「未命名会话」。"""
        if not self._msg_repo:
            return None
        content = str(payload.get("message", ""))
        await self._ensure_session_title(session_id, content)
        ledger = await self._repo.get(session_id)
        agent_id = (ledger or {}).get("agent_id")
        trace_id = event.get("trace_id")
        if trace_id in (None, "", "<main>"):
            trace_id = None
        return await self._msg_repo.upsert(
            session_id=session_id,
            request_id=request_id,
            message_id=event.get("id") or self._gen_request_id(),
            role="customer",
            content=content,
            user_id=(payload.get("metadata") or {}).get("user_id") if isinstance(payload.get("metadata"), dict) else None,
            user_name=(payload.get("metadata") or {}).get("user_name") if isinstance(payload.get("metadata"), dict) else None,
            agent_id=agent_id,
            agent_name=await self._agent_name(agent_id) if agent_id else None,
            trace_id=trace_id,
            status="completed",
            event_offset=event.get("offset"),
        )

    async def record_human_message(
        self,
        session_id: str,
        payload: dict[str, Any],
        request_id: str,
        event: dict[str, Any],
    ) -> dict[str, Any] | None:
        """人工坐席回复记一条（role=agent，M1 人工转交）。

        sender_type：显式 human_agent → "human"（聊天页渲染"人工客服·昵称"标）；
        无痕代发 on_behalf_of_ai_agent → "ai"（对客户呈现为 AI 回复，无人工标识）。
        坐席身份经 metadata.user_id/user_name 传入（坐席台发消息时随 query 注入）。
        """
        if not self._msg_repo:
            return None
        content = str(payload.get("message", ""))
        ledger = await self._repo.get(session_id)
        agent_id = (ledger or {}).get("agent_id")
        meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        explicit = payload.get("source") == "human_agent"
        trace_id = event.get("trace_id")
        if trace_id in (None, "", "<main>"):
            trace_id = None
        return await self._msg_repo.upsert(
            session_id=session_id,
            request_id=request_id,
            message_id=event.get("id") or self._gen_request_id(),
            role="agent",
            content=content,
            agent_id=agent_id,
            agent_name=await self._agent_name(agent_id) if agent_id else None,
            user_id=meta.get("user_id"),
            user_name=meta.get("user_name"),
            trace_id=trace_id,
            status="completed",
            event_offset=event.get("offset"),
            sender_type="human" if explicit else "ai",
            human_agent_id=meta.get("user_id") if explicit else None,
            human_agent_name=meta.get("user_name") if explicit else None,
        )

    async def _ensure_session_title(self, session_id: str, content: str) -> None:
        """无标题会话：首条客户提问自动作为标题（截断 30 字，落台账）。

        用户进线直接提问时，会话没有 title（建会话时才可能有），列表显示"未命名会话"
        不可用——以首条提问作为会话展示标题（不覆盖显式标题）。
        """
        content = (content or "").strip()
        if not content:
            return
        try:
            ledger = await self._repo.get(session_id)
            if not ledger or ledger.get("title"):
                return
            title = content if len(content) <= 30 else f"{content[:30]}…"
            await self._repo.touch(session_id, title=title)
        except Exception as exc:  # noqa: BLE001 - 标题自动填充失败不影响消息记录/转发
            self._note_ledger_error(session_id, exc)

    async def record_agent_message(self, session_id: str, event: dict[str, Any]) -> dict[str, Any] | None:
        """Agent 每次回复记一条（role=agent）；流式：首条插入、完成更新（幂等 upsert）。"""
        if not self._msg_repo:
            return None
        data = event.get("data") or {}
        participant = data.get("participant") or {}
        agent_id = participant.get("id") or data.get("agent_id")
        agent_name = participant.get("display_name")
        chunks = data.get("chunks")
        if isinstance(chunks, list):
            # 流式：chunks 列表，末尾 None 表示完成
            completed = bool(chunks) and chunks[-1] is None
            content = "".join(c for c in chunks if c is not None)
            status = "completed" if completed else "streaming"
        else:
            content = str(data.get("message", ""))
            status = "completed"
        trace_id = event.get("trace_id")
        if trace_id in (None, "", "<main>"):
            trace_id = None
        request_id = self._pending_requests.get(session_id) or self._gen_request_id()
        return await self._msg_repo.upsert(
            session_id=session_id,
            request_id=request_id,
            message_id=event.get("id") or self._gen_request_id(),
            role="agent",
            content=content,
            agent_id=agent_id,
            agent_name=agent_name or (await self._agent_name(str(agent_id)) if agent_id else None),
            trace_id=trace_id,
            status=status,
            event_offset=event.get("offset"),
        )

    async def get_messages(self, session_id: str, request_id: str | None = None) -> dict[str, Any]:
        """查消息历史（按会话，可选按 request_id 过滤）→ 模拟对话回看 / 观测。"""
        rows = (
            await self._msg_repo.list_by_session(session_id, request_id=request_id)
            if self._msg_repo
            else []
        )
        return {"session_id": session_id, "messages": rows, "count": len(rows)}

    # ------------------------------------------------------------ SSE 透传
    def stream_events(
        self,
        session_id: str,
        *,
        min_offset: int = 0,
        wait_for_data: int = 60,
        source: str | None = None,
        kinds: str | None = None,
    ) -> AsyncIterator[bytes]:
        """订阅 runtime SSE 并逐块产出（供 StreamingResponse 透传）。"""
        return self._runtime.stream_events(
            session_id,
            min_offset=min_offset,
            wait_for_data=wait_for_data,
            source=source,
            kinds=kinds,
        )

    # ------------------------------------------------------------ 内部
    async def _agent_name(self, agent_id: str) -> str | None:
        if agent_id in self._agent_names:
            return self._agent_names[agent_id]
        if not self._agent_repo:
            return None
        try:
            doc = await self._agent_repo.get_published(agent_id) or (
                await self._agent_repo.list_versions(agent_id)
                and await self._agent_repo.get(agent_id, (await self._agent_repo.list_versions(agent_id))[0]["version"])
            )
            name = (doc or {}).get("definition", {}).get("agent", {}).get("name")
        except Exception:  # noqa: BLE001
            name = None
        if name:
            self._agent_names[agent_id] = name
        return name

    @staticmethod
    def _gen_request_id() -> str:
        import uuid

        return str(uuid.uuid4())

    @staticmethod
    def _note_ledger_error(session_id: str, exc: Exception) -> None:
        log_warning(logging.getLogger(__name__), "session-service", f"记录失败 session={session_id}: {type(exc).__name__} {exc}")
