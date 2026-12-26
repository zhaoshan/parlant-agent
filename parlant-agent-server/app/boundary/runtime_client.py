"""RuntimeClient——parlant-agent-runtime（Parlant 引擎）的 HTTP 客户端（httpx 异步）。

职责（对应 plan/阶段3 任务 3.1-3.3 的 boundary 层）：
- Agent 加载编排：`load_agent` / `unload_agent` / `list_loaded`（调 runtime `/internal/*`）。
- 健康探活：`health`（供本服务 /health 聚合展示）。
- 会话代理 + SSE 透传（3.3）：`create_session` / `get_session` / `list_sessions` /
  `create_customer` / `list_customers` / `post_event`（转发 Parlant REST），
  `stream_events`（以 httpx 流式订阅 runtime `GET /sessions/{id}/events?sse=true`，
  供 `routers/sessions.py` 用 StreamingResponse 逐帧转发给 web）。

目标契约（plan 阶段2 任务 2.5 定的 runtime `/internal/*` + Parlant REST）：
    POST /internal/agents/{id}/load     # 接收完整定义 JSON，热加载（幂等）
    POST /internal/agents/{id}/unload   # 卸载引擎实体
    GET  /internal/agents               # 已加载列表
    GET  /health                        # 引擎健康
    POST /sessions?allow_greeting=false # 建会话 {customer_id, agent_id, title}
    POST /customers                     # 建客户 {name, id?, metadata?, tags?}
    POST /sessions/{id}/events          # 发事件 {kind, source, message}
    GET  /sessions/{id}/events?sse=true # SSE 事件流（EventSource 兼容 data: 帧）
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

import httpx


class RuntimeClient:
    def __init__(
        self,
        base_url: str,
        timeout: float = 30.0,
        *,
        internal_token: str = "",
        load_timeout: float = 120.0,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._token = internal_token
        self._load_timeout = load_timeout

    def _client(self, timeout: float | None = None, *, no_timeout: bool = False) -> httpx.AsyncClient:
        """构造 httpx 客户端：trust_env=False 直连（服务间 127.0.0.1 不可被系统代理劫持），
        统一带 `X-Internal-Token`（doc09 §4.4 runtime 内部鉴权；未配置则不带头——runtime
        若启用了内部鉴权会以 401 拒绝，立即暴露两边 .env 的 INTERNAL_TOKEN 不一致）。

        `no_timeout=True` 表示**无读超时**（SSE 长轮询用——runtime 在 wait_for_data 内
        无新事件会保持流，普通超时会误杀）；与 `timeout=None` 区分开：
        `timeout=None` 仍回落默认 `self._timeout`，避免历史调用误以为"无超时"。
        """
        headers: dict[str, str] = {}
        if self._token:
            headers["X-Internal-Token"] = self._token
        effective_timeout = None if no_timeout else (timeout if timeout is not None else self._timeout)
        return httpx.AsyncClient(
            trust_env=False,
            timeout=effective_timeout,
            headers=headers,
        )

    # ------------------------------------------------------------ 健康 / 加载编排
    async def health(self) -> dict[str, Any]:
        """探活 runtime（Parlant REST /health）。"""
        async with self._client() as client:
            resp = await client.get(f"{self._base}/health")
            resp.raise_for_status()
            return resp.json()

    async def list_loaded(self) -> dict[str, Any]:
        """runtime 已加载 agent 列表。"""
        async with self._client() as client:
            resp = await client.get(f"{self._base}/internal/agents")
            resp.raise_for_status()
            return resp.json()

    async def eval_status(
        self, agent_id: str, *, draft_fingerprint: str | None = None
    ) -> dict[str, Any]:
        """查询 runtime 侧某实例的评估就绪状态（2026-11 评估管线加固，模拟对话门禁）。

        返回 {ready, journeys: {journey_id: {status, issues, detail}}, summary}；
        ready=False 时 journeys 里的 pending/failed/blocked 即拦截原因。
        草稿传 `draft_fingerprint` 查询该内容指纹独立状态（避免旧草稿 completed 误放行）。
        """
        params: dict[str, str] = {}
        if draft_fingerprint:
            params["draft_fingerprint"] = draft_fingerprint
        async with self._client() as client:
            resp = await client.get(
                f"{self._base}/internal/agents/{quote(agent_id, safe='@')}/eval-status",
                params=params,
            )
            resp.raise_for_status()
            return resp.json()

    async def runtime_info(self) -> dict[str, Any]:
        """运行时信息（模型/版本，供设置页展示；runtime 不可达时调用方应兜底）。"""
        async with self._client() as client:
            resp = await client.get(f"{self._base}/internal/info")
            resp.raise_for_status()
            return resp.json()

    async def builtin_tools(self) -> dict[str, Any]:
        """runtime 内置工具目录（web 工具编辑器「builtin 来源」的候选 + 定义）。"""
        async with self._client() as client:
            resp = await client.get(f"{self._base}/internal/builtin-tools")
            resp.raise_for_status()
            return resp.json()

    # 加载（含旅程评估）同步等待预算：按方案 ~120s（配置化，超时失败不切指针、可重试）。
    LOAD_TIMEOUT = 120.0

    async def load_agent(
        self,
        agent_id: str,
        definition: dict[str, Any],
        *,
        wait_eval: bool = False,
    ) -> dict[str, Any]:
        """把完整定义热加载进引擎（幂等）；wait_eval=True 等待评估并返回 eval_status。"""
        async with self._client(timeout=self._load_timeout or self.LOAD_TIMEOUT) as client:
            resp = await client.post(
                f"{self._base}/internal/agents/{quote(agent_id, safe='@')}/load",
                json={"definition": definition, "wait_eval": wait_eval},
            )
            resp.raise_for_status()
            return resp.json()

    async def ensure_agent(self, instance_id: str) -> dict[str, Any]:
        """要求任意 runtime pod 按需确保实例已加载（本地缺失则从 server 拉定义）。"""
        async with self._client() as client:
            resp = await client.post(
                f"{self._base}/internal/agents/{quote(instance_id, safe='@')}/ensure"
            )
            resp.raise_for_status()
            return resp.json()

    async def unload_agent(self, agent_id: str) -> dict[str, Any]:
        """卸载引擎实体。"""
        async with self._client() as client:
            resp = await client.post(
                f"{self._base}/internal/agents/{quote(agent_id, safe='@')}/unload"
            )
            resp.raise_for_status()
            return resp.json()

    async def override_variables(
        self,
        agent_id: str,
        customer_id: str,
        variables: dict[str, Any],
    ) -> dict[str, Any]:
        """按客户维度覆盖已加载 agent 实例的 Context Variable 值。

        转发 runtime `POST /internal/agents/{id}/variables/override`（按**变量名**解析引擎
        id → update_value(key=customer.id)）；用于模拟对话弹窗"设置变量覆盖 journey 配置"。
        """
        async with self._client() as client:
            resp = await client.post(
                f"{self._base}/internal/agents/{quote(agent_id, safe='@')}/variables/override",
                json={"customer_id": customer_id, "variables": variables},
            )
            resp.raise_for_status()
            return resp.json()

    # ------------------------------------------------------------ 会话代理（3.3）
    async def create_session(
        self,
        agent_id: str,
        customer_id: str,
        title: str | None = None,
    ) -> dict[str, Any]:
        """转发 Parlant `POST /sessions`；忽略客户端传入的 id（runtime 自生成）。"""
        body: dict[str, Any] = {"customer_id": customer_id, "agent_id": agent_id}
        if title:
            body["title"] = title
        async with self._client() as client:
            resp = await client.post(
                f"{self._base}/sessions?allow_greeting=false",
                json=body,
            )
            resp.raise_for_status()
            return resp.json()

    async def get_session(self, session_id: str) -> dict[str, Any]:
        async with self._client() as client:
            resp = await client.get(f"{self._base}/sessions/{session_id}")
            resp.raise_for_status()
            return resp.json()

    async def patch_session(self, session_id: str, *, mode: str | None = None) -> dict[str, Any]:
        """转发 Parlant `PATCH /sessions/{id}`（SessionUpdateParamsDTO：mode/title/...）。

        人工转交（M1）：mode="manual" 时引擎对后续事件整轮短路（engine.py:200），
        AI 停止自动回复；mode="auto" 为交还 AI。
        """
        body: dict[str, Any] = {}
        if mode:
            body["mode"] = mode
        async with self._client() as client:
            resp = await client.patch(f"{self._base}/sessions/{session_id}", json=body)
            resp.raise_for_status()
            return resp.json()

    async def list_sessions(self) -> list[dict[str, Any]]:
        async with self._client() as client:
            resp = await client.get(f"{self._base}/sessions")
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []

    async def create_customer(
        self,
        name: str,
        customer_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"name": name}
        if customer_id:
            body["id"] = customer_id
        if metadata:
            body["metadata"] = metadata
        if tags:
            body["tags"] = tags
        async with self._client() as client:
            resp = await client.post(f"{self._base}/customers", json=body)
            resp.raise_for_status()
            return resp.json()

    async def list_customers(self) -> list[dict[str, Any]]:
        async with self._client() as client:
            resp = await client.get(f"{self._base}/customers")
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []

    async def post_event(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """转发 `POST /sessions/{id}/events`（如 {kind,source,message}）。"""
        async with self._client() as client:
            resp = await client.post(f"{self._base}/sessions/{session_id}/events", json=payload)
            resp.raise_for_status()
            return resp.json()

    async def list_events(
        self,
        session_id: str,
        *,
        min_offset: int = 0,
        wait_for_data: int = 0,
        source: str | None = None,
        kinds: str | None = None,
    ) -> list[dict[str, Any]]:
        """拉取会话事件（非 SSE 长轮询）。

        `wait_for_data=0` 立即返回已有事件；>0 时 runtime 无新事件会保持请求至超时并回
        504（本方法将 504 归一为 []，由调用方决定是否继续轮询）。自动仿真取 Agent 回复用。
        """
        params: dict[str, Any] = {"min_offset": min_offset, "wait_for_data": wait_for_data}
        if source:
            params["source"] = source
        if kinds:
            params["kinds"] = kinds
        timeout = max(self._timeout, float(wait_for_data) + 10.0) if wait_for_data > 0 else None
        async with self._client(timeout=timeout) as client:
            resp = await client.get(
                f"{self._base}/sessions/{session_id}/events", params=params
            )
            if resp.status_code == 504:
                return []
            resp.raise_for_status()
            data = resp.json()
        if isinstance(data, list):
            return [e for e in data if isinstance(e, dict)]
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return [e for e in data["events"] if isinstance(e, dict)]
        return []

    async def get_event(
        self,
        session_id: str,
        event_id: str,
        *,
        wait_for_completion: bool = False,
        wait_for_data: int = 60,
    ) -> dict[str, Any]:
        """读取单个事件；`wait_for_completion=True` 时等待流式消息 chunks 写完。"""
        params: dict[str, Any] = {
            "wait_for_completion": str(wait_for_completion).lower(),
            "wait_for_data": wait_for_data,
        }
        timeout = max(self._timeout, float(wait_for_data) + 10.0)
        async with self._client(timeout=timeout) as client:
            resp = await client.get(
                f"{self._base}/sessions/{session_id}/events/{event_id}", params=params
            )
            resp.raise_for_status()
            data = resp.json()
        return data if isinstance(data, dict) else {}

    async def stream_events(
        self,
        session_id: str,
        *,
        min_offset: int = 0,
        wait_for_data: int = 60,
        source: str | None = None,
        kinds: str | None = None,
    ) -> AsyncIterator[bytes]:
        """订阅 runtime SSE（`sse=true`），逐块产出原始字节供上游转发。

        runtime 在 wait_for_data 内无新事件会自行关闭流；由调用方（StreamingResponse）
        负责把客户端断开（CancelledError）传递为停止消费，避免泄漏上游连接。
        """
        params: dict[str, Any] = {"sse": "true", "min_offset": min_offset, "wait_for_data": wait_for_data}
        if source:
            params["source"] = source
        if kinds:
            params["kinds"] = kinds
        # no_timeout=True：SSE 长轮询必须无读超时（runtime 在 wait_for_data 内无新事件
        # 会保持流几十秒；历史用 timeout=None 会被 _client 吞成默认 30s → ReadTimeout
        # → 中继断 → 前端 EventSource 反复重连，见 2026-10-21 排查）。
        async with (
            self._client(no_timeout=True) as client,
            client.stream(
                "GET", f"{self._base}/sessions/{session_id}/events", params=params
            ) as resp,
        ):
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                yield chunk