# 证据归一化 · Rerank · 多信源融合实现方案（evidence-fusion）

> 实施状态：**阶段 1 已实现**（2026-12-23）——server 技能输出契约（JSON Schema/adapter/sample 预检、采集层结构化截断）、runtime 归一化/去重/确定性打分过滤/注入替换/span/配置/测试；阶段 2（冲突判定/LLM 批量判定/MySQL 平台配置）与阶段 3（Settings UI 等）待实施。

> 目标：对 `tavily_search`、RAGFlow 检索器（global / guideline / journey state）、`invoke_skill` 三类结果统一做
> **归一化 → 相关性打分/过滤/去重 → 多信源融合与冲突判定 → 注入 LLM**，去掉低相关结果、综合多信源取高置信结论，
> 多源分散/矛盾时明确提示「多个数据源数据矛盾，建议用户核实」，并消除原始长文本直接进 prompt 导致 98k 字符的问题。
>
> 依据前序设计讨论：技能侧声明输出契约（JSON Schema）+ 确定性代码转换；不绑定东财特定结构；低置信度不静默为空；
> 配置分「平台配置（MySQL）」与「Agent 配置（定义层 Mongo）」两层；LLM 抽取/判定为单次批量调用且可降级。

## 1. 范围

- **输入参与融合**：`tavily_search`、`ragflow_http` 检索器结果（`metadata.retriever_id`）、`invoke_skill`（script / llm 模式）成功输出。
- **暂不参与**：`journey_node_counter`、`variable_update`、`transfer_to_human`、失败/带 `error` 的 ToolResult（原样保留给 LLM 说明）。
- **不做**：用 LLM 将技能输出转换成统一契约（转换必须确定性）；本阶段不改造所有存量技能代码，契约是可选增强 + 通用兜底。
- **可选后续**：remote HTTP 工具纳入、LLM reranker、批量/离线评估。

## 2. 总体架构

```
              ┌────────────── 数据源 ──────────────┐
              │ tavily_search │ RAGFlow retriever │ invoke_skill │
              └───────┬───────────────┬─────────────┬───────────┘
                      ▼               ▼             ▼
        [1] Normalizer（确定性纯函数）
            - skill：Server 执行时携带 output_contract（JSON Schema + adapter），output 解析/pointer/字段映射 → canonical
            - 无契约 / 老技能：通用 JSON 探测（对象数组拆条、key 签名分组、数字序列聚合）+ 文本切块
            - tavily / retriever：各自字段适配
            输出：EvidenceItem[] + parse_mode/warnings/truncated/rejected_count
                      ▼
        [2] Dedupe + Relevance Scorer
            - URL/文本去重；跨源命中计数
            - final = α·source_score + β·embedding_sim + γ·multi_source + δ·recency
            - 低于 min_final_score 丢弃；top_k 截断；embedding 不可用降级确定性打分
                      ▼
        [3] Multi-source Fusion & Conflict Judge（仅多条存活时）
            - 确定性：数值（容差）/日期/名称抽取与一致性对比
            - 语义：单次批量 LLM 调用（可关/超时可降级）
            - 状态：ok | no_results | low_confidence | conflict
                      ▼
        [4] Injection（on_generating_messages，retrieval hook 之后）
            - 原地替换三类 tool_events 的 data 为紧凑统一 evidence block（或统一 evidence_fusion 事件）
            - 失败工具事件原样保留
            - 低置信/冲突/无结果写入结构化 directive
                      ▼
        [5] Observability：Langfuse span `evidence_fusion` + 结构化日志
```

### 2.1 触发时机（已验证 SDK 行为）

- `EngineHooks.on_generating_messages` 在准备迭代结束、消息生成前调用（`parlant/core/engines/alpha/engine.py`）；
  RAGFlow 检索器在 `app/extensions/retrieval.py::on_generating_messages` 中 await/注入 `tool_events`。
