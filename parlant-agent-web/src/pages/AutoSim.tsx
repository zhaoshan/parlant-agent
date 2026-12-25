/** 自动仿真（阶段6）：仿真脚本（客户模拟器调性）+ 后台对练执行 + 逐轮历史回看。
 *
 * 左侧：当前 Agent 的仿真脚本列表 + 执行记录；右侧：脚本详情/编辑表单/运行对话面板。
 * 运行中每 1.5s 轮询 run 详情（turns 逐轮填充），结束/卸载时清理定时器。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { simulationApi } from '../api/client'
import type { SimConfig, SimConfigInput, SimRun } from '../api/types'
import { useApp } from '../store/app'
import { TraceIcon } from '../components/Icons'
import { agentInitial } from '../utils/agent'
import { useResizableWidth } from '../hooks/useResizableWidth'
import RailResizeHandle from '../components/RailResizeHandle'

interface FormState {
  name: string
  description: string
  persona: string
  scenario: string
  goals: string
  endCondition: string
  openingMessage: string
  customerName: string
  customerId: string
  variablesText: string
  mode: 'published' | 'draft'
  maxTurns: string
  turnTimeout: string
}

const EMPTY_FORM: FormState = {
  name: '',
  description: '',
  persona: '',
  scenario: '',
  goals: '',
  endCondition: '',
  openingMessage: '',
  customerName: '仿真客户',
  customerId: '',
  variablesText: '{}',
  mode: 'published',
  maxTurns: '8',
  turnTimeout: '0',
}

const STATUS_LABEL: Record<string, string> = {
  pending: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  stopped: '已停止',
}

const END_LABEL: Record<string, string> = {
  max_turns: '达到最大轮次',
  customer_end: '客户模拟器结束',
  handoff: '人工转接',
  stopped: '手动停止',
  turn_timeout: '单轮等待超时',
  error: '执行异常',
  interrupted: '服务重启中断',
}

const ACTIVE_STATUSES = new Set(['pending', 'running'])

function statusClass(status: string): string {
  if (status === 'running') return 'bg-[var(--primary-weak)] text-[var(--primary)]'
  if (status === 'completed') return 'bg-[var(--success-weak)] text-[var(--success)]'
  if (status === 'failed') return 'bg-[#FEF2F2] text-[var(--danger)]'
  if (status === 'pending') return 'bg-[var(--warning-weak)] text-[var(--warning)]'
  return 'bg-[var(--bg)] text-[var(--muted)]'
}

function fmtTime(v?: string | null): string {
  if (!v) return '—'
  return v.replace('T', ' ').slice(0, 19)
}

function errText(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

export default function AutoSim() {
  const { currentAgent } = useApp()
  const rail = useResizableWidth('auto-sim', { defaultWidth: 300 })
  const agentName = currentAgent?.name || currentAgent?.agent_id || 'Agent'

  const [configs, setConfigs] = useState<SimConfig[]>([])
  const [runs, setRuns] = useState<SimRun[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [selectedConfigId, setSelectedConfigId] = useState<string | null>(null)
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const [selectedRun, setSelectedRun] = useState<SimRun | null>(null)

  const [formOpen, setFormOpen] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  const selectedConfig = useMemo(
    () => configs.find((c) => c.id === selectedConfigId) ?? null,
    [configs, selectedConfigId],
  )
  const configRuns = useMemo(
    () => (selectedConfigId ? runs.filter((r) => r.config_id === selectedConfigId) : runs),
    [runs, selectedConfigId],
  )

  const loadData = useCallback(async () => {
    // 先让出同步段：effect 内触发异步加载，避免同步 setState 级联渲染告警
    await Promise.resolve()
    setSelectedRunId(null)
    setSelectedRun(null)
    setFormOpen(false)
    setEditingId(null)
    if (!currentAgent) {
      setConfigs([])
      setRuns([])
      return
    }
    setLoading(true)
    setError(null)
    try {
      const [c, r] = await Promise.all([
        simulationApi.listConfigs(currentAgent.agent_id),
        simulationApi.listRuns(currentAgent.agent_id, { limit: 50 }),
      ])
      setConfigs(c.configs)
      setRuns(r.runs)
      setSelectedConfigId((prev) =>
        prev && c.configs.some((x) => x.id === prev) ? prev : (c.configs[0]?.id ?? null),
      )
    } catch (e) {
      setError(errText(e, '加载自动仿真数据失败'))
    } finally {
      setLoading(false)
    }
  }, [currentAgent])

  useEffect(() => {
    const t = setTimeout(() => {
      void loadData()
    }, 0)
    return () => clearTimeout(t)
  }, [loadData])

  const loadRunDetail = useCallback(
    async (runId: string, silent = false) => {
      if (!currentAgent) return
      if (!silent) setError(null)
      try {
        const r = await simulationApi.getRun(currentAgent.agent_id, runId)
        setSelectedRun(r.run)
        setRuns((prev) =>
          prev.map((x) => (x.id === r.run.id ? { ...x, ...r.run, turns: [] } : x)),
        )
      } catch (e) {
        if (!silent) setError(errText(e, '加载执行详情失败'))
      }
    },
    [currentAgent],
  )

  const selectedRunActive = selectedRun ? ACTIVE_STATUSES.has(selectedRun.status) : false

  // 活跃执行轮询：立即拉一次 + 每 1.5s 刷新；结束或卸载时清理
  useEffect(() => {
    if (!selectedRunId || !currentAgent || !selectedRunActive) return
    const t = setInterval(() => {
      void loadRunDetail(selectedRunId, true)
    }, 1500)
    return () => clearInterval(t)
  }, [selectedRunId, selectedRunActive, currentAgent, loadRunDetail])

  const openRun = (run: SimRun) => {
    setFormOpen(false)
    setSelectedRunId(run.id)
    setSelectedRun(run)
    void loadRunDetail(run.id)
  }

  const selectConfig = (cfg: SimConfig) => {
    setSelectedConfigId(cfg.id)
    setSelectedRunId(null)
    setSelectedRun(null)
    setFormOpen(false)
    setError(null)
  }

  const openCreate = () => {
    setEditingId(null)
    setForm(EMPTY_FORM)
    setFormError(null)
    setFormOpen(true)
    setSelectedRunId(null)
    setSelectedRun(null)
  }

  const openEdit = (cfg: SimConfig) => {
    setEditingId(cfg.id)
    setForm({
      name: cfg.name,
      description: cfg.description ?? '',
      persona: cfg.persona,
      scenario: cfg.scenario ?? '',
      goals: cfg.goals ?? '',
      endCondition: cfg.end_condition ?? '',
      openingMessage: cfg.opening_message ?? '',
      customerName: cfg.customer_name || '仿真客户',
      customerId: cfg.customer_id ?? '',
      variablesText: JSON.stringify(cfg.variables ?? {}, null, 2),
      mode: cfg.mode === 'draft' ? 'draft' : 'published',
      maxTurns: String(cfg.max_turns),
      turnTimeout: String(cfg.turn_timeout_seconds),
    })
    setFormError(null)
    setFormOpen(true)
    setSelectedRunId(null)
    setSelectedRun(null)
  }

  const saveConfig = async () => {
    if (!currentAgent) return
    if (!form.name.trim()) {
      setFormError('请填写脚本名称')
      return
    }
    if (!form.persona.trim()) {
      setFormError('请填写客户调性/画像')
      return
    }
    let variables: Record<string, unknown> = {}
    if (form.variablesText.trim()) {
      try {
        const parsed: unknown = JSON.parse(form.variablesText)
        if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
          throw new Error('not object')
        }
        variables = parsed as Record<string, unknown>
      } catch {
        setFormError('变量覆盖必须是 JSON 对象，例如 {"isSensitive": true}')
        return
      }
    }
    const body: SimConfigInput = {
      name: form.name.trim(),
      description: form.description.trim() || null,
      customer_name: form.customerName.trim() || '仿真客户',
      customer_id: form.customerId.trim() || null,
      persona: form.persona.trim(),
      scenario: form.scenario.trim(),
      goals: form.goals.trim(),
      end_condition: form.endCondition.trim(),
      opening_message: form.openingMessage.trim() || null,
      variables,
      mode: form.mode,
      max_turns: Number(form.maxTurns) || 8,
      turn_timeout_seconds: Number(form.turnTimeout) || 0,
    }
    setBusy('save')
    setFormError(null)
    try {
      const saved = editingId
        ? await simulationApi.updateConfig(currentAgent.agent_id, editingId, body)
        : await simulationApi.createConfig(currentAgent.agent_id, body)
      setConfigs((prev) => {
        const exists = prev.some((x) => x.id === saved.id)
        return exists ? prev.map((x) => (x.id === saved.id ? saved : x)) : [saved, ...prev]
      })
      setSelectedConfigId(saved.id)
      setFormOpen(false)
      setEditingId(null)
    } catch (e) {
      setFormError(errText(e, '保存脚本失败'))
    } finally {
      setBusy(null)
    }
  }

  const removeConfig = async (cfg: SimConfig) => {
    if (!currentAgent) return
    if (!window.confirm(`删除仿真脚本「${cfg.name}」？历史执行记录会保留。`)) return
    setBusy(`delete:${cfg.id}`)
    setError(null)
    try {
      await simulationApi.deleteConfig(currentAgent.agent_id, cfg.id)
      setConfigs((prev) => prev.filter((x) => x.id !== cfg.id))
      if (selectedConfigId === cfg.id) {
        setSelectedConfigId(null)
        setSelectedRunId(null)
        setSelectedRun(null)
      }
    } catch (e) {
      setError(errText(e, '删除脚本失败'))
    } finally {
      setBusy(null)
    }
  }

  const startRun = async (cfg: SimConfig) => {
    if (!currentAgent) return
    setBusy(`run:${cfg.id}`)
    setError(null)
    try {
      const { run } = await simulationApi.startRun(currentAgent.agent_id, cfg.id)
      setRuns((prev) => [run, ...prev])
      setSelectedConfigId(cfg.id)
      setSelectedRunId(run.id)
      setSelectedRun(run)
      setFormOpen(false)
      void loadRunDetail(run.id, true)
    } catch (e) {
      setError(errText(e, '发起仿真失败'))
    } finally {
      setBusy(null)
    }
  }

  const stopRun = async (runId: string) => {
    if (!currentAgent) return
    setBusy(`stop:${runId}`)
    setError(null)
    try {
      const { run } = await simulationApi.stopRun(currentAgent.agent_id, runId)
      setSelectedRun(run)
      setRuns((prev) => prev.map((x) => (x.id === run.id ? { ...x, ...run, turns: [] } : x)))
    } catch (e) {
      setError(errText(e, '停止仿真失败'))
    } finally {
      setBusy(null)
    }
  }

  if (!currentAgent) {
    return (
      <div className="grid h-screen place-items-center text-[14px] text-[var(--muted)]">
        请先在侧栏选择 Agent
      </div>
    )
  }

  return (
    <div className="flex h-screen min-w-0 flex-col">
      {/* topbar */}
      <div className="flex h-[56px] flex-none items-center gap-3 border-b border-[var(--line)] bg-[var(--surface)] px-4">
        <div className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--primary-weak)] text-[14px] font-semibold text-[var(--primary)]">
          {agentInitial(currentAgent)}
        </div>
        <div>
          <div className="text-[14px] font-semibold">自动仿真 · 客户对练</div>
          <div className="mono text-[12px] text-[var(--muted)]">
            {agentName} · {currentAgent.agent_id}
          </div>
        </div>
        <button
          className="ml-auto inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--primary)] px-3 text-[13px] font-medium text-white hover:opacity-90"
          onClick={openCreate}
        >
          ＋ 新建脚本
        </button>
      </div>

      {error && (
        <div className="mx-auto mt-3 flex w-[min(1080px,calc(100%-2rem))] items-center gap-2 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3.5 py-2.5 text-[13px] text-[var(--danger)]">
          <span className="h-1.5 w-1.5 flex-none rounded-full bg-[var(--danger)]" />
          <span className="min-w-0 flex-1 truncate">{error}</span>
          <button className="text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setError(null)}>
            ✕
          </button>
        </div>
      )}

      <div className="flex min-h-0 flex-1 bg-[var(--bg)]">
        {/* 左侧：脚本 + 执行记录 */}
        <aside style={{ width: rail.width }} className="rail-secondary-bg flex flex-none flex-col border-r border-[var(--line)]">
          <div className="flex items-center gap-2 border-b border-[var(--line)] px-3.5 py-3">
            <span className="text-[13px] font-semibold">仿真脚本</span>
            <span className="rounded bg-[var(--surface)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
              {configs.length}
            </span>
          </div>
          <div className="max-h-[42%] flex-1 overflow-y-auto p-2">
            {loading && !configs.length && (
              <div className="px-3 py-6 text-center text-[12px] text-[var(--muted)]">加载中…</div>
            )}
            {!loading && !configs.length && (
              <div className="px-3 py-6 text-center text-[12px] text-[var(--muted)]">
                暂无仿真脚本，点击右上角「新建脚本」创建客户调性
              </div>
            )}
            {configs.map((cfg) => (
              <button
                key={cfg.id}
                className={`mb-1 block w-full cursor-pointer rounded-lg border p-2.5 text-left ${
                  selectedConfigId === cfg.id && !selectedRunId
                    ? 'border-[var(--primary-line)] bg-[var(--primary-weak)]'
                    : 'border-transparent hover:bg-[var(--surface)]'
                }`}
                onClick={() => selectConfig(cfg)}
              >
                <span className="flex items-center gap-1.5">
                  <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-[var(--ink)]" title={cfg.name}>
                    {cfg.name}
                  </span>
                  {cfg.mode === 'draft' && (
                    <span className="flex-none rounded bg-[var(--warning-weak)] px-1 py-0.5 text-[10px] font-medium text-[var(--warning)]">
                      草稿
                    </span>
                  )}
                  <span className="flex-none text-[11px] text-[var(--muted)]">
                    {cfg.max_turns} 轮
                  </span>
                </span>
                <span className="mt-1 block truncate text-[12px] text-[var(--muted)]">
                  {cfg.persona}
                </span>
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2 border-y border-[var(--line)] px-3.5 py-2.5">
            <span className="text-[13px] font-semibold">执行记录</span>
            <span className="rounded bg-[var(--surface)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
              {runs.length}
            </span>
            <span className="ml-auto text-[11px] text-[var(--muted)]">
              {selectedConfigId ? '当前脚本' : '全部'}
            </span>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-2">
            {!configRuns.length && (
              <div className="px-3 py-6 text-center text-[12px] text-[var(--muted)]">
                暂无执行记录，选择脚本后点击「运行仿真」
              </div>
            )}
            {configRuns.map((run) => (
              <button
                key={run.id}
                className={`mb-1 block w-full cursor-pointer rounded-lg border p-2.5 text-left ${
                  selectedRunId === run.id
                    ? 'border-[var(--primary-line)] bg-[var(--primary-weak)]'
                    : 'border-transparent hover:bg-[var(--surface)]'
                }`}
                onClick={() => openRun(run)}
              >
                <span className="flex items-center gap-1.5">
                  <span className="min-w-0 flex-1 truncate text-[12px] font-medium text-[var(--ink)]" title={run.config_name || run.config_id}>
                    {run.config_name || run.config_id}
                  </span>
                  <span
                    className={`flex-none rounded px-1.5 py-0.5 text-[10px] font-medium ${statusClass(run.status)}`}
                  >
                    {STATUS_LABEL[run.status] ?? run.status}
                  </span>
                </span>
                <span className="mt-1 flex items-center gap-2 text-[11px] text-[var(--muted)]">
                  <span>
                    {run.turn_count}/{run.max_turns} 轮
                  </span>
                  <span className="mono">{fmtTime(run.created_at)}</span>
                </span>
              </button>
            ))}
          </div>
        </aside>
        <RailResizeHandle {...rail} />

        {/* 右侧：编辑 / 运行详情 / 脚本详情 */}
        <section className="min-w-0 flex-1 overflow-y-auto bg-[var(--surface)] px-8 py-8">
          <div className="max-w-[780px]">
            {formOpen ? (
              <div className="pb-10">
                <div className="mb-5 flex items-center gap-2">
                  <div className="text-[16px] font-semibold text-[var(--ink)]">
                    {editingId ? '编辑仿真脚本' : '新建仿真脚本'}
                  </div>
                  <button
                    className="ml-auto inline-flex h-8 items-center rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[12px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                    onClick={() => {
                      setFormOpen(false)
                      setEditingId(null)
                    }}
                  >
                    取消
                  </button>
                </div>
                {formError && (
                  <div className="mb-3 rounded-md border border-[#F3C2C2] bg-[#FEF2F2] px-3 py-2 text-[12px] text-[var(--danger)]">
                    {formError}
                  </div>
                )}
                <div className="grid grid-cols-2 gap-3.5">
                  <div className="col-span-2">
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-name">
                      脚本名称
                    </label>
                    <input
                      id="sim-name"
                      className="h-9 w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="如：提前结清-苛刻投诉客户"
                      value={form.name}
                      onChange={(e) => setForm({ ...form, name: e.target.value })}
                    />
                  </div>
                  <div className="col-span-2">
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-persona">
                      客户调性 / 画像
                    </label>
                    <textarea
                      id="sim-persona"
                      className="min-h-[76px] w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 py-2 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="客户是什么样的人、态度如何、说话风格与坚持的点（如：对提前结清很抵触、说话强硬、倾向投诉）"
                      value={form.persona}
                      onChange={(e) => setForm({ ...form, persona: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-scenario">
                      场景背景
                    </label>
                    <textarea
                      id="sim-scenario"
                      className="min-h-[64px] w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 py-2 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="客户为何而来、当前情境"
                      value={form.scenario}
                      onChange={(e) => setForm({ ...form, scenario: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-goals">
                      对话目标 / 策略
                    </label>
                    <textarea
                      id="sim-goals"
                      className="min-h-[64px] w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 py-2 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="客户想达成/试探什么，如何推进对话"
                      value={form.goals}
                      onChange={(e) => setForm({ ...form, goals: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-end">
                      结束条件
                    </label>
                    <textarea
                      id="sim-end"
                      className="min-h-[56px] w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 py-2 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="满足什么条件时模拟器应结束对话"
                      value={form.endCondition}
                      onChange={(e) => setForm({ ...form, endCondition: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-opening">
                      开场白（可选）
                    </label>
                    <textarea
                      id="sim-opening"
                      className="min-h-[56px] w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 py-2 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="留空则由客户模拟器自动生成第一句"
                      value={form.openingMessage}
                      onChange={(e) => setForm({ ...form, openingMessage: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-customer-name">
                      客户名称
                    </label>
                    <input
                      id="sim-customer-name"
                      className="h-9 w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[13px] outline-none focus:border-[var(--primary)]"
                      value={form.customerName}
                      onChange={(e) => setForm({ ...form, customerName: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-customer-id">
                      固定客户 ID（可选）
                    </label>
                    <input
                      id="sim-customer-id"
                      className="h-9 w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[13px] outline-none focus:border-[var(--primary)]"
                      placeholder="留空=每次运行独立客户"
                      value={form.customerId}
                      onChange={(e) => setForm({ ...form, customerId: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-mode">
                      运行模式
                    </label>
                    <select
                      id="sim-mode"
                      className="h-9 w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2 text-[13px] outline-none focus:border-[var(--primary)]"
                      value={form.mode}
                      onChange={(e) =>
                        setForm({ ...form, mode: e.target.value === 'draft' ? 'draft' : 'published' })
                      }
                    >
                      <option value="published">已发布版本（published）</option>
                      <option value="draft">草稿（draft）</option>
                    </select>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-max-turns">
                        最大轮次
                      </label>
                      <input
                        id="sim-max-turns"
                        type="number"
                        min={1}
                        max={30}
                        className="h-9 w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[13px] outline-none focus:border-[var(--primary)]"
                        value={form.maxTurns}
                        onChange={(e) => setForm({ ...form, maxTurns: e.target.value })}
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-timeout">
                        单轮超时（秒）
                      </label>
                      <input
                        id="sim-timeout"
                        type="number"
                        min={0}
                        max={600}
                        className="h-9 w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[13px] outline-none focus:border-[var(--primary)]"
                        value={form.turnTimeout}
                        onChange={(e) => setForm({ ...form, turnTimeout: e.target.value })}
                      />
                    </div>
                  </div>
                  <div className="col-span-2">
                    <label className="mb-1 block text-[12px] font-medium text-[var(--ink-2)]" htmlFor="sim-variables">
                      变量覆盖（JSON，可选）
                    </label>
                    <textarea
                      id="sim-variables"
                      className="min-h-[72px] w-full rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 py-2 font-mono text-[12px] outline-none focus:border-[var(--primary)]"
                      placeholder='{"isSensitive": true, "reason": "投诉"}'
                      value={form.variablesText}
                      onChange={(e) => setForm({ ...form, variablesText: e.target.value })}
                    />
                    <div className="mt-1 text-[11px] text-[var(--muted)]">
                      按变量名覆盖客户级变量；0 表示单轮超时使用系统默认值。
                    </div>
                  </div>
                </div>
                <div className="mt-5 flex items-center gap-2">
                  <button
                    className="inline-flex h-9 items-center rounded-md bg-[var(--primary)] px-4 text-[13px] font-medium text-white hover:opacity-90 disabled:opacity-50"
                    disabled={busy === 'save'}
                    onClick={() => void saveConfig()}
                  >
                    {busy === 'save' ? '保存中…' : '保存脚本'}
                  </button>
                  <span className="text-[12px] text-[var(--muted)]">
                    脚本归属当前 Agent（{currentAgent.agent_id}）
                  </span>
                </div>
              </div>
            ) : selectedRun ? (
              <div>
                <div className="border-b border-[var(--line)] pb-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="text-[16px] font-semibold text-[var(--ink)]">
                      {selectedRun.config_name || '仿真执行'}
                    </div>
                    <span
                      className={`rounded px-2 py-0.5 text-[11px] font-medium ${statusClass(selectedRun.status)}`}
                    >
                      {STATUS_LABEL[selectedRun.status] ?? selectedRun.status}
                    </span>
                    {selectedRun.end_reason && (
                      <span className="rounded bg-[var(--bg)] px-2 py-0.5 text-[11px] text-[var(--ink-2)]">
                        结束原因：{END_LABEL[selectedRun.end_reason] ?? selectedRun.end_reason}
                      </span>
                    )}
                    <div className="ml-auto flex items-center gap-2">
                      {ACTIVE_STATUSES.has(selectedRun.status) && (
                        <button
                          className="inline-flex h-8 items-center rounded-md border border-[#F3C2C2] bg-[#FEF2F2] px-3 text-[12px] font-medium text-[var(--danger)] hover:opacity-90 disabled:opacity-50"
                          disabled={busy === `stop:${selectedRun.id}`}
                          onClick={() => void stopRun(selectedRun.id)}
                        >
                          {busy === `stop:${selectedRun.id}` ? '停止中…' : '停止仿真'}
                        </button>
                      )}
                      <button
                        className="inline-flex h-8 items-center rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[12px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                        onClick={() => {
                          setSelectedRunId(null)
                          setSelectedRun(null)
                        }}
                      >
                        返回脚本
                      </button>
                    </div>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-[var(--muted)]">
                    <span>
                      轮次 {selectedRun.turn_count}/{selectedRun.max_turns}
                    </span>
                    <span className="mono">客户 {selectedRun.customer_id || '—'}</span>
                    <span className="mono">会话 {selectedRun.session_id || '—'}</span>
                    <span>模式 {selectedRun.mode === 'draft' ? '草稿' : '已发布'}</span>
                    <span>开始 {fmtTime(selectedRun.started_at || selectedRun.created_at)}</span>
                  </div>
                  {selectedRun.error && (
                    <div className="mt-2 rounded-md border border-[#F3C2C2] bg-[#FEF2F2] px-3 py-2 text-[12px] text-[var(--danger)]">
                      {selectedRun.error}
                    </div>
                  )}
                </div>

                <div className="flex flex-col">
                  {(selectedRun.turns ?? []).map((turn) => (
                    <section
                      key={`${turn.turn_index}-${turn.request_id}`}
                      className="border-b border-[var(--line)] pb-4 pt-4 last:border-b-0"
                    >
                      <div className="mb-3 flex items-center gap-2 text-[12px] text-[var(--muted)]">
                        <span className="font-medium text-[var(--ink-2)]">第 {turn.turn_index} 轮</span>
                        {turn.customer_reason && (
                          <span className="min-w-0 flex-1 truncate">模拟器理由：{turn.customer_reason}</span>
                        )}
                      </div>
                      <div className="flex flex-col gap-2.5">
                        <div className="flex flex-col items-start gap-1">
                          <span className="text-[11px] text-[var(--muted)]">
                            客户（模拟器）· {selectedRun.customer_id || 'customer'}
                          </span>
                          <div className="max-w-[82%] rounded-xl rounded-tl border border-[var(--primary-line)] bg-[var(--primary-weak)] px-3.5 py-2.5 text-[14px] leading-relaxed whitespace-pre-wrap">
                            {turn.customer_message}
                          </div>
                        </div>
                        <div className="flex flex-col items-end gap-1">
                          <span className="text-[11px] text-[var(--muted)]">{agentName}</span>
                          {turn.status === 'timeout' ? (
                            <div className="rounded-xl rounded-tr border border-[#F3C2C2] bg-[#FEF2F2] px-3.5 py-2.5 text-[12px] text-[var(--danger)]">
                              等待 Agent 回复超时
                            </div>
                          ) : (
                            <div className="max-w-[82%] rounded-xl rounded-tr border border-[var(--line)] bg-[var(--bg)] px-3.5 py-2.5 text-[14px] leading-relaxed whitespace-pre-wrap">
                              {turn.agent_message}
                            </div>
                          )}
                          {turn.trace_id && selectedRun.session_id && (
                            <a
                              className="inline-flex items-center gap-1 text-[12px] text-[var(--primary)] hover:underline"
                              href={`/obs?trace=${encodeURIComponent(turn.trace_id)}&session=${encodeURIComponent(selectedRun.session_id)}`}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              <TraceIcon size={12} />
                              查看链路
                              <span className="mono text-[11px] text-[var(--muted)]">
                                {turn.trace_id.slice(0, 8)}…
                              </span>
                            </a>
                          )}
                        </div>
                      </div>
                    </section>
                  ))}
                  {!selectedRun.turns?.length && ACTIVE_STATUSES.has(selectedRun.status) && (
                    <div className="rounded-xl border border-[var(--line)] bg-[var(--surface)] px-4 py-6 text-center text-[13px] text-[var(--muted)]">
                      仿真运行中，正在生成第一轮对话…
                    </div>
                  )}
                  {!selectedRun.turns?.length && !ACTIVE_STATUSES.has(selectedRun.status) && (
                    <div className="rounded-xl border border-[var(--line)] bg-[var(--surface)] px-4 py-6 text-center text-[13px] text-[var(--muted)]">
                      本轮没有产生对话记录
                    </div>
                  )}
                  {ACTIVE_STATUSES.has(selectedRun.status) && (selectedRun.turns?.length ?? 0) > 0 && (
                    <div className="text-center text-[12px] text-[var(--muted)]">
                      仿真运行中，等待下一轮…
                    </div>
                  )}
                </div>
              </div>
            ) : selectedConfig ? (
              <div className="pb-10">
                <div className="flex items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <div className="text-[16px] font-semibold text-[var(--ink)]">{selectedConfig.name}</div>
                      <span className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
                        {selectedConfig.mode === 'draft' ? '草稿' : '已发布'}
                      </span>
                      <span className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
                        最大 {selectedConfig.max_turns} 轮
                      </span>
                    </div>
                    {selectedConfig.description && (
                      <div className="mt-1.5 text-[12px] leading-relaxed text-[var(--muted)]">{selectedConfig.description}</div>
                    )}
                  </div>
                  <div className="flex flex-none items-center gap-2">
                    <button
                      className="inline-flex h-8 items-center rounded-md bg-[var(--primary)] px-3 text-[12px] font-medium text-white hover:opacity-90 disabled:opacity-50"
                      disabled={busy === `run:${selectedConfig.id}`}
                      onClick={() => void startRun(selectedConfig)}
                    >
                      {busy === `run:${selectedConfig.id}` ? '启动中…' : '运行仿真'}
                    </button>
                    <button
                      className="inline-flex h-8 items-center rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[12px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                      onClick={() => openEdit(selectedConfig)}
                    >
                      编辑
                    </button>
                    <button
                      className="inline-flex h-8 items-center rounded-md border border-[#F3C2C2] bg-[var(--surface)] px-3 text-[12px] text-[var(--danger)] hover:bg-[#FEF2F2]"
                      onClick={() => void removeConfig(selectedConfig)}
                    >
                      删除
                    </button>
                  </div>
                </div>
                <div className="mt-6 grid grid-cols-[108px_1fr] gap-x-5 gap-y-4 border-t border-[var(--line)] pt-5 text-[13px]">
                  <div className="text-[12px] font-medium text-[var(--muted)]">客户调性 / 画像</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--ink)]">
                    {selectedConfig.persona}
                  </div>
                  <div className="text-[12px] font-medium text-[var(--muted)]">场景背景</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--ink-2)]">
                    {selectedConfig.scenario || '—'}
                  </div>
                  <div className="text-[12px] font-medium text-[var(--muted)]">对话目标 / 策略</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--ink-2)]">
                    {selectedConfig.goals || '—'}
                  </div>
                  <div className="text-[12px] font-medium text-[var(--muted)]">结束条件</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--ink-2)]">
                    {selectedConfig.end_condition || '—'}
                  </div>
                  <div className="text-[12px] font-medium text-[var(--muted)]">开场白</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--ink-2)]">
                    {selectedConfig.opening_message || '由模拟器自动生成'}
                  </div>
                  <div className="text-[12px] font-medium text-[var(--muted)]">客户</div>
                  <div className="text-[13px] text-[var(--ink-2)]">
                    {selectedConfig.customer_name}
                    <span className="mono ml-2 text-[12px] text-[var(--muted)]">
                      {selectedConfig.customer_id || '每次运行独立 customer_id'}
                    </span>
                  </div>
                  <div className="text-[12px] font-medium text-[var(--muted)]">变量覆盖</div>
                  <div className="mono text-[12px] leading-relaxed text-[var(--ink-2)]">
                    {Object.keys(selectedConfig.variables || {}).length
                      ? JSON.stringify(selectedConfig.variables)
                      : '无'}
                  </div>
                </div>
                <div className="mt-7 border-t border-[var(--line)] pt-5">
                  <div className="mb-1 text-[13px] font-semibold text-[var(--ink-2)]">该脚本的最近执行</div>
                  {!runs.some((r) => r.config_id === selectedConfig.id) ? (
                    <div className="py-2 text-[12px] text-[var(--muted)]">尚未运行，点击「运行仿真」开始一次对练。</div>
                  ) : (
                    <div className="flex flex-col">
                      {runs
                        .filter((r) => r.config_id === selectedConfig.id)
                        .slice(0, 8)
                        .map((run) => (
                          <button
                            key={run.id}
                            className="flex cursor-pointer items-center gap-2 border-b border-[var(--line)] py-2.5 text-left text-[12px] hover:text-[var(--primary)]"
                            onClick={() => openRun(run)}
                          >
                            <span className={`rounded px-1.5 py-0.5 text-[11px] ${statusClass(run.status)}`}>
                              {STATUS_LABEL[run.status] ?? run.status}
                            </span>
                            <span>
                              {run.turn_count}/{run.max_turns} 轮
                            </span>
                            {run.end_reason && (
                              <span className="text-[var(--muted)]">
                                {END_LABEL[run.end_reason] ?? run.end_reason}
                              </span>
                            )}
                            <span className="mono ml-auto text-[11px] text-[var(--muted)]">
                              {fmtTime(run.created_at)}
                            </span>
                          </button>
                        ))}
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div className="rounded-xl border border-dashed border-[var(--line-strong)] bg-[var(--surface)] px-6 py-14 text-center">
                <div className="text-[14px] font-medium text-[var(--ink-2)]">还没有自动仿真脚本</div>
                <div className="mx-auto mt-2 max-w-[460px] text-[13px] leading-relaxed text-[var(--muted)]">
                  创建一个「客户模拟器」脚本：描述客户调性、场景和对话目标，点击运行后由客户模拟器与
                  {agentName} 自动多轮对练，生成可回看的对话历史与链路。
                </div>
                <button
                  className="mt-5 inline-flex h-9 items-center rounded-md bg-[var(--primary)] px-4 text-[13px] font-medium text-white hover:opacity-90"
                  onClick={openCreate}
                >
                  ＋ 新建脚本
                </button>
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  )
}
