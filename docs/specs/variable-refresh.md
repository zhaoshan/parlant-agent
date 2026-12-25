# 同轮工具写变量后刷新上下文变量（runtime EngineHooks）

> 2026-12-25。问题：一轮客户消息开始时 Parlant 引擎只调用一次 `_initialize_response_state()` 加载
> `context.state.context_variables`；journey tool 节点（如 `get_customer_profile`）在 preparation
> iteration 内执行并通过 `variable_mappings` / 内置 `variable_update` 写入 `ContextVariableStore` 后，
> 引擎不会重载快照，导致后续追加迭代的指南匹配（例如 `gdl_risk_first` 依据旧 `risk_assessed=false`）
> 与最终回复仍使用旧值；新值要到下一轮客户消息才生效。

## 方案

在 runtime 新增 B 类扩展 `app/extensions/variable_refresh.py`，挂官方
`EngineHooks.on_preparation_iteration_end`（工具执行之后、下一轮追加迭代匹配之前）：

- 仅当 `context.state.iterations[-1].executed_tools` 非空时刷新（无工具迭代跳过，避免无谓 DB 读取）；
- 从 `get_runtime().server.container[ContextVariableStore]` 重新读取当前变量值；
- 变量作用域与取值优先级对齐引擎 `_load_context_variables`：
  - 变量：`agent:<agent_id>` tag + 无标签变量 + `agent.tags`；
  - key 优先级：`customer.id` > `tag:<customer tag>` > `agent:<agent_id>` > `DEFAULT`；
- 只读取 `ContextVariableStore` 已有值（`list_values`），不调用变量绑定的 freshness tool（避免重复外部调用）；
- 失败仅 WARNING 日志，不影响主链路，hooks 始终返回 `CALL_NEXT`；
- 在 `configure_engine_hooks` 注册；不修改 Parlant 源码。

## 验收标准（EARS）

- **AC-VARF-01** WHEN 一轮 preparation iteration 执行了工具（`executed_tools` 非空），THE SYSTEM SHALL
  在 `on_preparation_iteration_end` 重新读取 `ContextVariableStore` 并替换
  `context.state.context_variables`，使工具刚写入的变量值对后续迭代/消息生成生效。
- **AC-VARF-02** IF 本轮 iteration 未执行任何工具，THEN THE SYSTEM SHALL 跳过刷新且不访问变量存储，
  hook 返回 `CALL_NEXT`。
- **AC-VARF-03** WHEN 刷新变量，THE SYSTEM SHALL 严格按引擎同款作用域与优先级取值：
  `customer_id > tag:<customer tag> > agent:<agent_id> > DEFAULT`，且只包含
  `agent:<id>` tag / 无标签 / `agent.tags` 声明的变量；缺失值变量不出现在快照中。
- **AC-VARF-04** IF 变量存储读取异常，THEN THE SYSTEM SHALL 记录 WARNING、保留旧快照不影响对话，
  并返回 `CALL_NEXT`。
- **AC-VARF-05** WHEN `configure_engine_hooks` 装配完成，THE SYSTEM SHALL 已将变量刷新 hook 注册到
  `on_preparation_iteration_end`；刷新过程不得调用任何变量 freshness 工具或外部服务。

## AC → 测试映射

| AC | 测试 |
|---|---|
| AC-VARF-01 / 02 / 03 / 04 / 05 | `parlant-agent-runtime/tests/test_variable_refresh.py` |
