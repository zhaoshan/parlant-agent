/** 类型定义：与 parlant-agent-server 的 API 契约对应（阶段3）。 */

// ---------- Agent ----------
/** 组件统计（指南/旅程/状态/变量/术语/话术/工具）。详情与列表均返回；列表项可能缺（旧 server）。 */
export interface AgentSummary {
  guidelines: number
  journeys: number
  states: number
  variables: number
  glossary: number
  canned_responses: number
  tools: number
}

export interface AgentInfo {
  agent_id: string
  /** Agent 名称（定义 agent.name；旧定义可能缺失，回退 agent_id） */
  name: string | null
  /** Agent 业务说明（定义 agent.description；旧定义可能缺失） */
  description: string | null
  published_version: string | null
  latest_version: string
  latest_status: string
  loaded: boolean
  updated_at: string | null
  /** 组件统计（列表随附；旧 server 可能缺） */
  summary?: AgentSummary
}

export interface AgentDetail extends AgentInfo {
  summary: AgentSummary
  /** 完整定义（agent-definition.json 结构，构建页草稿编辑用） */
  definition: unknown
}

/** 版本历史条目（GET /api/agents/{id}/versions 返回；不含定义体） */
export interface AgentVersionInfo {
  version: string
  status: string
  created_by: string | null
  created_at: string | null
  updated_at: string | null
}

/** Agent 定义里的 Context Variable（definition.variables.variables[]；引擎 id 随机生成，这里 id 只是定义层标签） */
export interface AgentVariable {
  id: string
  name: string
  /** string / number / boolean（引擎不消费 type，仅 UI 输入形态用） */
  type: string
  description?: string
  default_value?: unknown
  allowed_values?: unknown[]
}

// ---------- 会话 / 客户 ----------
export interface Customer {
  id: string
  name: string
  metadata?: Record<string, unknown>
  tags?: string[]
}

export interface Session {
  id: string
  agent_id: string
  customer_id: string
  title: string | null
  creation_utc: string
}

export type SessionSource = 'online' | 'simulate' | 'auto_sim'

export interface SessionLedgerRow {
  id: number
  user_id: string
  session_id: string
  agent_id: string
  /** 会话实际绑定的 runtime 实例 id（线上=agent_id；草稿试跑={agent_id}@draft） */
  agent_instance_id: string | null
  /** 线上=发布版本号；草稿="draft" */
  agent_version: string | null
  /** published / draft */
  agent_status: string | null
  title: string | null
  status: string
  source: SessionSource
  ended_at: string | null
  ended_reason: string | null
  created_at: string
  updated_at: string
  last_message_at: string | null
  /** 会话模式（M1 人工转交镜像）：auto=AI 自动回复 / manual=人工服务中（引擎静默） */
  mode?: string
  /** 认领坐席 id（M2；null=待接管） */
  human_agent_id?: string | null
  /** 转交时间（M1；null=未转交） */
  handoff_at?: string | null
  /** 交还 AI 时间（M2；非空=上一人工回合已完结，human_agent_id 为处理人记录） */
  returned_at?: string | null
  /** 队列预览（GET /api/handoff/queue 附带：最近一条客户消息） */
  preview?: string
  preview_at?: string
  /** 台账侧有效性：status=active 且未结束且未超时 */
  valid: boolean
  /** 无效原因：normal(正常结束) / timeout(超时结束) / null(有效) */
  invalid_reason: string | null
}

// ---------- 消息级历史（session_messages） ----------
export type MessageRole = 'customer' | 'agent'
export type MessageStatus = 'pending' | 'streaming' | 'completed'

export interface SessionMessage {
  id: number
  session_id: string
  request_id: string
  message_id: string
  role: MessageRole
  user_id: string | null
  user_name: string | null
  agent_id: string | null
  agent_name: string | null
  content: string
  content_type: string
  trace_id: string | null
  status: MessageStatus
  event_offset: number | null
  /** 发出者身份（M1 人工转交）：ai=AI 自动回复（默认）| human=人工坐席显式回复 */
  sender_type?: 'ai' | 'human'
  human_agent_id?: string | null
  human_agent_name?: string | null
  created_at: string
  updated_at: string
}

/** web widget 部署实例（阶段5 §5.8；server widget_deployments） */
export interface WidgetDeployment {
  deployment_id: string
  public_key: string
  agent_id: string
  name: string
  allowed_domains: string[]
  appearance: {
    primary_color?: string
    title?: string
    subtitle?: string
    welcome?: string
    position?: 'right' | 'left'
  }
  enabled: boolean
  created_at: string
  updated_at: string
  /** server 组装的嵌入代码（管理台复制用） */
  embed_code?: string
  /** 实例统计（按 user_sessions.deployment_id 聚合）：会话数 / 最近活跃 */
  session_count?: number
  last_session_at?: string | null
}

