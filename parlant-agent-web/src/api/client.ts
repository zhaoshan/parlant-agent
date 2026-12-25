/** API 客户端：所有请求走 parlant-agent-server（BFF，开发期经 vite 代理 /api → 8081）。 */

import type { BuiltinToolInfo } from './agentDefinition'
import type { AgentDetail, AgentInfo, AgentVersionInfo, Customer, Session, SessionLedgerRow, SessionMessage, SettingsInfo, SimConfig, SimConfigInput, SimRun, Skill, TraceArtifact, TraceObservation, WidgetDeployment } from './types'
import { getRefreshToken, useAuth } from '../store/auth'
import type { AuthUser } from '../store/auth'

const BASE = ''

/** 当前令牌（zustand 非 hook 读取：供 fetch/EventSource 随时取，不触发重渲染）。 */
export function getToken(): string | null {
  return useAuth.getState().token
}

// 静默刷新（doc11 附录A 项②，对照 unify-iam-web client.ts）：仅对【受保护端点】的 401 生效——
// 有 refresh_token → 调 /api/auth/refresh（BFF 转发 IAM）轮换并原地重试一次；
// 无 refresh_token 或刷新失败 → 清凭证整页回 '/'，AuthBootstrap 重新分流（dev 直进 / gateway 跳 hub）。
// 公开认证端点（登录/mode/refresh 自身）的 401 是真实错误，须透出、不走刷新。
const PUBLIC_AUTH_PATHS = ['/api/auth/login', '/api/auth/mode', '/api/auth/refresh']
function isPublicAuth(path: string): boolean {
  return PUBLIC_AUTH_PATHS.some((p) => path.startsWith(p))
}

