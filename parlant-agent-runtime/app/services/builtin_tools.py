"""定义层声明的内置工具实现（@p.tool，自研——Parlant 框架不提供）。

背景（2026-09-23 核实）：`agent-definition.json` 的 tools[] 里 source="builtin" 的
journey_node_counter / variable_update / tavily_search **在 Parlant 源码中不存在**，
框架只提供 `@p.tool` 装饰器 + ToolEntry/ToolService 机制，工具函数体由我们实现。
loader 按名字 resolve_tool 成 ToolRef 挂到节点/指南上，SDK 收集 ToolEntry 注册进
集成 "built-in" 工具服务，引擎 ToolCaller 在进入 tool 节点/命中指南时调用。

三个工具：
- journey_node_counter：旅程节点访问计数器（按 (agent_id, session_id) 内存计数）。
- variable_update：声明式会话变量写入——把调用方声明的变量值写进 ContextVariableStore
  （key=customer_id 客户级覆盖，优先级最高，见 docs/06-dev-process/02）。
- tavily_search：联网搜索（需 TAVILY_API_KEY；未配置返回提示不抛错）。

人工转交闭环（2026-11-23 M1，docs/03-production/03-人工转交.md §5）：
- transfer_to_human：内置化转人工——委托 server 幂等 handoff 端点切 manual 模式
  （resolve_tool 内置优先 → 同名 remote 声明自动失效，定义零改动）。
"""

import os
from typing import Any

import parlant.sdk as p
import structlog
from parlant.sdk import _Tag

from app.utils.log_format import current_trace_id, log_info

# runtime 容器注入（agent_loader.load 时调用），供 variable_update 写变量存储
_container: Any = None


def set_runtime_services(container: Any) -> None:
    """注入 p.Server 的容器（供工具访问 ContextVariableStore/AgentStore）。"""
    global _container
    _container = container


# (agent_id, session_id) -> 当前节点访问次数。单进程开发期够用；多进程需换 Redis 等。
_counters: dict[tuple[str, str], int] = {}

# 工具级配置：{(agent_id, 工具名): {配置项}}——load 时由 builder 从 definition.tools[].config
# 登记（按 agent 实例 id，含 @draft/@版本 后缀）；内置工具 @p.tool 是全局共享的 ToolEntry，
# 无法按 agent 闭包捕获配置，故在调用期经 ToolContext.agent_id 查表。
_tool_configs: dict[tuple[str, str], dict[str, Any]] = {}

# 各内置工具的配置字段描述（编辑器按此渲染输入项；catalog 下发给前端）。
BUILTIN_TOOL_CONFIG_FIELDS: dict[str, list[dict[str, Any]]] = {
    "tavily_search": [
        {
            "name": "api_key",
            "label": "Tavily API Key",
            "required": True,
            "secret": True,
            "placeholder": "tvly-...",
            "desc": "Tavily 联网搜索密钥；未填时回退 runtime 环境变量 TAVILY_API_KEY",
        },
    ],
}


def set_agent_tool_configs(agent_id: str, tools: list[Any]) -> None:
    """登记某 agent 实例的工具级配置（load 时调用；同 agent_id 先清后写，重载即替换）。"""
    for key in [k for k in _tool_configs if k[0] == agent_id]:
        _tool_configs.pop(key, None)
    for t in tools:
        cfg = getattr(t, "config", None)
        if not isinstance(cfg, dict) or not cfg:
            continue
        name = getattr(t, "name", "") or getattr(t, "id", "")
        if name:
            _tool_configs[(agent_id, name)] = dict(cfg)
        tool_id = getattr(t, "id", "")
        if tool_id and tool_id != name:
            _tool_configs[(agent_id, tool_id)] = dict(cfg)


def clear_agent_tool_configs(agent_id: str) -> None:
    """清除某 agent 实例的工具级配置（卸载/重载前清理）。"""
    for key in [k for k in _tool_configs if k[0] == agent_id]:
        _tool_configs.pop(key, None)


_logger = structlog.get_logger()