- `context.state.tool_events` 是 `list[EmittedEvent]`，每项 `data = {"tool_calls":[{tool_id, arguments, result:{data, metadata, control,...}}]}`；
  在同一 hook 链中由后注册的 fusion hook 读取并原地重写/替换列表项（`EmittedEvent` 为普通 dataclass，可重建后替换）。
- **注册顺序**：`configure_engine_hooks` 中 retrieval hook 先注册，evidence_fusion hook 最后注册，确保三类证据已齐。

## 3. 统一契约

### 3.1 技能侧静态声明（`output_contract`）

- 位置：`SKILL.md` frontmatter 的 `output_contract` 字段（或包内 `output_contract.json`，二选一，导入时合并）；存技能元数据（MySQL `skills` 增加 `output_contract JSON NULL` 列，`ensure_schema` 幂等迁移 + 兼容无契约老技能）。
- 结构（JSON Schema 标准 + 可选适配映射）：

```yaml
output_contract:
  contract_version: "1.0"
  format: json            # json | text
  schema:                 # 标准 JSON Schema（描述技能 output JSON 结构；推荐直接使用 canonical results 结构）
    type: object
    properties:
      results:
        type: array
        items: { "$ref": "canonical://evidence_item" }
    required: [results]
  adapter:                # 可选：旧格式映射（JSON Pointer RFC 6901 + 字段别名）
    items_pointer: /data/list
    fields:
      title: [title, name]
      content: [content, summary, text]
      source: [source, site]
      url: [url, jumpUrl]
      score: [score]
      published_at: [publishTime, date]
```

- 统一输出契约（canonical，runtime 内部/证据块格式，`schema_version: 1`）：

```json
{
  "schema_version": 1,
  "source": "skill:eastmoney_financial_search",
  "parse_mode": "contract|generic|text|raw_fallback",
  "truncated": false,
  "warnings": [],
  "items": [
    {"title": "...", "content": "...", "source": "东财", "url": "...",
     "score": 0.86, "published_at": "2026-04-24", "meta": {}}
  ]
}
```

- `content` 或 `title` 至少一个非空；未知字段保留在 `meta`（schema `additionalProperties: true`），空结果 `items: []` 合法。

### 3.2 契约校验与契约测试

- 导入/预检（`SkillService` + `/api/skills/{id}/preflight`、`/test`）：
  - 校验 `output_contract` 本身合法（JSON Schema 语法、pointer 语法、字段映射类型）；非法 → `SkillError(422, ..., SKILL_INVALID_SPEC)`。
  - 若技能包附带样本（`samples/*.json` 或 frontmatter `output_sample`），预检用 normalizer 跑样本，必须产出合法 canonical items；失败阻断并返回原因。
- 运行期：实际 `output` 不符合契约时不中断对话、不静默——记录 `schema_violation` 到 span/日志，走降级链。
- 老技能无契约：直接走通用探测，`parse_mode=generic`，向后兼容。

### 3.3 技能返回路径

- `invoke_skill` 成功（`status=ok`）才进入融合；失败（`status=failed` / 带 `error` / HTTP 错误结构化 payload）原样保留。
- server 内部 invoke 成功响应增加可选字段：`output_contract`（契约）与 `structured`（若 `output` 可解析为 JSON）；保留原始 `output`/`truncated`，不改既有字段语义。
- runtime `invoke_skill` 把 `output`、`output_contract`、`structured` 原样放入 ToolResult.data；normalizer 优先用 `structured`，否则解析 `output`。
- 脚本约定（文档化，非强制）：业务 JSON 写 stdout、日志写 stderr，降低解析失败率；server 已分别捕获 stdout/stderr（stderr 仅排障保留，不入融合）。

### 3.4 通用 Normalizer（不绑定东财）