async function trySilentRefresh(): Promise<boolean> {
  const rt = getRefreshToken()
  if (!rt) return false
  try {
    const res = await fetch(`${BASE}/api/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: rt }),
    })
    if (!res.ok) return false
    const data = (await res.json()) as { access_token: string; refresh_token?: string | null }
    useAuth.getState().setTokens(data.access_token, data.refresh_token ?? null)
    return true
  } catch {
    return false
  }
}

async function request<T>(path: string, init?: RequestInit, retried = false): Promise<T> {
  const headers = new Headers(init?.headers)
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch(`${BASE}${path}`, { ...init, headers })
  if (resp.status === 401 && !isPublicAuth(path)) {
    const refreshed = await trySilentRefresh()
    if (refreshed) {
      if (retried) throw new Error('令牌已过期，刷新失败')
      return request<T>(path, init, true) // 用新 token 原地重试一次
    }
    // 刷新失败/无 refresh_token：清凭证整页回 '/'（AuthBootstrap 重新分流）
    useAuth.getState().clearAuth()
    if (window.location.pathname !== '/') window.location.href = '/'
    throw new Error('登录已过期，请重新登录')
  }
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`
    try {
      const body = await resp.json()
      if (body?.detail) detail = String(body.detail).slice(0, 300)
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  return resp.json() as Promise<T>
}

// ---------- 认证（doc11 形态 B）：server 代理 IAM 签令牌 + 启动分流 ----------
export const authApi = {
  login: (username: string, password: string) =>
    request<{ access_token: string; token_type?: string; expires_in?: number; user?: AuthUser }>('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    }),
  /** 当前认证模式（公开，AuthBootstrap 启动分流用）：dev→直进 / gateway→跳 hub */
  mode: () => request<{ mode: string; dev_user?: string; hub_base?: string }>('/api/auth/mode'),
  /** 当前用户的租户成员列表（BFF 转发 IAM）：首页租户切换菜单数据源 */
  memberships: () => request<{ memberships: MembershipInfo[]; count: number }>('/api/auth/memberships'),
  /** 租户切换（BFF 转发 IAM 重签）：返回新 access+refresh，前端整页回 '/' 生效 */
  switchTenant: (membership_id: string) =>
    request<{ access_token: string; refresh_token?: string | null; user?: AuthUser }>('/api/auth/switch-tenant', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ membership_id }),
    }),
}

/** IAM 成员列表行（/api/auth/memberships；字段对齐 MembershipMenuService.listForMenu） */
export interface MembershipInfo {
  membership_id: string
  tenant_id?: string
  tenant_name?: string
  tenant_code?: string
  tenant_type?: string
  roles?: string[]
  is_owner?: boolean
  is_current?: boolean
  membership_status?: string
}

// ---------- Agent ----------
export interface AuditIssue {
  code: string
  severity: 'error' | 'warning' | 'info'
  entity_type: string
  entity_id: string | null
  path: string
  message: string
  suggestion?: string
}

export interface AuditResult {
  ok: boolean
  summary: { errors: number; warnings: number; infos: number }
  issues: AuditIssue[]
}

export const agentsApi = {
  list: () => request<{ agents: AgentInfo[] }>('/api/agents').then((r) => r.agents),
  /** Agent 定义静态审计（确定性规则，无 LLM）；definition 可传当前未保存定义 */
  audit: (id: string, definition?: unknown) =>
    request<AuditResult>(`/api/agents/${encodeURIComponent(id)}/audit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(definition ? { definition } : {}),
    }),
  detail: (id: string, version?: string) => {
    const q = version ? `?version=${encodeURIComponent(version)}` : ''
    return request<AgentDetail>(`/api/agents/${id}${q}`)
  },
  /** 版本历史（不含定义体，列表用） */
  versions: (id: string) =>
    request<{ agent_id: string; versions: AgentVersionInfo[] }>(`/api/agents/${id}/versions`).then((r) => r.versions),
  /** 评估就绪状态（模拟对话门禁轮询）：ready=false 时 journeys 附 pending/failed/blocked 明细 */
  evalStatus: (
    id: string,
    mode: 'draft' | 'published'
  ) =>
    request<{
      ready: boolean
      agent_id: string
      journeys: Record<string, { status: string; issues: string[]; detail: string }>
      summary: Record<string, number>
      error?: string
    }>(`/api/agents/${id}/eval-status?mode=${mode}`),
  create: (definition: unknown, strict: boolean = false) =>
    request<{ agent_id: string; version: string; status: string }>(`/api/agents${strict ? '?strict=1' : ''}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(definition),
    }),
  publish: (id: string, version?: string) =>
    request(`/api/agents/${id}/publish`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version: version ?? null }),
    }),
  rollback: (id: string, version: string) =>
    request(`/api/agents/${id}/rollback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version }),
    }),
  /** 停用：仅卸载 runtime 引擎实体，版本保留 */
  unload: (id: string) =>
    request<{ agent_id: string; unloaded: boolean }>(`/api/agents/${id}`, { method: 'DELETE' }),
  /** 逻辑删除：卸载运行时 + 定义层打墓碑，定义保留在 Mongo（可恢复），列表不再展示 */
  deleteAgent: (id: string) =>
    request<{ agent_id: string; deleted: boolean; soft: boolean; versions_marked: number }>(
      `/api/agents/${id}/delete`,
      { method: 'DELETE' },
    ),
}

// ---------- 工具目录（runtime 内置工具候选，Tools 编辑器用） ----------
export const toolsApi = {
  builtin: () =>
    request<{ tools: BuiltinToolInfo[]; runtime_unreachable?: boolean }>('/api/tools/builtin'),
}

// ---------- 设置 ----------
export const settingsApi = {
  /** 平台级设置：runtime 模型/版本 + langfuse 接入状态 + 平台配置（evidence_fusion 等） */
  get: () => request<SettingsInfo>('/api/settings'),
}

// ---------- 客户 ----------
export const customersApi = {
  list: () => request<{ customers: Customer[] }>('/api/customers').then((r) => r.customers),
  create: (body: { name: string; id?: string; metadata?: Record<string, unknown>; tags?: string[] }) =>
    request<Customer>('/api/customers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
}

// ---------- 会话 ----------
export const sessionsApi = {
  create: (body: { agent_id: string; customer_id: string; user_id?: string; title?: string; source?: string; mode?: string; variables?: Record<string, unknown> }) =>
    request<{ session: Session; ledger: SessionLedgerRow | null; variable_overrides?: { applied?: Record<string, string>; missing?: string[]; error?: string } }>(
      '/api/sessions',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),
  detail: (id: string) => request<{ session: Session; ledger: SessionLedgerRow | null }>(`/api/sessions/${id}`),
  /** 会话列表：按 agent/来源/用户过滤（条件可空，默认查全量） */
  list: (params: { user_id?: string; agent_id?: string; source?: string; session_id?: string; status?: string; limit?: number; offset?: number } = {}) => {
    const q = new URLSearchParams()
    if (params.user_id) q.set('user_id', params.user_id)
    if (params.agent_id) q.set('agent_id', params.agent_id)
    if (params.source) q.set('source', params.source)
    if (params.session_id) q.set('session_id', params.session_id)
    if (params.status) q.set('status', params.status)
    if (params.limit !== undefined) q.set('limit', String(params.limit))
    if (params.offset !== undefined) q.set('offset', String(params.offset))
    const qs = q.toString()
    return request<{ sessions: SessionLedgerRow[]; count: number }>(`/api/sessions${qs ? `?${qs}` : ''}`)
  },
  /** 主动关闭会话（正常结束） */
  close: (sessionId: string) =>
    request<{ closed: boolean; session_id: string; reason: string }>(`/api/sessions/${sessionId}/close`, { method: 'POST' }),
  /** 删除会话（台账 + 消息历史） */
  remove: (sessionId: string) =>
    request<{ deleted: boolean; session_id: string }>(`/api/sessions/${sessionId}`, { method: 'DELETE' }),
  /** 发消息；request_id 由前端生成（uuid），用户提问与 Agent 多条回复共用 */
  postEvent: (sessionId: string, payload: Record<string, unknown>, ctx: { request_id?: string; user_id?: string; user_name?: string }) => {
    const q = new URLSearchParams()
    if (ctx.request_id) q.set('request_id', ctx.request_id)
    if (ctx.user_id) q.set('user_id', ctx.user_id)
    if (ctx.user_name) q.set('user_name', ctx.user_name)
    const qs = q.toString()
    return request(`/api/sessions/${sessionId}/events${qs ? `?${qs}` : ''}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
  },
  /** 消息级历史（session_messages） */
  messages: (sessionId: string, requestId?: string) =>
    request<{ session_id: string; messages: SessionMessage[]; count: number }>(
      `/api/sessions/${sessionId}/messages${requestId ? `?request_id=${encodeURIComponent(requestId)}` : ''}`,
    ),
  /** SSE 事件流（EventSource 消费，min_offset 续传）；EventSource 带不了 header，
   *  令牌按 server 的 TOKEN_TRANSPORT=query 走 `?access_token`（doc09 §4.5）。 */
  eventsUrl: (sessionId: string, minOffset = 0) => {
    let url = `/api/sessions/${sessionId}/events?min_offset=${minOffset}`
    const token = getToken()
    if (token) url += `&access_token=${encodeURIComponent(token)}`
    return url
  },
}

