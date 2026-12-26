"""remote 远程服务工具：通用 HTTP 调用内核 + 按 schema 声明生成工具实例。

背景：前端构建页「新建工具」支持 `source: remote`，但之前只落在 schema 字段上，
loader 的 resolve_tool 只认内置工具 → remote 工具无法真正被引擎调用。本模块把
remote 工具变成**可执行的 HTTP 工具**：

- `make_http_tool(tool_def)`：按 schema 的工具声明（method/url/headers/
  input_schema）生成一个绑定配置的 ToolEntry——用 `_tool_decorator_impl` + 合成
  `__signature__`（@p.tool 装饰器按 inspect.signature 读参数，合成签名让每个
  remote 工具对 LLM 暴露自己的业务参数）。
- 函数体 = 通用 HTTP 内核 `_http_call`：发起请求，支持传入动态 header 与
  request_body，并自动注入 `context.customer_id`。

URL/body 映射规则（远程工具声明即按此写）：
1. url 模板可含 `{param}` 占位：调用时用同名的业务参数填充（如
   `http://127.0.0.1:8300/customer/{customer_id}`）；
2. 未用 `{param}` 占位且不在 body 里的 `customer_id`：自动从 context 注入
   （引擎的会话维度客户，随客户身份切换，见 docs/06-dev-process/02）；
3. GET：剩余业务参数拼成 query string；POST：剩余业务参数进 JSON body；
4. 固定 header 来自声明 `headers`，动态 header 经 `headers` 参数（JSON 字符串）
   传入并合并（LLM 可按需覆盖）；
5. `request_body` 参数（JSON 字符串）存在时整体覆盖 body（精细化控制）。

⚠️ 安全/沙箱问题（SSRF、任意 URL 等）当前不处理，列为待办（需求文档备注）。
"""

from __future__ import annotations

import inspect
import json
from typing import Any, Callable

import httpx
import structlog

import parlant.sdk as p
from parlant.core.services.tools.plugins import _tool_decorator_impl  # noqa: SLF001

logger = structlog.get_logger()

# 工具注册表：schema 声明的 remote 工具名 -> 生成的 ToolEntry
# 以 (instance_id, tool_id) 为 key：同一工具名在 {agent}@1.0.1 / @1.0.2 / @draft
# 同时加载时互不覆盖；instance_id 为空保留旧调用方式（单实例/测试兼容）。
_REMOTE_TOOLS: dict[tuple[str, str], Any] = {}

# runtime 容器注入（agent_loader.load 时调用），供 variable_mappings 结果回写写变量存储
_container: Any = None


def set_runtime_services(container: Any) -> None:
    """注入 p.Server 的容器（供结果回写访问 ContextVariableStore/AgentStore）。"""
    global _container
    _container = container


def register_remote_tools(tools: list[Any], *, instance_id: str = "") -> list[str]:
    """按 AgentDefinition 的 tools 声明生成/注册 remote 工具，返回新注册的工具名。

    tools: definition.tools.tools（ToolDef 列表）。仅处理 source == "remote"。
    工具按 `(instance_id, tool_id)` 隔离，避免版本化/草稿实例同 pod 互相覆盖。
    """
    registered: list[str] = []
    for t in tools:
        if (t.source or "builtin") != "remote":
            continue
        entry = make_http_tool(t, instance_id=instance_id)
        # 同名重注册 = 覆盖（与 parlant PluginServer.enable_tool 语义一致）：
        # 旧实现"同名跳过"会让首次注册的配置永久生效——published 先加载（无
        # variable_mappings 的旧声明）后，草稿的 mappings/URL 修改永远进不了闭包。
        # 工具按名全局共享，后加载者覆盖（草稿试跑期草稿生效；发布后 published
        # 重载再覆盖回来，同配置无感）。配置变化时留痕。
        key = (instance_id, t.id)
        if key in _REMOTE_TOOLS:
            logger.info(f"[remote-tool:{t.id}] 实例 {instance_id or '-'} 重注册")
        _REMOTE_TOOLS[key] = entry
        # 兼容旧定义按 name 引用（canonical 仍为 id）；仅在 name 未占用时建别名
        if t.name and t.name != t.id:
            alias_key = (instance_id, t.name)
            _REMOTE_TOOLS.setdefault(alias_key, entry)
        registered.append(t.id)
    return registered