优先级：
1. 契约 `schema` 校验 + `adapter` 映射（`items_pointer` 定位；`fields` 别名映射）；
2. 无契约/映射失败 → 通用 JSON 探测：
   - 递归定位记录数组（顶层 list 或 `results/items/records/rows/data/list` 等包装键）；
   - 对象按 key 签名分组（资讯/行情/研报等不同类型仅影响文本渲染，不影响逐条打分）；
   - 每条对象渲染摘要文本：优先 `title/name/content/summary/description/text/date/publish_time/url/source` 等键，其余标量字段 `键: 值` 拼入并截断；嵌套对象展开一层；
   - 数组上限 `max_items`（默认 30，超出截断并标 `truncated`）；纯数字/时间序列数组（如 `[{date, close}...]` 长度 > 阈值且全为数值记录）聚合为单条摘要；
   - 非对象/空元素计入 `rejected_count` 并跳过；
3. JSON 解析失败 / 非 JSON → 纯文本切块（标题/空行/编号/列表符，每块 ≤ 500 字符，兜底整段）→ `parse_mode=text`；
4. 全部失败 → 原文截断为单条 raw item + `parse_mode=raw_fallback` + `truncated`。

其他适配：
- **tavily_search**：解析 `results[]`，`title/url/content/score/published_date` → `published_at`；`score_raw=score`。
- **RAGFlow retriever**：`data.results[]`（`content/source/score`），source 附 `retriever_id`/`title`；空结果记 `no_results`。
- **文本型技能**：`output` 字符串按上述文本切块；`parse_mode=text`。

## 4. 打分、过滤与去重

### 4.1 公式

```
final_score = α·source_score + β·embedding_sim + γ·multi_source + δ·recency
```

- `source_score`：源分数归一化 0~1（tavily `score`、RAGFlow `similarity`）；缺省用中性值（0.5）并记 warning。
- `embedding_sim`：query 与 item 文本（title+content 截断）的 embedding 余弦相似度（clamp 0~1）；query 与 items 一次批量请求；embedding 不可用/超时 → 该分量置 0 并按可用权重重新归一化（`α/(α+γ+δ)` 等），记降级标记。
- `multi_source`：同事实/同内容被 ≥2 个独立来源命中（去重聚类后）时取 1，否则 0；也可按源数 `min(1, (n-1)/2)`。
- `recency`：由 `published_at` 距今天数指数衰减 0~1；无日期为 0；`δ=0` 默认关闭。
- 默认权重：`α=0.4, β=0.5, γ=0.1, δ=0`（和为 1，校验必须和为 1 允许误差 1e-6）。
- 过滤：`final_score < min_final_score`（默认 0.45）丢弃；存活按分数降序取 `top_k`（默认 6）。

### 4.2 去重与跨源合并

- **规范文本**：对每个 canonical item 的标题+正文（tavily `title+content`、retriever `content`、skill 归一化渲染文本，而非原始信封/stdout）做文本规范化：Unicode NFKC、去除零宽/控制字符、所有连续空白（空格/换行/Tab）折叠为单个空格、首尾 trim、常见标点全角转半角并去除尾部标点、ASCII 小写。规范化后空格/换行差异不影响去重。
- URL 归一化（去 utm_* 参数、尾斜杠、http/https 与大小写 host 归一）。
- 无 URL 时：**精确键** = 规范化文本（title + 前 200 字）；**近重复** = 规范化全文（截取至约 2000 字）的 3-gram shingle simhash（64bit），海明距离 ≤3 视为重复（避免开头广告/时间戳不同导致前缀法漏判）。
- 顺序：先精确去重 + 近重复聚类合并（保留最高源分数/合并文本），再做相关性打分，减少 embedding 调用。
- 重复条目保留最高 `final_score` 的呈现、合并 `sources[]` 与 `multi_source_count`、保留 `url` 列表；多源命中参与 γ 加权与后续置信度提升。

### 4.3 截断顺序（先过滤去重，最后截断）