def _tool_trace_id() -> str:
    """工具调用期的 trace_id：优先当前 EntityContext（同进程插件服务端已恢复），其次 OTel span。"""
    tid = ""
    try:
        from parlant.core.engines.alpha.entity_context import EntityContext

        ctx = EntityContext.get()
        tid = str(getattr(getattr(ctx, "tracer", None), "trace_id", "") or "")
    except Exception:  # noqa: BLE001 - 取 trace_id 失败不阻断
        tid = ""
    return tid or current_trace_id()


def _log(msg: str) -> None:
    """内置工具调用日志（统一格式：时间戳/级别 + [builtin-tools] + [trace_id]）。"""
    log_info(_logger, "builtin-tools", msg, trace_id=_tool_trace_id())


def _ctx(context: p.ToolContext) -> str:
    """打印 ToolContext 的数据字段（验证是否含 node 等上下文）。"""
    # 只列数据字段；emit_* 是回调不打印
    return (
        f"agent_id={context.agent_id} | session_id={context.session_id} | "
        f"customer_id={context.customer_id} | plugin_data={context.plugin_data!r}"
    )


async def _next_counter(key: tuple[str, str]) -> int:
    """跨 pod 计数器：优先 Redis INCR（多 pod 连续），不可用降级进程内内存。"""
    try:
        from app.config import get_settings
        from app.services.redis_client import get_redis

        if get_settings().redis_url:
            client = await get_redis()
            if client is not None:
                redis_key = f"parlant:counter:{key[0]}:{key[1]}"
                count = int(await client.incr(redis_key))
                await client.expire(redis_key, 86400)
                return count
    except Exception as exc:  # noqa: BLE001 - Redis 异常降级内存计数，不阻断工具
        _log(f"journey_node_counter: Redis 计数失败，降级内存：{type(exc).__name__}: {exc}")
    count = _counters.get(key, 0) + 1
    _counters[key] = count
    return count


@p.tool
async def journey_node_counter(
    context: p.ToolContext,
    max_value: int | None = None,
) -> p.ToolResult:
    """Update the current journey-node visit counter.

    每调用一次计数 +1（按会话维度；进入该 tool 节点时引擎调用一次）。
    max_value 用于计算 remaining 与 reached_limit。
    局限：按 (agent_id, session_id) 计数，同一会话内多个计数节点共享（节点维度需
    ToolContext 带节点 id，当前未暴露）；单进程内存，重启清零。
    """
    key = (context.agent_id, context.session_id)
    count = await _next_counter(key)

    _log(
        f"journey_node_counter: [{_ctx(context)}] max_value={max_value} -> count={count}"
    )

    result: dict[str, Any] = {"count": count}
    if max_value is not None:
        result["max_value"] = max_value
        result["remaining"] = max(0, max_value - count)
        result["reached_limit"] = count >= max_value
    return p.ToolResult(data=result)