def resolve_remote_tool(name: str, *, instance_id: str = "") -> Any:
    """按定义层工具引用（canonical=ToolDef.id，兼容旧 name）取 remote ToolEntry。"""
    key = (instance_id, name)
    if key in _REMOTE_TOOLS:
        return _REMOTE_TOOLS[key]
    if instance_id and ("", name) in _REMOTE_TOOLS:
        return _REMOTE_TOOLS[("", name)]
    available = sorted(k[1] for k in _REMOTE_TOOLS)
    raise KeyError(f"未知 remote 工具 '{name}'，可用：{available}")


def make_http_tool(tool_def: Any, *, instance_id: str = "") -> Any:
    """把一个 remote 工具声明生成绑定了配置的 ToolEntry（按实例命名空间隔离）。

    tool_def: app.models.definition.ToolDef（id/name/description/method/url/
    headers/input_schema/timeout_seconds/consequential）。
    函数体闭包捕获 method/url/headers/timeout；业务参数签名由 input_schema
    的 properties 合成（额外注入可选 headers/request_body 两个控制参数）。
    """
    base_name = tool_def.name or tool_def.id
    # 实例级唯一工具名/ToolId：避免 PluginServer 全局同名覆盖；空 instance_id 保持旧名
    if instance_id:
        import hashlib as _hashlib

        tag = _hashlib.sha256(instance_id.encode("utf-8")).hexdigest()[:8]
        name = f"{base_name}__{tag}"
    else:
        name = base_name
    method = (tool_def.method or "GET").upper()
    url_template = tool_def.url or ""
    static_headers: dict[str, str] = dict(tool_def.headers or {})
    timeout = float(tool_def.timeout_seconds or 30.0)
    consequential = bool(tool_def.consequential) if tool_def.consequential is not None else True
    description = tool_def.description or f"调用远程服务 {name}（{method} {url_template}）"
    # 结果 → 变量回写映射（{变量名: 结果取值路径}，见 _write_mapped_variables）
    variable_mappings: dict[str, str] = dict(tool_def.variable_mappings or {})

    props: dict[str, Any] = (tool_def.input_schema or {}).get("properties") or {}
    # 必填参数取 input_schema.required（此前被丢弃 → 引擎 tool.required 为空 →
    # 缺参也照发 HTTP → 远程服务 422）。合成签名时必填参数**不带默认值**
    # （parlant：无默认值 = required，plugins.py _find_required_params）；引擎对
    # required 缺参会 CANNOT_RUN 并回传 missing_data，模型须先问客户再调用。
    # 控制参数 headers/request_body 恒为可选。
    required: set[str] = set((tool_def.input_schema or {}).get("required") or [])

    async def _http_call(context: p.ToolContext, **kwargs: Any) -> p.ToolResult:
        return await _http_invoke(
            name=name,
            method=method,
            url_template=url_template,
            static_headers=static_headers,
            timeout=timeout,
            variable_mappings=variable_mappings,
            context=context,
            kwargs=kwargs,
        )

    # 合成签名：必填业务参数（无默认值）+ 可选业务参数 + 控制参数 headers/request_body（可选）
    sig_params: list[inspect.Parameter] = [
        inspect.Parameter("context", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=p.ToolContext)
    ]
    for pname in props:
        if pname in required:
            sig_params.append(
                inspect.Parameter(pname, inspect.Parameter.KEYWORD_ONLY, annotation=str)
            )
        else:
            sig_params.append(
                inspect.Parameter(pname, inspect.Parameter.KEYWORD_ONLY, default=None, annotation=str)
            )
    for ctrl in ("headers", "request_body"):
        sig_params.append(
            inspect.Parameter(ctrl, inspect.Parameter.KEYWORD_ONLY, default=None, annotation=str)
        )
    _http_call.__signature__ = inspect.Signature(sig_params, return_annotation=p.ToolResult)
    _http_call.__annotations__["return"] = p.ToolResult

    entry = _tool_decorator_impl(
        name=name,
        description=description,
        consequential=consequential,
    )(_http_call)
    return entry