**禁止在解析/过滤之前把 JSON 字符串粗暴截断**（现有 server `_compact_and_truncate` 超过 8000 字符会把合法 JSON 换成 `{"_truncated":true,"preview":"前8000字"}`，导致对象数组在正常化前就丢失，必须先改造）：

1. **采集层**：server 脚本 stdout / runtime LLM output 的抓取上限提高且可配（JSON 建议 ≥256KB、文本 ≥32KB）；超限时先解析 JSON 做**结构化截断**（保留信封/契约字段，截断记录数组并标 `_omitted_count`/`_truncated`），不截断成 preview 文本；非 JSON 文本才按字符截断。
2. **解析/归一化**：解析全部条目为 canonical items（单字段超长做安全上限如 4000 字，但不做相关性截断/不丢弃尾部条目）。
3. **确定性事实抽取**：在截断前从完整正文抽取数值/日期/名称（避免关键数值在文末被截掉）。
4. **去重**（精确 + 近重复）→ **相关性打分/过滤**（embedding 可用 title+正文，输入按 embedding 窗口截取如 1000 字；低分丢弃）。
5. **融合/冲突判定**：对存活 top 条目做确定性比对 + 可选 LLM 单次批量判定（LLM 输入按 `max_item_chars` 摘要）。
6. **最终注入截断**：此时才按 `max_item_chars`（默认 600）裁剪每项正文、按 `max_prompt_chars`（默认 12000）裁剪整个证据块，并透传 `truncated` 标记。

## 5. 多信源融合与冲突判定

### 5.1 确定性判定（先做，覆盖数值/日期/名称）

- 批量规则抽取（毫秒级，无 LLM）：数值+单位/百分比、日期（ISO/中文日期归一）、主体名称/代码（从 item 文本/title/meta）。
- 对同指标/同实体跨源数值：相对差 ≤ `conflict_tolerance`（默认 0.005，即 0.5%）→ 一致；否则 conflict。
- 日期/名称规范化后不一致 → conflict（看上下文可归为不同主体则不算）。
- 一致时：取 `final_score` 最高（并列时多源命中数高者）的结果为主证据，其他作为佐证附注（保留来源）。

### 5.2 语义判定（可选 LLM 单次批量调用）

- 触发条件：`use_llm_judge=true` 且存活条目 ≥2；文本型/语义矛盾（如「已正式发布」vs「仍为征求意见稿」）。
- **单次调用**：所有存活 item 摘要（≤ `llm_max_items`=12，每条截断）一次发送，要求返回严格 JSON：
  `{items:[{id, claims:[{subject,value,date?}]}], conflicts:[{claim, sources:[{id,value}], verdict:"agree|conflict|insufficient"}]}`；
  超限时分片（每片 ~10 条、并发 ≤2）。
- 可选合并相关性 LLM rerank 到同一次调用（`use_llm_rerank`），避免多次往返；单次超时 `llm_timeout_seconds=8`。
- 失败/超时/JSON 非法：忽略 LLM 结果，保留确定性结论并记 warning，不阻断对话。

### 5.3 结果状态与注入指令

| 状态 | 条件 | 注入内容 |
|---|---|---|
| `ok` | 有存活证据且无冲突 | 主证据（高置信，带 sources/url）+ 佐证摘要；`truncated` 透传 |
| `conflict` | ≥1 组矛盾 | `evidence_conflict: true` + `conflicts:[{claim, values:[{source,value}]}]` + directive「多个数据源数据矛盾，回答时必须说明存在分歧并建议用户核实，不得将单一数值/结论作为确定事实」 |
| `low_confidence` | 有候选但全部被过滤 | `insufficient_evidence: true, reason=low_confidence, max_score=<最高原分>, dropped_count=N` + directive「未获取到足够置信度的资料，应说明暂未查到可靠信息/建议用户核实或转人工，不得凭记忆编造具体数据」；不携带低分原文 |
| `no_results` | 无任何候选（源空/未返回） | `insufficient_evidence: true, reason=no_results` + 同 directive（未检索到相关资料） |