@p.tool
async def variable_update(
    context: p.ToolContext,
    variable_names: list[str] | None = None,
    variable_selectors: str | None = None,
) -> p.ToolResult:
    """Extract declared session variables and apply their updates.

    真实写入：把声明变量写进 ContextVariableStore（key=customer_id，客户级覆盖，
    引擎按 `customer.id > agent:<id> > 全局` 优先级读取，见 docs/06-dev-process/02）。
    variable_selectors 为 JSON 字符串（@p.tool 仅支持 list 泛型），形如
    `{"varName": {"value": ...}}`；未带 value 或变量未声明则不写（回执状态）。
    依赖 runtime 容器注入（set_runtime_services）。
    """
    if _container is None:
        return p.ToolResult(
            data={"updated": [], "error": "runtime 容器未注入（set_runtime_services 未调用）"}
        )
    try:
        import json as _json

        from parlant.core.agents import AgentStore
        from parlant.core.context_variables import ContextVariableStore

        agent_store = _container[AgentStore]
        cv_store = _container[ContextVariableStore]
        agent = await agent_store.read_agent(p.AgentId(context.agent_id))

        # 解析 agent 声明的变量（name -> variable），与 entity_cq 一致：agent tag + 无标签
        vars_by_name: dict[str, Any] = {}
        for tag in ([_Tag.for_agent_id(agent.id).id] + [t.id for t in agent.tags] + [""]):
            for var in await cv_store.list_variables(tags=[tag] if tag else []):
                vars_by_name.setdefault(var.name, var)

        selectors: dict[str, Any] = {}
        if variable_selectors:
            try:
                selectors = _json.loads(variable_selectors)
            except ValueError:
                selectors = {"_raw": variable_selectors}

        updated: list[dict[str, Any]] = []
        for name in variable_names or []:
            var = vars_by_name.get(name)
            if not var:
                _log(f"variable_update: [{_ctx(context)}] var={name} -> unknown_variable")
                updated.append({"name": name, "status": "unknown_variable"})
                continue
            sel = selectors.get(name) if isinstance(selectors, dict) else None
            value = sel.get("value") if isinstance(sel, dict) else None
            if value is None:
                _log(f"variable_update: [{_ctx(context)}] var={name} -> no_value（selectors={selectors}）")
                updated.append({"name": name, "status": "no_value"})
                continue
            key = context.customer_id  # 客户级覆盖（最高优先级）
            await cv_store.update_value(var.id, key, value)
            _log(f"variable_update: [{_ctx(context)}] var={name}({var.id}) key={key} -> value={value!r}")
            updated.append({"name": name, "status": "updated", "key": key, "value": value})
        return p.ToolResult(data={"updated": updated})
    except Exception as exc:  # noqa: BLE001 - 工具内吞错并回执，避免打断会话
        return p.ToolResult(data={"updated": [], "error": str(exc)})


@p.tool
async def tavily_search(context: p.ToolContext, query: str) -> p.ToolResult:
    """Search the web using Tavily and return concise result snippets."""
    # 工具级配置优先（定义层 tools[].config.api_key），回退 runtime 环境变量 TAVILY_API_KEY
    cfg = _tool_configs.get((context.agent_id, "tavily_search")) or {}
    api_key = str(cfg.get("api_key") or "").strip() or os.environ.get("TAVILY_API_KEY")
    if not api_key:
        _log(f"tavily_search: [{_ctx(context)}] query={query!r} -> TAVILY_API_KEY 未配置")
        return p.ToolResult(
            data={
                "error": "TAVILY_API_KEY 未配置（在工具配置中填写 api_key，或设置 runtime 环境变量 TAVILY_API_KEY）",
                "results": [],
            }
        )
    try:
        import httpx

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://api.tavily.com/search",
                json={"api_key": api_key, "query": query, "max_results": 5},
            )
            resp.raise_for_status()
            data = resp.json()
        snippets = [
            {"title": r.get("title"), "url": r.get("url"), "content": r.get("content")}
            for r in data.get("results", [])
        ]
        _log(f"tavily_search: [{_ctx(context)}] query={query!r} -> {len(snippets)} 条结果")
        return p.ToolResult(data={"results": snippets})
    except Exception as exc:  # noqa: BLE001 - 工具内吞错并回执，避免打断会话
        _log(f"tavily_search: [{_ctx(context)}] query={query!r} -> 异常 {type(exc).__name__}: {exc}")
        return p.ToolResult(data={"error": str(exc), "results": []})


