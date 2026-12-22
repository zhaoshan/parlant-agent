/** Agent 首页（onboarding）：无侧栏，全宽卡片 + 搜索 + 创建 + JSON 导入。 */
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { agentsApi, handoffApi } from '../api/client'
import type { AgentInfo } from '../api/types'
import CreateDialog from '../components/CreateDialog'
import TenantMenu from '../components/TenantMenu'
import { HeadsetIcon } from '../components/Icons'
import ImportDialog from '../components/ImportDialog'
import { useApp } from '../store/app'
import { agentLabel } from '../utils/agent'

export default function Home() {
  const navigate = useNavigate()
  const { setAgents, setCurrentAgent } = useApp()
  const [agents, setLocal] = useState<AgentInfo[]>([])
  const [kw, setKw] = useState('')
  const [filter, setFilter] = useState<'all' | 'published' | 'draft'>('all')
  const [importOpen, setImportOpen] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [pendingHandoff, setPendingHandoff] = useState(0)

  // 首页右上角人工坐席入口：显示当前待接管数（跨 Agent 全局队列）
  useEffect(() => {
    handoffApi
      .queue('pending')
      .then((r) => setPendingHandoff(r.sessions.length))
      .catch(() => {})
  }, [])

  /** 创建/导入成功后：刷新列表 → 设当前 Agent → 进入构建页。 */
  const enterAgent = (agentId: string) => {
    setCreateOpen(false)
    setImportOpen(false)
    agentsApi.list().then((list) => {
      setAgents(list)
      setLocal(list)
      const a = list.find((x) => x.agent_id === agentId)
      if (a) {
        setCurrentAgent(a)
        navigate('/build')
      } else {
        navigate('/')
      }
    })
  }

  useEffect(() => {
    agentsApi
      .list()
      .then((list) => {
        setLocal(list)
        setAgents(list)
      })
      .catch(() => {})
  }, [setAgents])

  const shown = agents.filter((a) => {
    if (kw) {
      const k = kw.toLowerCase()
      const hit = a.agent_id.toLowerCase().includes(k) || (a.name ?? '').toLowerCase().includes(k)
      if (!hit) return false
    }
    if (filter === 'published' && !a.published_version) return false
    if (filter === 'draft' && a.published_version) return false
    return true
  })

  const enter = (a: AgentInfo) => {
    setCurrentAgent(a)
    navigate('/build')
  }

  return (
    <div className="min-h-screen bg-[var(--bg)]">
      {/* 顶部品牌栏：左品牌，右 = 当前租户 + 切换菜单；导入/创建按钮已下放至列表上方 */}
      <header className="sticky top-0 z-10 flex h-14 items-center border-b border-[var(--line)] bg-[var(--surface)] px-7">
        <div className="flex items-center gap-2.5">
          <div className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--primary)] text-sm font-bold text-white">P</div>
          <div>
            <div className="text-sm font-semibold text-[var(--ink)]">AgentStudio</div>
            <div className="text-[11px] text-[var(--muted)]">Agent 工作台 · 首页</div>
          </div>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <button
            className="inline-flex h-9 items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[13px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9]"
            title="人工坐席台（跨 Agent 人工会话队列）"
            onClick={() => navigate('/console')}
          >
            <HeadsetIcon size={14} />
            人工坐席
            {pendingHandoff > 0 && (
              <span className="rounded-full bg-[var(--warning-weak)] px-1.5 py-0.5 text-[11px] font-semibold text-[var(--warning)]">
                {pendingHandoff}
              </span>
            )}
          </button>
          <TenantMenu />
        </div>
      </header>

      <main className="mx-auto max-w-[1180px] px-7 pb-12 pt-8">
        <div className="mb-5">
          <h1 className="text-[22px] font-semibold tracking-tight">Agent 首页</h1>
          <p className="mt-1.5 text-[13px] leading-relaxed text-[var(--ink-2)]">
            选择要进入的 Agent（点击卡片进入 Agent 构建）；进入后所有操作作用于该 Agent
            <span className="mono ml-1 text-[12px]">· GET /api/agents</span>
          </p>
        </div>

        {/* 搜索 + 筛选 */}
        <div className="mb-4 flex items-center gap-2.5">
          <div className="flex h-[34px] w-[320px] items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[var(--muted)]">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <circle cx="11" cy="11" r="7" />
              <path d="M21 21l-4.35-4.35" />
            </svg>
            <input
              className="flex-1 border-0 bg-transparent text-[13px] text-[var(--ink)] outline-none"
              placeholder="搜索 Agent 名称 / ID…"
              value={kw}
              onChange={(e) => setKw(e.target.value)}
            />
          </div>
          {(['all', 'published', 'draft'] as const).map((f) => (
            <button
              key={f}
              className={`h-8 rounded-full px-2.5 text-[13px] ${
                filter === f ? 'bg-[var(--primary-weak)] font-medium text-[var(--primary)]' : 'text-[var(--ink-2)] hover:bg-[#EDF0F4]'
              }`}
              onClick={() => setFilter(f)}
            >
              {f === 'all' ? '全部' : f === 'published' ? '已发布' : '草稿'}
            </button>
          ))}
          <div className="ml-auto flex items-center gap-2">
            <span className="text-[13px] text-[var(--ink-2)]">
              共 <b className="mono text-[var(--ink)]">{agents.length}</b> 个 Agent
            </span>
            <button
              className="inline-flex h-9 items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3.5 text-[13px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9]"
              onClick={() => setImportOpen(true)}
            >
              导入 JSON
            </button>
            <button
              className="inline-flex h-9 items-center gap-1.5 rounded-md bg-[var(--primary)] px-3.5 text-[13px] font-medium text-white hover:bg-[#4338CA]"
              onClick={() => setCreateOpen(true)}
            >
              ＋ 创建 Agent
            </button>
          </div>
        </div>

        {/* 卡片 */}
        <div className="grid grid-cols-[repeat(auto-fill,minmax(340px,1fr))] gap-3.5">
          {shown.map((a) => (
            <div
              key={a.agent_id}
              className="flex cursor-pointer flex-col rounded-[11px] border border-[var(--line)] bg-[var(--surface)] p-4 transition hover:border-[var(--primary-line)] hover:shadow-[0_2px_12px_rgba(79,70,229,.06)]"
              onClick={() => enter(a)}
            >
              <div className="flex items-start gap-3">
                <div className="grid h-9 w-9 flex-none place-items-center rounded-[10px] bg-[var(--primary-weak)] text-base font-bold text-[var(--primary)]">
                  {agentLabel(a).slice(0, 1).toUpperCase()}
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2 text-[16px] font-semibold">
                    <span className="truncate">{agentLabel(a)}</span>
                    {a.published_version ? (
                      <span className="inline-flex h-5 flex-none items-center gap-1 rounded px-1.5 text-[11px] font-medium text-[var(--success)]">
                        <span className="h-1.5 w-1.5 rounded-full bg-[var(--success)]" />已发布
                      </span>
                    ) : (
                      <span className="inline-flex h-5 flex-none items-center gap-1 rounded bg-[#F1F5F9] px-1.5 text-[11px] font-medium text-[var(--ink-2)]">
                        <span className="h-1.5 w-1.5 rounded-full bg-[#94A3B8]" />草稿
                      </span>
                    )}
                  </div>
                  <div className="mono mt-1 truncate text-[11px] text-[var(--muted)]">{a.agent_id}</div>
                </div>
                <div className="ml-auto text-right text-[12px] text-[var(--muted)]">
                  {a.published_version ? (
                    <>
                      当前 v<b className="text-[var(--ink-2)]">{a.published_version}</b>
                      <br />
                      <span className="text-[var(--success)]">● 已加载</span>
                    </>
                  ) : (
                    <>
                      最新 v<b className="text-[var(--ink-2)]">{a.latest_version}</b>
                      <br />
                      <span className="text-[var(--muted)]">未加载</span>
                    </>
                  )}
                </div>
              </div>
              <div className="mt-3 line-clamp-2 flex-1 text-[13px] leading-relaxed text-[var(--ink-2)]">
                {a.description?.trim() || `${agentLabel(a)} 业务说明待完善……`}
              </div>
              <div className="mt-3.5 flex flex-wrap items-center gap-x-3 gap-y-1">
                {(() => {
                  const s = a.summary
                  const rows = s
                    ? [
                        ['指南', s.guidelines],
                        ['旅程', s.journeys],
                        ['节点', s.states],
                        ['变量', s.variables],
                        ['术语', s.glossary],
                        ['话术', s.canned_responses],
                        ['工具', s.tools],
                      ].filter(([, n]) => (n as number) > 0)
                    : null
                  return rows?.length ? (
                    rows.map(([label, n]) => (
                      <span key={label as string} className="inline-flex items-center gap-1 rounded-md bg-[#F1F5F9] px-1.5 py-0.5 text-[12px] text-[var(--ink-2)]">
                        <span className="font-medium text-[var(--ink)]">{n}</span>
                        {label}
                      </span>
                    ))
                  ) : (
                    <span className="text-[12px] text-[var(--muted)]">暂无组件</span>
                  )
                })()}
                <span className="ml-auto cursor-pointer text-[13px] text-[var(--primary)]">进入 Agent →</span>
              </div>
            </div>
          ))}
          {/* 创建 Agent（从零）：空定义 → 存草稿 → 进入构建页 */}
          <div
            className="grid cursor-pointer place-items-center rounded-[11px] border border-dashed border-[var(--line-strong)] p-4 text-center text-[var(--muted)]"
            onClick={() => setCreateOpen(true)}
          >
            <div>
              <div className="mb-2 text-[26px] text-[var(--line-strong)]">＋</div>
              <div className="text-[14px] font-medium text-[var(--ink-2)]">创建新的 Agent</div>
              <div className="mt-1 text-[12px]">从空定义起步，进入构建页逐步配置</div>
            </div>
          </div>
        </div>
        <div className="mt-6 text-center text-[12px] text-[var(--muted)]">
          AgentStudio · 所有操作作用于当前 Agent
        </div>
      </main>

      {/* JSON 导入 / 创建：校验/生成 → 存草稿 → 进入构建页 */}
      {importOpen && <ImportDialog onClose={() => setImportOpen(false)} onCreated={enterAgent} />}
      {createOpen && <CreateDialog onClose={() => setCreateOpen(false)} onCreated={enterAgent} />}
    </div>
  )
}