### 5.4 注入与替换

- 在 `on_generating_messages`（retrieval 之后）：收集本轮可融合的 `tool_events`（识别 `tavily_search`、`invoke_skill`、`metadata.retriever_id` 的检索器事件）。
- 将被融合事件的 `result.data` 替换为紧凑统一证据块（`{"evidence_fusion": {...}}` 或 canonical + directive），保证 LLM 不再看到被丢弃的低分原文；失败/非融合事件原样保留。
- 注入块大小硬上限（`max_prompt_chars` 默认 12000 字符，超出按分数截断并标 `truncated`），解决长 prompt。
- 开关 `enabled=false` 时 hook 直接 no-op，行为与今天完全一致；融合过程任何异常 `try/except` 记录 warning 并保持原始 tool_events 不变。

## 6. 配置与分发

### 6.1 配置项

| 字段 | 默认 | 约束 |
|---|---|---|
| `enabled` | `true`（可先灰度 false） | bool |
| `min_final_score` | 0.45 | 0~1 |
| `top_k` | 6 | 1~20 |
| `weights.{alpha,beta,gamma,delta}` | 0.4/0.5/0.1/0 | ≥0，和为 1 |
| `use_embedding` | true | bool（不可用自动降级） |
| `use_llm_judge` | false（阶段2开启） | bool |
| `use_llm_rerank` | false | bool |
| `conflict_tolerance` | 0.005 | 0~0.2 |
| `max_items` / `max_item_chars` | 30 / 600 | 1~100 / 100~2000 |
| `max_prompt_chars` | 12000 | 1000~50000 |
| `llm_timeout_seconds` | 8 | 1~60 |

### 6.2 两层存储与优先级

- **平台配置（Settings 页 · 平台配置）**：MySQL 新表 `platform_settings(setting_key PK, setting_value JSON, version INT, updated_by, updated_at)`，`ensure_schema` 幂等建表；server `SettingsService` 校验/读写；新增权限 `SETTINGS_WRITE`（已有 `SETTINGS_READ`）；`PUT` 带 `version` 乐观锁冲突返 409；`updated_by` 审计；不写密钥。
- **Agent 配置（Settings 页 · Agent 配置）**：存定义层 `agent-definition.json` 可选块 `evidence_fusion`（Mongo 唯一事实源），**必须走草稿/发布版本流程**（保存 draft → 发布生效），不复制进 MySQL。
- **env 兜底**：`EVIDENCE_FUSION_*` 环境变量默认值。
- 有效配置优先级：**Agent 定义 > 平台配置（MySQL） > env 默认**。
- 分发：runtime 通过 server 内部端点 `GET /api/internal/settings/evidence_fusion` 读取平台配置，短 TTL 缓存（30s，进程内仅作加速）；定义覆盖随 Agent 装载/热加载传入；实际生效值写入 Langfuse span metadata 便于排查。多 pod 正确性以 MySQL/Mongo 为准。

## 7. 可观测性

- Langfuse span `evidence_fusion`（observation type=span）：
  - input：每源候选数/工具名/retriever_id；
  - output：`{status, kept_count, dropped_count, conflict_count, items:[{source,title,score,final_score}], directive}`；
  - metadata：`parse_modes`、`schema_violation`、`warnings`、`degraded`、有效配置摘要、各阶段耗时、`query`；
  - 失败/降级时 level=WARNING/ERROR + status_message。
- 结构化日志 `[parlant-agent] evidence_fusion candidates=N kept=M dropped=K conflicts=C elapsed_ms=...`；不打印密钥；原文摘要截断。

## 8. 耗时预算与降级

| 阶段 | 预算 |
|---|---|
| 归一化/去重/确定性打分/规则冲突 | < 50ms（≤30 条） |
| Embedding 批量（query+items，可内容哈希缓存） | 100~600ms |
| LLM 批量判定（单次；仅启用且存活 ≥2） | 2~6s，超时 8s |
| 注入替换/span | < 20ms |
| 合计 | 确定性模式 0.1~0.7s；LLM 模式 2~7s |