/** langfuse ObservationV2（server /api/traces/{id} 透传的扁平数组项） */
/** 链路原始结果 artifact 元数据（trace_artifacts，MinIO 原文 + MySQL 索引） */
export interface TraceArtifact {
  artifact_id: string
  trace_id: string
  session_id?: string | null
  agent_id?: string | null
  kind: 'tool' | 'retriever' | string
  name: string
  span_id?: string | null
  content_type?: string
  size: number
  sha256: string
  raw_ref: string
  created_at?: string
  expires_at?: string | null
}

export interface TraceObservation {
  id: string
  traceId: string
  parentObservationId: string | null
  isRootObservation?: boolean
  /** SPAN | GENERATION | EVENT */
  type: string
  name: string
  level?: 'DEBUG' | 'DEFAULT' | 'WARNING' | 'ERROR'
  statusMessage?: string | null
  startTime: string
  endTime?: string | null
  latency?: number | null
  traceName?: string | null
  userId?: string | null
  sessionId?: string | null
  input?: unknown
  output?: unknown
  metadata?: unknown
  model?: string | null
  modelParameters?: Record<string, unknown> | null
  usageDetails?: {
    input?: number
    output?: number
    total?: number
    [k: string]: unknown
  } | null
  costDetails?: Record<string, unknown> | null
  totalCost?: number | null
  promptName?: string | null
  promptVersion?: number | null
}

// ---------- 设置页 ----------
export interface PlatformSettingRecord {
  key: string
  value: Record<string, unknown>
  version: number
  updated_by?: string | null
  updated_at?: string | null
}

export interface SettingsInfo {
  /** 运行时信息（runtime `/internal/info`）；runtime 不可达为 null */
  runtime: {
    service: string
    parlant_version: string
    main_llm_model: string
    embedding_model: string
  } | null
  runtime_unreachable: boolean
  langfuse: { configured: boolean; base_url: string }
  platform_settings?: Record<string, PlatformSettingRecord>
}

// ---------- 技能市场 ----------
export interface SkillFileEntry {
  path: string
  size: number
  content_type: string
  sha256?: string
}

export interface Skill {
  id: string
  name: string
  description: string
  version: string
  category: string
  tags: string[]
  /** preset=平台预置 / manual=手动创建 / zip=zip 导入 */
  source: 'preset' | 'manual' | 'zip' | string
  /** 作用域：agent=Agent 级（可被 invoke_skill 调用）/ system=系统级（仅平台内部） */
  scope?: 'agent' | 'system' | string
  /** 输出是否参与 evidence_fusion（true=融合；false=完整保留 invoke_skill 原始结果） */
  evidence_fusion?: boolean
  /** 输出契约（frontmatter output_contract / output_contract.json；可选） */
  output_contract?: Record<string, unknown> | null
  /** 是否系统预置（预置技能不允许界面修改/删除，后端也拦截） */
  is_preset?: boolean
  owner?: string | null
  slug?: string | null
  /** SKILL.md frontmatter 要求的运行环境变量 */
  required_env_vars?: string[]
  frontmatter?: Record<string, unknown> | null
  files: SkillFileEntry[]
  file_count: number
  total_size: number
  storage_prefix?: string
  status: string
  created_by?: string | null
  updated_by?: string | null
  created_at: string
  updated_at: string
  /** 详情接口才有：SKILL.md 全文（MinIO 读取；不可用时 null + file_error） */
  skill_md?: string | null
  file_error?: string | null
}

// ---------- 自动仿真（阶段6，docs/specs/auto-simulation.md） ----------
export interface SimConfig {
  id: string
  agent_id: string
  name: string
  description: string | null
  customer_name: string
  customer_id: string | null
  persona: string
  scenario: string
  goals: string
  end_condition: string
  opening_message: string | null
  variables: Record<string, unknown>
  mode: 'published' | 'draft'
  max_turns: number
  turn_timeout_seconds: number
  created_by?: string | null
  created_at: string
  updated_at: string
}

export interface SimConfigInput {
  name: string
  description?: string | null
  customer_name: string
  customer_id?: string | null
  persona: string
  scenario: string
  goals: string
  end_condition: string
  opening_message?: string | null
  variables: Record<string, unknown>
  mode: 'published' | 'draft'
  max_turns: number
  turn_timeout_seconds: number
}

export interface SimTurn {
  turn_index: number
  request_id: string
  customer_message: string
  customer_reason?: string
  agent_message: string
  trace_id: string | null
  agent_message_id?: string
  status: 'answered' | 'timeout' | string
}

export interface SimRun {
  id: string
  agent_id: string
  config_id: string
  config_name: string | null
  status: 'pending' | 'running' | 'completed' | 'failed' | 'stopped' | string
  stop_requested: boolean
  session_id: string | null
  customer_id: string | null
  mode: string
  turn_count: number
  max_turns: number
  turns: SimTurn[]
  end_reason: string | null
  error: string | null
  progress: { stage?: string; turn?: number; max_turns?: number }
  requested_by?: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}