// ---------- web widget 渠道部署（阶段5 §5.8） ----------
export interface WidgetUpsertBody {
  name: string
  allowed_domains: string[]
  appearance?: WidgetDeployment['appearance']
  enabled?: boolean
}
export const widgetsApi = {
  list: (agentId: string) =>
    request<{ deployments: WidgetDeployment[]; count: number }>(`/api/agents/${agentId}/widgets`),
  create: (agentId: string, body: WidgetUpsertBody) =>
    request<WidgetDeployment>(`/api/agents/${agentId}/widgets`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  update: (agentId: string, deploymentId: string, body: WidgetUpsertBody) =>
    request<WidgetDeployment>(`/api/agents/${agentId}/widgets/${deploymentId}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  remove: (agentId: string, deploymentId: string) =>
    request<{ deleted: boolean }>(`/api/agents/${agentId}/widgets/${deploymentId}`, { method: 'DELETE' }),
}

// ---------- 人工坐席（M2 坐席台，docs/03-production/03-人工转交.md） ----------
export const handoffApi = {
  /** 队列：pending 待接管 / mine 我接入的 / closed 已结束（附最近客户消息预览） */
  queue: (scope: 'pending' | 'mine' | 'closed') =>
    request<{ sessions: SessionLedgerRow[]; count: number }>(`/api/handoff/queue?scope=${scope}`),
  /** 坐席认领（原子防抢单；409=已被他人认领/已交还） */
  claim: (sessionId: string) =>
    request<{ session_id: string; human_agent_id: string; claimed: boolean }>(
      `/api/sessions/${sessionId}/handoff/claim`,
      { method: 'POST' },
    ),
  /** 交还 AI：mode=auto + 清认领 */
  returnToAi: (sessionId: string) =>
    request<{ session_id: string; mode: string }>(`/api/sessions/${sessionId}/handoff/return`, { method: 'POST' }),
  /** 手动触发转人工（用户侧/坐席台） */
  trigger: (sessionId: string) =>
    request<{ session_id: string; mode: string; already_manual: boolean }>(`/api/sessions/${sessionId}/handoff`, { method: 'POST' }),
}

// ---------- 旅程流程图布局（连线挂载点 + 节点坐标，纯 UI，独立于定义层） ----------
export type AnchorSide = 'top' | 'right' | 'bottom' | 'left'
export interface EdgeAnchors {
  /** 源端挂载点；缺省 = 自动（按几何关系） */
  from_anchor?: AnchorSide
  /** 目标端挂载点；缺省 = 自动 */
  to_anchor?: AnchorSide
}
export interface NodePos {
  /** 节点方块左上角在画布中的坐标 */
  x: number
  y: number
}
export interface JourneyLayout {
  agent_id: string
  journey_id: string
  edges: Record<string, EdgeAnchors>
  /** 用户拖拽落点（partial 覆盖自动布局）；旧文档可能无此字段 */
  nodes?: Record<string, NodePos>
}
export const journeyLayoutsApi = {
  get: (agentId: string, journeyId: string) =>
    request<JourneyLayout>(`/api/agents/${agentId}/journeys/${encodeURIComponent(journeyId)}/layout`),
  save: (agentId: string, journeyId: string, layout: { edges: Record<string, EdgeAnchors>; nodes: Record<string, NodePos> }) =>
    request<JourneyLayout>(`/api/agents/${agentId}/journeys/${encodeURIComponent(journeyId)}/layout`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(layout),
    }),
}

// ---------- 链路历史（langfuse，经 server 代理取数） ----------
export const tracesApi = {
  /** 拉取一个 trace 的全部 observation（扁平数组，前端组树） */
  get: (traceId: string) =>
    request<{ trace_id: string; observations: TraceObservation[] }>(`/api/traces/${encodeURIComponent(traceId)}`),
  /** 列出 trace 的原始结果 artifact 元数据（MinIO 原文索引） */
  artifacts: (traceId: string) =>
    request<{ trace_id: string; artifacts: TraceArtifact[] }>(
      `/api/traces/${encodeURIComponent(traceId)}/artifacts`,
    ),
  /** 下载/查看 artifact 原文（JSON；server 校验 TRACE_READ + trace 归属） */
  artifact: (traceId: string, artifactId: string) =>
    request<unknown>(
      `/api/traces/${encodeURIComponent(traceId)}/artifacts/${encodeURIComponent(artifactId)}`,
    ),
}

// ---------- 技能市场（技能包：SKILL.md + scripts；文件存 MinIO、元数据 MySQL） ----------
export interface SkillCreateBody {
  name: string
  description?: string
  instructions?: string
  category?: string
  tags?: string[]
  version?: string
}

export interface SkillUpdateBody {
  description?: string
  category?: string
  tags?: string[]
  status?: string
  evidence_fusion?: boolean
}

export const skillsApi = {
  list: (params: { q?: string; category?: string; source?: string; status?: string } = {}) => {
    const q = new URLSearchParams()
    if (params.q) q.set('q', params.q)
    if (params.category) q.set('category', params.category)
    if (params.source) q.set('source', params.source)
    if (params.status) q.set('status', params.status)
    const qs = q.toString()
    return request<{ skills: Skill[]; count: number }>(`/api/skills${qs ? `?${qs}` : ''}`)
  },
  detail: (id: string) => request<Skill>(`/api/skills/${encodeURIComponent(id)}`),
  create: (body: SkillCreateBody) =>
    request<Skill>('/api/skills', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importZip: (file: File, opts: { category?: string; tags?: string; overwrite?: boolean } = {}) => {
    const fd = new FormData()
    fd.append('file', file)
    if (opts.category) fd.append('category', opts.category)
    if (opts.tags) fd.append('tags', opts.tags)
    fd.append('overwrite', opts.overwrite ? 'true' : 'false')
    return request<Skill>('/api/skills/import', { method: 'POST', body: fd })
  },
  update: (id: string, body: SkillUpdateBody) =>
    request<Skill>(`/api/skills/${encodeURIComponent(id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  remove: (id: string) => request<{ deleted: boolean; skill_id: string }>(`/api/skills/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  file: (id: string, path: string) =>
    request<{ path: string; content: string; content_type: string; size: number }>(
      `/api/skills/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`,
    ),
  preflight: (id: string) =>
    request<{
      ok: boolean
      errors: string[]
      warnings: string[]
      entry: string | null
      input_mode: string
      timeout_seconds: number
      scripts: string[]
      skill?: string
      status?: string
    }>(`/api/skills/${encodeURIComponent(id)}/preflight`),
  test: (id: string, input: string) =>
    request<{
      status: string
      mode?: string
      skill?: string
      exit_code?: number
      output?: string
      instructions?: string
      input?: string
      error?: string
      error_code?: string
      truncated?: boolean
      output_empty?: boolean
      warnings?: string[]
      output_contract?: Record<string, unknown> | null
    }>(`/api/skills/${encodeURIComponent(id)}/test`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ input }),
    }),
  /** 更新技能输出契约（预置技能禁止；非法契约返回 SKILL_INVALID_SPEC） */
  updateContract: (id: string, output_contract: Record<string, unknown> | null) =>
    request<Skill>(`/api/skills/${encodeURIComponent(id)}/output-contract`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ output_contract }),
    }),
  /** 试运行输出解析预览（按当前契约/通用拆条） */
  parsePreview: (id: string, output: string) =>
    request<{
      ok: boolean
      parse_mode: string
      item_count: number
      rejected_count: number
      truncated: boolean
      error?: string
      items: { title: string; content_preview: string; url: string; score?: number | null; published_at?: string | null }[]
    }>(`/api/skills/${encodeURIComponent(id)}/parse-preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ output }),
    }),
  download: async (id: string, filename: string) => {
    const token = getToken()
    const resp = await fetch(`/api/skills/${encodeURIComponent(id)}/download`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (!resp.ok) throw new Error(`下载失败：${resp.status} ${resp.statusText}`)
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.click()
    URL.revokeObjectURL(url)
  },
}

// ---------- 会话诊断（异步任务） ----------
export interface DiagnosisIssue {
  type: string
  severity: 'error' | 'warning' | 'info' | string
  title: string
  detail: string
  evidence: string[]
  suggestion?: string
}

export interface DiagnosisTurn {
  turn_index: number
  request_id?: string | null
  trace_id?: string | null
  user_message?: string
  assistant_messages?: { message_id?: string | null; content: string }[]
  verdict: 'ok' | 'issue' | 'unknown' | string
  issues: DiagnosisIssue[]
  evidence?: {
    matched_guidelines?: string[]
    tools?: { name: string; input?: string; output?: string }[]
    retrievers?: { name: string; hit_count?: number }[]
    prompt_max_chars?: number
  }
}

export interface DiagnosisResult {
  summary: string
  overall: { verdict: string; issue_count: number; error_count: number }
  turns: DiagnosisTurn[]
  truncated_turns?: boolean
  sop_source?: string
  model?: string
}

export interface DiagnosisRecord {
  id: string
  session_id: string
  agent_id: string
  agent_version?: string | null
  agent_status?: string
  definition_hash?: string
  turn_count?: number
  message_count?: number
  last_message_offset?: number | null
  status: 'pending' | 'running' | 'completed' | 'failed' | string
  progress?: { stage?: string; turn?: number; total_turns?: number }
  model?: string
  result?: DiagnosisResult | null
  error?: string | null
  requested_by?: string | null
  started_at?: string | null
  finished_at?: string | null
  created_at?: string
  updated_at?: string
  // latest 接口附带的版本/新鲜度标记
  is_draft?: boolean
  is_current_version?: boolean | null
  current_definition_hash?: string | null
  has_new_messages?: boolean
  current_message_count?: number
}

export const diagnosisApi = {
  latest: (sessionId: string) =>
    request<{ diagnosis: DiagnosisRecord | null }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/diagnosis/latest`,
    ),
  start: (sessionId: string) =>
    request<{ diagnosis: DiagnosisRecord; reused?: boolean }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/diagnosis`,
      { method: 'POST' },
    ),
}

// ---------- 自动仿真（阶段6） ----------
export const simulationApi = {
  listConfigs: (agentId: string) =>
    request<{ configs: SimConfig[]; count: number }>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-configs`,
    ),
  getConfig: (agentId: string, configId: string) =>
    request<SimConfig>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-configs/${encodeURIComponent(configId)}`,
    ),
  createConfig: (agentId: string, body: SimConfigInput) =>
    request<SimConfig>(`/api/agents/${encodeURIComponent(agentId)}/sim-configs`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateConfig: (agentId: string, configId: string, body: SimConfigInput) =>
    request<SimConfig>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-configs/${encodeURIComponent(configId)}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),
  deleteConfig: (agentId: string, configId: string) =>
    request<{ deleted: boolean; config_id: string }>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-configs/${encodeURIComponent(configId)}`,
      { method: 'DELETE' },
    ),
  startRun: (agentId: string, configId: string) =>
    request<{ run: SimRun }>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-configs/${encodeURIComponent(configId)}/runs`,
      { method: 'POST' },
    ),
  listRuns: (
    agentId: string,
    params: { config_id?: string; status?: string; limit?: number; offset?: number } = {},
  ) => {
    const q = new URLSearchParams()
    if (params.config_id) q.set('config_id', params.config_id)
    if (params.status) q.set('status', params.status)
    if (params.limit !== undefined) q.set('limit', String(params.limit))
    if (params.offset !== undefined) q.set('offset', String(params.offset))
    const qs = q.toString()
    return request<{ runs: SimRun[]; count: number }>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-runs${qs ? `?${qs}` : ''}`,
    )
  },
  getRun: (agentId: string, runId: string) =>
    request<{ run: SimRun; messages: SessionMessage[] }>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-runs/${encodeURIComponent(runId)}`,
    ),
  stopRun: (agentId: string, runId: string) =>
    request<{ run: SimRun }>(
      `/api/agents/${encodeURIComponent(agentId)}/sim-runs/${encodeURIComponent(runId)}/stop`,
      { method: 'POST' },
    ),
}