任一阶段异常/超时：保留已完成阶段结果，必要时回退到原始 tool_events，不阻断响应。

## 9. 代码落点

### runtime
- `app/models/definition.py`：`EvidenceFusionConfig` Pydantic（可选 `evidence_fusion`，默认全量，兼容老定义）。
- `app/services/evidence_normalize.py`（新，纯函数）：tavily / retriever / skill 适配、JSON 契约映射与通用探测、文本切块、canonical 模型、去重、打分、LLM 批量判定 prompt/解析、冲突判定、结果状态机。
- `app/services/evidence_judge.py`（可选拆分）：LLM 单次批量调用（复用 `LITELLM_PROVIDER_*`，超时/降级/span）。
- `app/extensions/evidence_fusion.py`（新）：`on_generating_messages` hook + 配置解析 + span + 替换/注入；`configure_engine_hooks` 在 retrieval 之后注册。
- `app/services/builtin_tools.py::invoke_skill`：透传 `output_contract`/`structured`（向后兼容）。

### server
- `app/models/skill.py`、`app/repository/skill_repository.py`、`app/services/skills.py`：`skills.output_contract` 列（ensure_schema 幂等）、契约校验、预检样本契约测试、invoke 响应附带契约（及 `structured`）。
- `app/models/platform_setting.py` / `app/repository/platform_setting_repository.py` / `app/services/platform_settings.py`（新）：MySQL `platform_settings`、校验、乐观锁。
- `app/routers/settings.py`：`GET /api/settings` 增加平台配置段；新增 `PUT /api/settings/{key}`（`SETTINGS_WRITE`）；`GET /api/internal/settings/evidence_fusion`（内部 token）。
- `app/authz/`：`SETTINGS_WRITE` 权限接入。

### web（阶段3）
- `Settings.tsx` 分「平台配置 / Agent 配置」：平台配置编辑 evidence_fusion（校验+保存冲突提示）；Agent 配置跳转/复用构建页草稿流程，显示 draft/published 与未发布提示。

## 10. 验收标准（EARS）