async def _http_invoke(
    *,
    name: str,
    method: str,
    url_template: str,
    static_headers: dict[str, str],
    timeout: float,
    variable_mappings: dict[str, str],
    context: p.ToolContext,
    kwargs: dict[str, Any],
) -> p.ToolResult:
    """通用 HTTP 执行内核（见模块 docstring 的 URL/body 映射规则）。"""
    args = dict(kwargs)
    headers = dict(static_headers)

    # 先剔除 None 值入参：LLM 对可选参数常显式传 null（input_schema 有该属性就会传），
    # 不剔除会导致 ① "customer_id" in args 为 True 跳过自动注入 → URL 拼出 /customer/None
    # （2026-11-30 实测 404）；② headers=None 混进 remaining 变成 query 参数。
    args = {k: v for k, v in args.items() if v is not None}

    # 动态 header（JSON 字符串，LLM 可按需传）
    if args.get("headers"):
        try:
            dyn = json.loads(args.pop("headers"))
            if isinstance(dyn, dict):
                headers.update({str(k): str(v) for k, v in dyn.items()})
        except ValueError:
            logger.warning(f"[remote-tool:{name}] headers 非 JSON，忽略: {args['headers']!r}")
    else:
        args.pop("headers", None)  # 防御：空串等 falsy 非 None 值也不进 remaining

    # request_body（JSON 字符串）整体覆盖 body
    request_body = args.pop("request_body", None)

    # 客户维度自动注入（未显式给 customer_id 时）
    if "customer_id" not in args and context.customer_id:
        args["customer_id"] = context.customer_id

    # URL：{param} 占位替换（用同名业务参数）
    url = url_template
    consumed: set[str] = set()
    for pname, pval in args.items():
        token = "{" + pname + "}"
        if token in url:
            url = url.replace(token, str(pval))
            consumed.add(pname)

    # 剩余参数：GET -> query；POST -> body（request_body 优先覆盖）
    remaining = {k: v for k, v in args.items() if k not in consumed}
    params: dict[str, Any] = {}
    body: Any = None
    if method in ("GET", "DELETE", "HEAD"):
        params = remaining
    elif method in ("POST", "PUT", "PATCH"):
        if request_body:
            try:
                body = json.loads(request_body)
            except ValueError:
                body = {"_raw": request_body}
        elif remaining:
            body = remaining

    # 失败日志统一带出调用入参（method/url/params/body），否则 ConnectTimeout 这类
    # 异常只有一行报错，无法分辨是地址不通还是参数拼装错（2026-11-07 排查实证）。
    call_info = (
        f"method={method} url={url}"
        f" params={json.dumps(params, ensure_ascii=False) if params else '{}'}"
        f" body={json.dumps(body, ensure_ascii=False)[:1000] if body is not None else 'None'}"
    )
    try:
        # trust_env=False：本机系统代理（macOS :7899）会劫持 127.0.0.1 请求导致
        # 502（见 CLAUDE.md 五.4）；remote 服务为内网/本地，强制直连。
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.request(
                method=method,
                url=url,
                params=params if params else None,
                json=body,
                headers=headers or None,
            )
    except httpx.HTTPError as exc:
        logger.warning(f"[remote-tool:{name}] HTTP 请求失败: {type(exc).__name__}: {exc} | {call_info}")
        return p.ToolResult(data={"error": f"{type(exc).__name__}: {exc}"})

    try:
        data = resp.json() if resp.content else None
    except ValueError:
        data = {"status": resp.status_code, "text": resp.text[:2000]}

    if resp.status_code >= 400:
        logger.warning(f"[remote-tool:{name}] HTTP {resp.status_code}: {url} -> {data} | {call_info}")
        return p.ToolResult(
            data={
                "error": f"HTTP {resp.status_code}",
                "detail": data,
                "url": url,
                "method": method,
            }
        )
    # 成功也留痕（info）：验证"哪次调用带了什么参数/返回多少"全靠它——
    # 变量通道的自动调用不在 engine.not_prepared 日志里，只能靠这里观测。
    logger.info(f"[remote-tool:{name}] HTTP {resp.status_code}: {url} | {call_info} -> {json.dumps(data, ensure_ascii=False)[:300] if data is not None else 'None'}")
    # 成功响应：按声明的 variable_mappings 把结果回写变量（摘掉了变量 tool 绑定后，
    # 这就是订单状态类变量的唯一写入通道；失败/超时不写，保持旧值）
    if variable_mappings:
        await _write_mapped_variables(name, context, variable_mappings, {"status": resp.status_code, "data": data})
    return p.ToolResult(data={"status": resp.status_code, "data": data})