@p.tool
async def transfer_to_human(context: p.ToolContext, reason: str | None = None) -> p.ToolResult:
    """Initiate handoff to a human agent and stop automatic AI responses.

    转人工闭环（docs/03-production/03-人工转交.md §5）：委托 server 的幂等 handoff 端点
    把会话切成 manual 模式（引擎整轮短路，下一条用户消息起 AI 不再自动回复）。
    reason 供坐席台展示转交原因（如"客户要求人工""多次未解决"）。
    失败返回 status=failed，LLM 应如实告知转接未成功，不得谎称已转接。
    """
    from app.config import get_settings

    settings = get_settings()
    url = f"{settings.server_base_url}/api/internal/sessions/{context.session_id}/handoff"
    headers: dict[str, str] = {}
    if settings.internal_token:
        headers["X-Internal-Token"] = settings.internal_token
    _log(f"transfer_to_human: [{_ctx(context)}] reason={reason!r} -> POST {url}")
    try:
        import httpx

        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            resp = await client.post(url, json={"reason": reason}, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        _log(f"transfer_to_human: [{_ctx(context)}] -> {data}")
        return p.ToolResult(data={"status": "manual", "reason": reason, **data})
    except Exception as exc:  # noqa: BLE001 - 工具内吞错并回执，避免打断会话
        _log(f"transfer_to_human: [{_ctx(context)}] -> 异常 {type(exc).__name__}: {exc}")
        return p.ToolResult(
            data={
                "status": "failed",
                "reason": reason,
                "error": f"转接人工失败（{type(exc).__name__}）：请稍后重试或换其他方式联系人工",
            }
        )


async def _resolve_skill_plan_result(data: dict[str, Any], skill: str, input_text: str) -> dict[str, Any]:
    """server 返回文本型技能执行计划（requires_llm）时，由 runtime LLM runner 执行；脚本结果原样透传。"""
    if data.get("status") == "requires_llm" and data.get("mode") == "llm":
        from app.services import skill_runner

        plan_input = data.get("input")
        result = await skill_runner.run_llm_skill(
            str(data.get("skill") or skill),
            str(data.get("instructions") or ""),
            str(plan_input if plan_input is not None else input_text),
            float(data.get("timeout_seconds") or skill_runner.DEFAULT_TIMEOUT_SECONDS),
        )
        contract = data.get("output_contract")
        if isinstance(result, dict) and isinstance(contract, dict):
            result = {**result, "output_contract": contract}
        # 透传技能的证据融合开关（false/缺省=完整保留原始输出，不参与融合）
        evidence_fusion = data.get("evidence_fusion")
        if isinstance(result, dict) and evidence_fusion is not None:
            result = {**result, "evidence_fusion": bool(evidence_fusion)}
        return result
    return data


def _skill_http_error_payload(status_code: int, body: Any, skill: str) -> dict[str, Any]:
    """把 server 内部端点的 HTTP 错误体转成 LLM 可见的 failed 结果（保留结构化 error_code）。"""
    detail = ""
    error_code = ""
    if isinstance(body, dict):
        detail = str(body.get("detail") or "")
        error_code = str(body.get("error_code") or "")
    elif body is not None:
        detail = str(body)[:300]
    payload: dict[str, Any] = {
        "status": "failed",
        "skill": skill,
        "error": f"技能调用失败（HTTP {status_code}）：{detail or '未知错误'}",
    }
    if error_code:
        payload["error_code"] = error_code
    return payload


@p.tool
async def invoke_skill(context: p.ToolContext, skill: str, input: str) -> p.ToolResult:
    """Invoke a marketplace skill by name with a natural-language input and return its result.

    技能市场（docs/03-production/09-技能市场设计.md）：按技能名执行技能包（如
    eastmoney_financial_data 金融数据查询 / eastmoney_financial_search 资讯搜索 /
    eastmoney_select_stock 选股）。委托 server 内部端点执行（server 访问 MinIO 技能文件、
    子进程跑 scripts/*.py、注入 required_env_vars）；失败回到 status=failed，LLM 应如实说明。
    """
    from app.config import get_settings

    settings = get_settings()
    url = f"{settings.server_base_url}/api/internal/skills/invoke"
    headers: dict[str, str] = {}
    if settings.internal_token:
        headers["X-Internal-Token"] = settings.internal_token
    _log(f"invoke_skill: [{_ctx(context)}] skill={skill!r} input={input!r} -> POST {url}")
    try:
        import httpx

        # 技能脚本可能访问外部 API（如东财）耗时数秒；server 侧子进程超时 30s
        async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
            resp = await client.post(url, json={"skill": skill, "input": input}, headers=headers)
        if resp.status_code >= 400:
            try:
                body: Any = resp.json()
            except Exception:  # noqa: BLE001
                body = resp.text[:300]
            _log(f"invoke_skill: [{_ctx(context)}] skill={skill!r} -> HTTP {resp.status_code}: {str(body)[:300]}")
            return p.ToolResult(data=_skill_http_error_payload(resp.status_code, body, skill))
        data = resp.json()
        if isinstance(data, dict):
            data = await _resolve_skill_plan_result(data, skill, input)
        _log(
            f"invoke_skill: [{_ctx(context)}] skill={skill!r} -> status={data.get('status') if isinstance(data, dict) else data} "
            f"mode={data.get('mode') if isinstance(data, dict) else None} exit={data.get('exit_code') if isinstance(data, dict) else None}"
        )
        return p.ToolResult(data=data)
    except Exception as exc:  # noqa: BLE001 - 工具内吞错并回执，避免打断会话
        _log(f"invoke_skill: [{_ctx(context)}] skill={skill!r} -> 异常 {type(exc).__name__}: {exc}")
        return p.ToolResult(
            data={
                "status": "failed",
                "skill": skill,
                "error": f"技能调用失败（{type(exc).__name__}）：{exc}",
            }
        )


# 定义层工具名 -> ToolRef（@p.tool 产物即 ToolEntry，是合法 ToolRef）
BUILTIN_TOOLS: dict[str, Any] = {
    "journey_node_counter": journey_node_counter,
    "variable_update": variable_update,
    "tavily_search": tavily_search,
    "transfer_to_human": transfer_to_human,
    "invoke_skill": invoke_skill,
}


def resolve_tool(name: str, *, instance_id: str = "") -> Any:
    """按定义层工具名解析 ToolRef；内置未命中则查 remote 远程工具。

    `instance_id` 用于 remote 工具的实例级隔离（版本化/草稿并存不互相覆盖）。
    """
    if name in BUILTIN_TOOLS:
        return BUILTIN_TOOLS[name]
    # remote 远程服务工具（通用 HTTP 内核，见 http_tools.py）——loader 装配时
    # register_remote_tools 已按 schema 声明生成；此处兜底解析。
    from app.services.http_tools import resolve_remote_tool

    return resolve_remote_tool(name, instance_id=instance_id)


def builtin_tool_catalog() -> list[dict[str, Any]]:
    """内置工具目录（定义层「工具」编辑器 builtin 来源的候选 + 定义）。

    从 @p.tool 装饰产物（ToolEntry.tool）序列化——**runtime 代码是内置工具定义的
    唯一事实源**，定义层手写描述/schema 会与实现漂移；编辑器选内置工具即带出本目录
    的定义（id/name = 内置工具名 = BUILTIN_TOOLS 键，resolve_tool 按名命中）。
    description 取 docstring 首段（实现细节说明留在代码里，不灌给 LLM）。
    """
    catalog: list[dict[str, Any]] = []
    for name, entry in BUILTIN_TOOLS.items():
        tool = entry.tool
        required = list(tool.required or [])
        properties: dict[str, Any] = {}
        fields: list[dict[str, Any]] = []
        for pname, descriptor_pair in (tool.parameters or {}).items():
            descriptor: dict[str, Any] = (
                descriptor_pair[0] if isinstance(descriptor_pair, tuple) else descriptor_pair
            )
            ptype = str(descriptor.get("type") or "string")
            prop: dict[str, Any] = {"type": ptype}
            if ptype == "array" and descriptor.get("item_type"):
                prop["items"] = {"type": str(descriptor["item_type"])}
            if descriptor.get("enum"):
                prop["enum"] = list(descriptor["enum"])
            desc = str(descriptor.get("description") or "")
            if desc:
                prop["description"] = desc
            properties[pname] = prop
            fields.append(
                {
                    "name": pname,
                    "type": ptype,
                    "required": pname in required,
                    "desc": desc,
                }
            )
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        }
        if required:
            schema["required"] = required
        summary = (tool.description or "").strip().split("\n\n")[0].strip()
        catalog.append(
            {
                "name": name,
                "description": summary,
                "input_schema": schema,
                "input_fields": fields,
                "consequential": bool(tool.consequential),
                "timeout_seconds": 30.0,
                # 工具级配置字段（编辑器按此渲染输入项，存 definition.tools[].config）
                "config_fields": BUILTIN_TOOL_CONFIG_FIELDS.get(name, []),
            }
        )
    return catalog