- **AC-EVID-01**：WHEN `tavily_search` 返回 `results[]`，THE SYSTEM SHALL 将其归一化为含 title/content/source/url/score/published_at 的 canonical items，并保留原始来源。
- **AC-EVID-02**：WHEN RAGFlow 检索器返回 chunks，THE SYSTEM SHALL 归一化为含 content/source/score 的 items；WHEN 检索结果为空/失败，THE SYSTEM SHALL 记为 `no_results` 且不中断对话。
- **AC-EVID-03**：WHEN `invoke_skill` 返回 `status=ok` 且声明合法 `output_contract`，THE SYSTEM SHALL 按契约校验/映射为 canonical items（`parse_mode=contract`）；IF `status=failed` 或带 `error`，THEN THE SYSTEM SHALL 不参与融合并原样保留给 LLM。
- **AC-EVID-04**：WHEN 技能未声明契约且返回对象数组（含混合类型/嵌套包装/数字序列），THE SYSTEM SHALL 通用拆条/分组/聚合，单次最多 `max_items` 条并标记 `truncated`；WHEN 返回非 JSON 文本，THE SYSTEM SHALL 文本切块；WHEN 全部解析失败，THE SYSTEM SHALL 退化为 raw_fallback 保留截断原文。
- **AC-EVID-05**：WHEN 技能包声明非法 `output_contract`，THE SYSTEM SHALL 在导入/预检返回 `SKILL_INVALID_SPEC`；WHEN 预检提供样本输出，THE SYSTEM SHALL 运行契约样本测试并报告解析结果。
- **AC-EVID-06**：WHEN 计算相关性，THE SYSTEM SHALL 按 `α·source+β·embedding+γ·multi_source+δ·recency` 产出 0~1 的 `final_score`；IF embedding 不可用/超时，THEN THE SYSTEM SHALL 降级为确定性分量并标记降级。
- **AC-EVID-07**：WHEN 条目 `final_score < min_final_score`，THE SYSTEM SHALL 丢弃且不进入 LLM prompt；WHEN 全部候选被过滤，THE SYSTEM SHALL 注入 `low_confidence` 指令（不得编造）；WHEN 无任何候选，THE SYSTEM SHALL 注入 `no_results` 指令。
- **AC-EVID-08**：WHEN 跨源出现 URL/内容重复，THE SYSTEM SHALL 去重合并来源并计算多源命中；WHEN 多源一致，THE SYSTEM SHALL 取最高置信结果并附带来源佐证。
- **AC-EVID-09**：WHEN 多源同一指标数值差异超过 `conflict_tolerance` 或日期/名称不一致，THE SYSTEM SHALL 判定冲突并注入 `evidence_conflict` 与「多个数据源数据矛盾，建议用户核实」指令，不将单一值作为确定结论。
- **AC-EVID-10**：WHERE `use_llm_judge=true` 且存活条目 ≥2，THE SYSTEM SHALL 以单次批量调用完成抽取/冲突判定（分片并发 ≤2）；IF 超时/异常/JSON 非法，THEN THE SYSTEM SHALL 降级为确定性结果并记录 warning，不阻断对话。
- **AC-EVID-11**：WHEN `on_generating_messages` 执行融合，THE SYSTEM SHALL 在检索器注入之后执行，将参与融合的 tool_events 数据替换为紧凑统一证据块（≤ `max_prompt_chars`），非目标/失败事件原样保留；WHERE `enabled=false`，THE SYSTEM SHALL 不改变现有 tool_events。
- **AC-EVID-12**：WHEN 融合完成，THE SYSTEM SHALL 记录 Langfuse `evidence_fusion` span（含 candidates/kept/dropped/conflicts/parse_modes/耗时/实际配置）并输出结构化汇总日志（不含密钥）。
- **AC-EVID-13**：WHEN normalizer/打分/LLM 判定任一阶段抛异常，THE SYSTEM SHALL 捕获降级并保证原始对话不中断、原始证据可用。
- **AC-EVID-14**：WHEN 读取有效融合配置，THE SYSTEM SHALL 按 Agent 定义 > 平台配置（MySQL）> env 默认解析并校验范围；WHEN 平台配置并发更新版本不匹配，THE SYSTEM SHALL 返回 409。
- **AC-EVID-15**：WHEN 旧版 Agent 定义不含 `evidence_fusion`，THE SYSTEM SHALL 使用默认配置正常加载运行（向后兼容）。
- **AC-EVID-21**：THE SYSTEM SHALL 统一日志形态为 `时间戳 [level    ] [business] [trace_id] 内容`（trace_id 有则带）；`evidence_fusion` SHALL 为每个来源输出 `source_normalized`（成功/降级均记录）并输出去重详情 `dedupe_removed` / `dedupe_kept`（每条仅含 source/title≤40/content_preview≤50/url≤120/score/sources，合并项含 merged_into/merge_reason），且详情条数上限 50。
- **AC-EVID-20**：WHEN 技能结果解析降级（JSON 解析失败/契约 pointer 缺失/schema_violation/条目被拒绝/raw_fallback）或技能执行失败被跳过，THE SYSTEM SHALL 输出带 `trace_id` 的 WARNING 日志：`normalize_degraded`（source/kind/parse_mode/items/rejected/truncated/warnings）与 `skipped_events`（reason/status/error_code/截断 error）；WHILE 无合格事件，`skipped` INFO 日志 SHALL 包含 skipped 计数。
- **AC-EVID-19**：WHEN `evidence_fusion` 处理任意请求，THE SYSTEM SHALL 输出带 `trace_id`（及 session_id/agent_id）的请求级阶段日志：归一化源摘要（source/parse_mode/items/rejected/truncated/warnings）、归一化总数、去重后条数、阈值通过条数、rerank(top_k) 后条数、各阶段丢弃数、融合状态、最终注入条数/字符数/是否截断（`injection_truncated`）与替换事件数；WHERE 配置关闭或无合格事件，THE SYSTEM SHALL 记录带 `trace_id` 的 skipped 日志（含 reason）。
- **AC-EVID-18**：WHERE 配置了工具结果回传上限（`PARLANT_TOOL_RESULT_MAX_PAYLOAD_KB` / Settings 字段），THE SYSTEM SHALL 在 runtime 启动期（p.Server 装配前）将其写入 Parlant 工具插件客户端常量（默认 512KB，覆盖技能 JSON 256KB 输出上限）；IF 配置非法/缺失，THEN THE SYSTEM SHALL 回退默认 512KB。
- **AC-EVID-16**：WHEN 通过 Settings 接口更新平台配置，THE SYSTEM SHALL 仅允许具备 `SETTINGS_WRITE` 的调用者，并把 Agent 级配置编辑限制在定义层版本流程内（不写 MySQL 副本）。