def _resolve_path(obj: Any, path: str) -> tuple[bool, Any]:
    """点号路径取值：基于 ToolResult.data 结构寻址，支持列表下标。

    例：{"data": {"orderStatus": "已确认"}} + "data.orderStatus" -> (True, "已确认")
    路径任一段不存在 / 类型不符 -> (False, None)（不视为错误，仅跳过该变量）。
    """
    cur = obj
    for seg in path.split("."):
        if isinstance(cur, dict):
            if seg not in cur:
                return False, None
            cur = cur[seg]
        elif isinstance(cur, list):
            if not seg.isdigit() or int(seg) >= len(cur):
                return False, None
            cur = cur[int(seg)]
        else:
            return False, None
    return True, cur


async def _write_mapped_variables(
    tool_name: str,
    context: p.ToolContext,
    mappings: dict[str, str],
    result_data: Any,
) -> None:
    """把工具结果按 mappings 声明回写 ContextVariableStore（key=customer_id）。

    变量解析与 builtin variable_update 同款：agent tag + agent.tags + 无标签。
    单变量解析失败/未声明/取不到值只跳过并记日志，绝不影响工具返回值。
    """
    if _container is None:
        logger.warning(f"[remote-tool:{tool_name}] variable_mappings 已声明但容器未注入，跳过回写")
        return
    try:
        from parlant.core.agents import AgentStore
        from parlant.core.context_variables import ContextVariableStore
        from parlant.core.tags import Tag

        agent_store = _container[AgentStore]
        cv_store = _container[ContextVariableStore]
        agent = await agent_store.read_agent(p.AgentId(context.agent_id))

        vars_by_name: dict[str, Any] = {}
        for tag in ([Tag.for_agent_id(agent.id).id] + [t.id for t in agent.tags] + [""]):
            for var in await cv_store.list_variables(tags=[tag] if tag else []):
                vars_by_name.setdefault(var.name, var)

        written: list[str] = []
        for var_name, path in mappings.items():
            var = vars_by_name.get(var_name)
            if not var:
                logger.warning(f"[remote-tool:{tool_name}] variable_mappings 变量未声明: {var_name}")
                continue
            found, value = _resolve_path(result_data, path)
            if not found or value is None:
                logger.info(f"[remote-tool:{tool_name}] 路径 {path!r} 未取到值，跳过变量 {var_name}")
                continue
            await cv_store.update_value(var.id, context.customer_id, value)
            written.append(f"{var_name}<={path}")
        if written:
            logger.info(f"[remote-tool:{tool_name}] 结果回写变量 [{context.customer_id}]: {', '.join(written)}")
    except Exception as exc:  # noqa: BLE001 - 回写是旁路能力，绝不阻断工具返回
        logger.warning(f"[remote-tool:{tool_name}] 结果回写失败（忽略）: {exc!r}")