### 测试用例映射

| AC | 测试文件（runtime / server） |
|---|---|
| 01-02 | `runtime/tests/test_evidence_normalize.py`（tavily/retriever 适配、空结果） |
| 03-04 | `runtime/tests/test_evidence_normalize.py`（契约/通用 JSON/混合对象/数字序列/文本/raw fallback/畸形输入不抛异常） |
| 05 | `server/tests/test_skill_output_contract.py`（导入/预检/样本契约测试/非法契约） |
| 06-07 | `runtime/tests/test_evidence_fusion.py`（公式、权重、降级、阈值、low_confidence/no_results） |
| 08-10 | `runtime/tests/test_evidence_fusion.py`（去重、多源、数值容差、日期冲突、LLM 批量解析、超时降级） |
| 11 | `runtime/tests/test_evidence_fusion_hook.py`（hook 顺序、替换/保留、enabled=false） |
| 19 | `runtime/tests/test_evidence_fusion_hook.py` + `test_evidence_fusion.py`（trace_id 日志/阶段计数/截断标记/跳过日志） |
| 20 | `runtime/tests/test_evidence_fusion_hook.py`（技能解析降级 warning、失败技能 skipped_events） |
| 21 | `runtime/tests/test_log_format.py` + `test_evidence_fusion*.py`（统一日志前缀、去重详情与 50 字预览） |
| 12-13 | `runtime/tests/test_evidence_fusion.py`（span 属性、异常降级） |
| 14-16 | `server/tests/test_platform_settings.py` + `runtime/tests/test_evidence_config.py`（优先级/校验/409/权限/兼容） |

## 11. 分阶段实施

1. **阶段 1（确定性核心，优先落地）**：canonical 模型 + 三类适配器 + 技能 `output_contract`（JSON Schema，导入/预检/样本测试）+ 去重/确定性打分/阈值过滤 + `low_confidence`/`no_results` + 注入替换 + span/日志 + 配置（定义级 + env）+ 全部单测。
2. **阶段 2（融合与配置平台）**：跨源数值/日期冲突判定 + 可选 LLM 单次批量判定（含 directive）+ MySQL `platform_settings` + Settings 读写接口（`SETTINGS_WRITE`、乐观锁）+ runtime 配置拉取缓存 + 定义级覆盖。
3. **阶段 3（体验与扩展）**：Settings 页两部分 UI（平台配置 / Agent 配置走草稿发布流程）、技能详情/测试运行解析预览与契约编辑、可选 LLM reranker、remote 工具纳入、`agent-f7c97e` 端到端复测（「中证医疗当前点位」：无关研报 0.27~0.28 被过滤，4 月 24 日证据保留）。
