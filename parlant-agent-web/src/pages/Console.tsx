/** 人工坐席台（M2，docs/03-production/03-人工转交.md §2.2）：队列（待接管/我接入的/已结束）
 *  + 会话视图（SSE 同聊天页链路）+ 回复区（显式人工/无痕代发切换 + 交还 AI）。
 *
 * 认领是 DB 原子操作（server UPDATE ... WHERE human_agent_id IS NULL），抢单失败出 409 提示；
 * 回复经 POST /api/sessions/{id}/events（source=human_agent 显式 / human_agent_on_behalf_of_ai_agent
 * 无痕），server 侧落 session_messages（sender_type=human/ai）并经 SSE 透传给用户聊天页。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { agentsApi, handoffApi, sessionsApi } from '../api/client'
import type { AgentInfo, SessionLedgerRow, SessionMessage } from '../api/types'
import { useApp } from '../store/app'
import { SendIcon } from '../components/Icons'
import { agentLabel } from '../utils/agent'
import { startSseWithReconnect, type SseConnection } from '../utils/sse'

function uuid() {
  return crypto.randomUUID()
}

interface SseEvent {
  id?: string
  source?: string
  kind?: string
  offset?: number
  data?: { message?: string; chunks?: (string | null)[]; status?: string; participant?: { id?: string; display_name?: string } }
}

type Scope = 'pending' | 'mine' | 'closed'

const SCOPE_LABEL: Record<Scope, string> = { pending: '待接管', mine: '我接入的', closed: '已完结' }

export default function Console() {
  const navigate = useNavigate()
  const { currentUser } = useApp()
  const [params, setParams] = useSearchParams()
  const [agents, setAgents] = useState<AgentInfo[]>([])
  const [agentFilter, setAgentFilter] = useState('')

  const [scope, setScope] = useState<Scope>('pending')
  const [kw, setKw] = useState('')
  const [queue, setQueue] = useState<SessionLedgerRow[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [activeLedger, setActiveLedger] = useState<SessionLedgerRow | null>(null)
  const [messages, setMessages] = useState<SessionMessage[]>([])
  const [input, setInput] = useState('')
  const [explicit, setExplicit] = useState(true) // 显式人工（带标识）/ 无痕代发
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const sseRef = useRef<SseConnection | null>(null)
  const offsetRef = useRef(0)
  const threadRef = useRef<HTMLDivElement>(null)
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null)

  useEffect(() => {
    threadRef.current?.scrollTo({ top: threadRef.current.scrollHeight })
  }, [messages])

  // Agent 列表：队列行展示 Agent 名称 + 按 Agent 筛选（坐席台为跨 Agent 全局队列）
  useEffect(() => {
    agentsApi.list().then(setAgents).catch(() => {})
  }, [])

  const agentName = useCallback(
    (id: string | null | undefined) => {
      if (!id) return '—'
      const a = agents.find((x) => x.agent_id === id)
      return agentLabel(a ?? { agent_id: id })
    },
    [agents],
  )

  const loadQueue = useCallback(
    (s: Scope) => {
      handoffApi
        .queue(s)
        .then((r) => setQueue(r.sessions))
        .catch((err) => setError(err instanceof Error ? `队列加载失败：${err.message}` : '队列加载失败'))
    },
    [],
  )

  // 队列轮询（10s；坐席台无人推送通道前的轻量方案，SSE 队列推送列为增强）
  useEffect(() => {
    loadQueue(scope)
    if (pollRef.current) clearInterval(pollRef.current)
    pollRef.current = setInterval(() => loadQueue(scope), 10000)
    return () => {
      if (pollRef.current) clearInterval(pollRef.current)
    }
  }, [scope, loadQueue])

  const closeSse = () => {
    sseRef.current?.close()
    sseRef.current = null
  }

  const startSse = (sessionId: string, minOffset: number) => {
    let conn: SseConnection | null = null
    conn = startSseWithReconnect({
      initialOffset: minOffset,
      urlForOffset: (since) => sessionsApi.eventsUrl(sessionId, since),
      onMessage: (e) => {
      let ev: SseEvent
      try {
        ev = JSON.parse(e.data)
      } catch {
        return
      }
      const off = ev.offset ?? 0
      if (off >= offsetRef.current) {
        offsetRef.current = off + 1
        conn?.updateOffset(offsetRef.current)
      }
      if (ev.kind !== 'message') return
      const src = ev.source
      const text = ev.data?.message ?? ''
      if (src === 'customer') {
        setMessages((prev) =>
          prev.some((m) => m.message_id === ev.id)
            ? prev
            : [...prev, makeMsg(ev.id, 'customer', text, off, null, null)],
        )
      } else if (src === 'ai_agent') {
        setMessages((prev) => {
          const idx = prev.findIndex((m) => m.message_id === ev.id)
          if (idx >= 0) {
            const next = [...prev]
            next[idx] = { ...next[idx], content: text || next[idx].content, status: 'completed' }
            return next
          }
          return [...prev, makeMsg(ev.id, 'agent', text, off, 'ai', null)]
        })
      } else if (src === 'human_agent' || src === 'human_agent_on_behalf_of_ai_agent') {
        // 本人或其它坐席的人工回复（server 落库时已记 sender_type；SSE 仅做实时渲染）
        const name = ev.data?.participant?.display_name ?? null
        const st = src === 'human_agent' ? ('human' as const) : ('ai' as const)
        setMessages((prev) => {
          if (prev.some((m) => m.message_id === ev.id)) return prev
          // SSE 先于 POST 响应到达（弱网常见）：原地认领本人同文本的乐观副本，消除双显窗口
          const pi = prev.findIndex(
            (m) => m.role === 'agent' && m.status === 'pending' && m.content === text && m.sender_type === st,
          )
          if (pi >= 0) {
            const next = [...prev]
            next[pi] = { ...next[pi], message_id: ev.id ?? next[pi].message_id, status: 'completed', event_offset: off, human_agent_name: st === 'human' ? name : null }
            return next
          }
          return [...prev, makeMsg(ev.id, 'agent', text, off, st, st === 'human' ? name : null)]
        })
      }
    },
    })
    sseRef.current = conn
  }

  const openSession = useCallback((row: SessionLedgerRow) => {
    closeSse()
    setActiveId(row.session_id)
    setActiveLedger(row)
    setMessages([])
    setError(null)
    offsetRef.current = 0
    sessionsApi
      .messages(row.session_id)
      .then((r) => {
        setMessages(r.messages)
        const maxOff = Math.max(0, ...r.messages.map((m) => m.event_offset ?? 0))
        offsetRef.current = maxOff
        startSse(row.session_id, maxOff)
      })
      .catch(() => {})
  }, [])

  // 深链 ?session=（用户聊天页转接卡片跳转）
  useEffect(() => {
    const sid = params.get('session')
    if (!sid || activeId === sid) return
    sessionsApi
      .detail(sid)
      .then((r) => {
        if (r.ledger) openSession(r.ledger)
      })
      .catch(() => setError(`会话 ${sid} 不存在或已删除`))
  }, [params, activeId, openSession])

  const claim = async (row: SessionLedgerRow) => {
    setError(null)
    setNotice(null)
    try {
      await handoffApi.claim(row.session_id)
      // 认领成功 → 刷新本地行归属，进入可回复状态
      setQueue((prev) => prev.map((s) => (s.session_id === row.session_id ? { ...s, human_agent_id: currentUser.user_id } : s)))
      if (activeId === row.session_id) setActiveLedger({ ...row, human_agent_id: currentUser.user_id })
      setNotice(`已认领「${row.title ?? row.session_id}」，现在可以回复了`)
      // 从待接管认领的 → 自动切到"我接入的"（该会话已从 pending 移除，停留原 tab 会让人以为丢了）
      if (scope === 'pending') setScope('mine')
      else loadQueue(scope)
    } catch (err) {
      setError(err instanceof Error ? err.message : '认领失败')
      loadQueue(scope) // 抢单失败刷新队列（该行可能已被他人认领）
    }
  }

  const returnToAi = async () => {
    if (!activeId) return
    setError(null)
    try {
      await handoffApi.returnToAi(activeId)
      setActiveLedger((prev) => (prev ? { ...prev, mode: 'auto', human_agent_id: null } : prev))
      loadQueue(scope)
    } catch (err) {
      setError(err instanceof Error ? err.message : '交还失败')
    }
  }

  const mine = activeLedger?.human_agent_id === currentUser.user_id
  const canReply = Boolean(activeId && mine && activeLedger?.mode === 'manual' && activeLedger?.valid !== false)

  const send = async () => {
    const text = input.trim()
    if (!text || !canReply || !activeId) return
    setInput('')
    const requestId = uuid()
    const tempId = uuid()
    // 乐观插入（sender_type 按当前模式 + pending 标记；SSE 回显按 pending+同文本原地认领，
    // POST 返回真实 id 后兜底对账——双通道乱序下也不出现双显，与 Simulate 同款）
    setMessages((prev) => [
      ...prev,
      { ...makeMsg(tempId, 'agent', text, offsetRef.current, explicit ? 'human' : 'ai', explicit ? currentUser.user_name : null), status: 'pending' },
    ])
    try {
      const event = await sessionsApi.postEvent(
        activeId,
        {
          kind: 'message',
          source: explicit ? 'human_agent' : 'human_agent_on_behalf_of_ai_agent',
          message: text,
        },
        { request_id: requestId, user_id: currentUser.user_id, user_name: currentUser.user_name },
      )
      if (event && typeof (event as { id?: string }).id === 'string') {
        const realId = (event as { id: string }).id
        // SSE 可能先于 POST 响应到达（独立通道）：真实消息已回显时丢弃乐观副本，
        // 否则盲目改名会得到两条同 id 消息（与 Simulate 同款竞态，2026-12-06 修）
        setMessages((prev) =>
          prev.some((m) => m.message_id === realId)
            ? prev.filter((m) => m.message_id !== tempId)
            : prev.map((m) => (m.message_id === tempId ? { ...m, message_id: realId, status: 'completed' } : m)),
        )
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '发送失败')
    }
  }

  // 会话列表筛选（标题 / session_id / 客户消息预览）
  const kwTrim = kw.trim()
  const agentQueue = agentFilter ? queue.filter((s) => s.agent_id === agentFilter) : queue
  const shownQueue = kwTrim
    ? agentQueue.filter(
        (s) =>
          (s.title ?? '').includes(kwTrim) ||
          s.session_id.includes(kwTrim) ||
          (s.preview ?? '').includes(kwTrim),
      )
    : agentQueue
  // 筛选项：全部 Agent ∪ 队列里出现的 Agent（避免 Agent 已删除/列表加载失败时漏选）
  const agentOptions = Array.from(
    new Map(
      [
        ...agents.map((a) => [a.agent_id, agentLabel(a)] as [string, string]),
        ...queue.map((s) => [s.agent_id, agentName(s.agent_id)] as [string, string]),
      ],
    ).entries(),
  )

  return (
    <div className="flex h-screen min-w-0 flex-col">
      {/* topbar */}
      <div className="flex h-[56px] flex-none items-center gap-3 border-b border-[var(--line)] bg-[var(--surface)] px-4">
        <div className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--warning-weak)] text-[14px] font-semibold text-[var(--warning)]">
          坐
        </div>
        <div>
          <div className="text-[14px] font-semibold">人工坐席台</div>
          <div className="mono text-[12px] text-[var(--muted)]">
            {currentUser.user_name}（{currentUser.user_id}） · 跨 Agent 人工会话队列
          </div>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <select
            className="h-9 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2 text-[13px] text-[var(--ink-2)] outline-none"
            title="按 Agent 筛选队列"
            value={agentFilter}
            onChange={(e) => setAgentFilter(e.target.value)}
          >
            <option value="">全部 Agent</option>
            {agentOptions.map(([id, name]) => (
              <option key={id} value={id}>{name}</option>
            ))}
          </select>
          <button
            className="inline-flex h-9 items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[13px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9]"
            onClick={() => navigate('/')}
          >
            ← 返回工作台
          </button>
        </div>
      </div>

      {error && (
        <div className="mx-auto mt-3 flex w-[min(920px,calc(100%-2rem))] items-center gap-2 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3.5 py-2.5 text-[13px] text-[var(--danger)]">
          <span className="h-1.5 w-1.5 flex-none rounded-full bg-[var(--danger)]" />
          {error}
          <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setError(null)}>✕</button>
        </div>
      )}
      {notice && (
        <div className="mx-auto mt-3 flex w-[min(920px,calc(100%-2rem))] items-center gap-2 rounded-lg border border-[#B7E4C7] bg-[var(--success-weak)] px-3.5 py-2.5 text-[13px] text-[var(--success)]">
          <span className="h-1.5 w-1.5 flex-none rounded-full bg-[var(--success)]" />
          {notice}
          <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setNotice(null)}>✕</button>
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        {/* 队列 */}
        <aside className="rail-secondary-bg flex w-[300px] flex-none flex-col border-r border-[var(--line)]">
          {/* 状态 tab：待接管 / 我接入的 / 已完结（从顶栏挪到队列上方） */}
          <div className="border-b border-[var(--line)] p-2.5">
            <div className="flex items-center gap-0.5 rounded-lg border border-[var(--line)] bg-[var(--surface)] p-0.5">
              {(Object.keys(SCOPE_LABEL) as Scope[]).map((s) => (
                <button
                  key={s}
                  className={`h-8 flex-1 rounded-md px-2 text-[13px] font-medium transition ${
                    scope === s ? 'bg-[var(--surface)] text-[var(--ink)] shadow-sm' : 'text-[var(--muted)] hover:text-[var(--ink)]'
                  }`}
                  onClick={() => setScope(s)}
                >
                  {SCOPE_LABEL[s]}
                </button>
              ))}
            </div>
            <div className="mt-2 flex h-[30px] items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2 text-[var(--muted)]">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                <circle cx="11" cy="11" r="7" />
                <path d="M21 21l-4.35-4.35" />
              </svg>
              <input
                className="flex-1 border-0 bg-transparent text-[13px] text-[var(--ink)] outline-none"
                placeholder="搜索会话…"
                value={kw}
                onChange={(e) => setKw(e.target.value)}
              />
            </div>
            <div className="mt-1.5 px-0.5 text-[12px] text-[var(--muted)]">
              {SCOPE_LABEL[scope]}（{kwTrim || agentFilter ? `${shownQueue.length}/${agentQueue.length}` : queue.length}）
            </div>
          </div>
          <div className="flex-1 overflow-y-auto p-2">
            {shownQueue.map((s) => (
              <div
                key={s.session_id}
                className={`mb-0.5 block w-full cursor-pointer rounded-lg border p-2.5 text-left ${
                  activeId === s.session_id
                    ? 'border-[var(--primary-line)] bg-[var(--primary-weak)]'
                    : 'border-transparent hover:bg-[var(--surface)]'
                }`}
                onClick={() => {
                  setParams({ session: s.session_id })
                  openSession(s)
                }}
              >
                <span className="flex items-center gap-1.5">
                  <span className="truncate text-[13px] font-semibold text-[var(--ink)]" title={s.title ?? '未命名会话'}>
                    {s.title ?? '未命名会话'}
                  </span>
                  {scope === 'pending' && (
                    <button
                      className="ml-auto flex-none cursor-pointer rounded-md bg-[var(--primary)] px-2 py-0.5 text-[11px] font-medium text-white hover:opacity-85"
                      onClick={(e) => {
                        e.stopPropagation()
                        claim(s)
                      }}
                    >
                      认领
                    </button>
                  )}
                  {scope === 'mine' && s.human_agent_id === currentUser.user_id && (
                    <span className="ml-auto flex-none rounded bg-[var(--primary-weak)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--primary)]">我</span>
                  )}
                </span>
                {s.preview && (
                  <span className="mt-0.5 block truncate text-[12px] text-[var(--ink-2)]">{s.preview}</span>
                )}
                <span
                  className="mono mt-0.5 block truncate text-[11px] text-[var(--muted)]"
                  title={`${s.agent_id} · ${s.session_id}`}
                >
                  {agentName(s.agent_id)} · {s.session_id}
                  {s.handoff_at && ` · ${new Date(s.handoff_at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`}
                </span>
                {scope === 'closed' && (
                  <span className="mt-0.5 block text-[11px] text-[var(--muted)]">
                    {s.returned_at
                      ? `已由 ${s.human_agent_id ?? '—'} 交还 AI · ${new Date(s.returned_at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`
                      : `会话已结束${s.human_agent_id ? ` · 处理人 ${s.human_agent_id}` : ''}`}
                  </span>
                )}
              </div>
            ))}
            {!shownQueue.length && (
              <div className="px-4 py-8 text-center text-[13px] text-[var(--muted)]">
                {kw.trim()
                  ? '无匹配会话'
                  : scope === 'pending'
                    ? '暂无待接管的转人工会话'
                    : scope === 'mine'
                      ? '暂无你接入的会话'
                      : '暂无已完结的人工服务会话'}
              </div>
            )}
          </div>
        </aside>

        {/* 会话视图 + 回复区 */}
        <section className="flex min-w-0 flex-1 flex-col bg-[var(--surface)]">
          {!activeId ? (
            <div className="flex flex-1 items-center justify-center text-[14px] text-[var(--muted)]">
              从左侧队列选择一个会话
            </div>
          ) : (
            <>
              {/* 会话状态条 */}
              <div className="flex flex-none items-center gap-2 border-b border-[var(--line)] bg-[var(--surface)] px-6 py-2 text-[13px]">
                <span className={`h-1.5 w-1.5 rounded-full ${activeLedger?.mode === 'manual' ? 'bg-[var(--warning)]' : 'bg-[var(--success)]'}`} />
                {activeLedger?.mode === 'manual'
                  ? mine
                    ? `人工服务中 · 你已认领`
                    : activeLedger?.human_agent_id
                      ? `人工服务中 · 坐席 ${activeLedger.human_agent_id} 处理中`
                      : '人工服务中 · 待认领'
                  : '已交还 AI 自动回复'}
                {activeLedger && (
                  <span className="text-[12px] text-[var(--muted)]">· {agentName(activeLedger.agent_id)}</span>
                )}
                <span className="mono ml-auto text-[11px] text-[var(--muted)]">{activeId}</span>
                {activeLedger?.mode === 'manual' && mine && (
                  <button
                    className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[12px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                    onClick={returnToAi}
                  >
                    交还 AI
                  </button>
                )}
                {activeLedger?.mode === 'manual' && !mine && !activeLedger?.human_agent_id && (
                  <button
                    className="rounded-md bg-[var(--primary)] px-2.5 py-1 text-[12px] font-medium text-white hover:opacity-85"
                    onClick={() => activeLedger && claim(activeLedger)}
                  >
                    认领本会话
                  </button>
                )}
              </div>

              {/* 消息流 */}
              <div ref={threadRef} className="flex-1 overflow-y-auto px-8 pb-3 pt-4">
                <div className="mx-auto flex max-w-[720px] flex-col gap-4">
                  {messages.map((m) => (
                    <div key={m.message_id} className={`flex flex-col gap-1.5 ${m.role === 'customer' ? 'items-start' : 'items-end'}`}>
                      <div className={`flex items-center gap-1.5 text-[12px] text-[var(--muted)] ${m.role === 'agent' ? 'flex-row-reverse' : ''}`}>
                        {m.role === 'customer' ? m.user_name ?? '客户' : m.sender_type === 'human' ? `人工客服${m.human_agent_name ? `·${m.human_agent_name}` : ''}` : m.agent_name ?? 'AI'}
                        {m.role === 'agent' && m.sender_type === 'human' && (
                          <span className="inline-flex items-center gap-1 rounded-full border border-[var(--warning-line,var(--line))] bg-[var(--warning-weak)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--warning)]">
                            <span className="h-1 w-1 rounded-full bg-[var(--warning)]" />
                            人工
                          </span>
                        )}
                      </div>
                      <div
                        className={`max-w-[72%] rounded-xl px-3.5 py-2.5 text-[14px] leading-relaxed ${
                          m.role === 'customer'
                            ? 'rounded-tl border border-[var(--primary-line)] bg-[var(--primary-weak)]'
                            : m.sender_type === 'human'
                              ? 'rounded-tr border border-[var(--warning-line,var(--line))] bg-[var(--warning-weak)]'
                              : 'rounded-tr border border-[var(--line)] bg-[var(--bg)]'
                        }`}
                      >
                        {m.content}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* 回复区 */}
              <div className="flex-none border-t border-[var(--line)] bg-[var(--surface)] px-8 pb-4 pt-3">
                <div className="mx-auto max-w-[720px]">
                  {!canReply && (
                    <div className="mb-2 text-[12px] text-[var(--muted)]">
                      {activeLedger?.mode !== 'manual'
                        ? '会话已交还 AI，人工回复已停用'
                        : '认领该会话后才能回复'}
                    </div>
                  )}
                  <div className="flex items-center gap-3">
                    {/* 发送模式切换：显式人工（客户可见标识）/ 无痕代发（呈现为 AI） */}
                    <div className="flex flex-none items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--bg)] p-0.5">
                      <button
                        className={`h-7.5 rounded-md px-2.5 text-[12px] font-medium transition ${explicit ? 'bg-[var(--surface)] text-[var(--warning)] shadow-sm' : 'text-[var(--muted)]'}`}
                        onClick={() => setExplicit(true)}
                      >
                        显式人工
                      </button>
                      <button
                        className={`h-7.5 rounded-md px-2.5 text-[12px] font-medium transition ${!explicit ? 'bg-[var(--surface)] text-[var(--primary)] shadow-sm' : 'text-[var(--muted)]'}`}
                        onClick={() => setExplicit(false)}
                      >
                        无痕代发
                      </button>
                    </div>
                    <div className="flex flex-1 items-center rounded-xl border border-[var(--line-strong)] bg-[var(--surface)] px-3.5 py-2 transition focus-within:border-[var(--primary)] focus-within:shadow-[0_0_0_3px_var(--primary-weak)]">
                      <textarea
                        className="max-h-[120px] min-h-[20px] flex-1 resize-none border-0 bg-transparent text-[14px] leading-relaxed text-[var(--ink)] outline-none disabled:opacity-50"
                        rows={1}
                        placeholder={canReply ? '输入回复…（Enter 发送）' : '认领后可回复'}
                        value={input}
                        disabled={!canReply}
                        onChange={(e) => setInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && !e.shiftKey) {
                            e.preventDefault()
                            send()
                          }
                        }}
                      />
                      <button
                        className="grid h-9 w-9 flex-none cursor-pointer place-items-center rounded-lg bg-[var(--primary)] text-white disabled:cursor-not-allowed disabled:bg-[#A5B4FC]"
                        disabled={!canReply || !input.trim()}
                        onClick={send}
                      >
                        <SendIcon size={15} />
                      </button>
                    </div>
                  </div>
                  <div className="mt-1.5 text-[11px] text-[var(--muted)]">
                    {explicit ? '显式人工：客户侧消息带「人工客服·昵称」标识' : '无痕代发：客户侧呈现为 AI 回复，无人工标识'}
                  </div>
                </div>
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  )
}

function makeMsg(
  id: string | undefined,
  role: 'customer' | 'agent',
  content: string,
  offset: number,
  senderType: 'ai' | 'human' | null,
  humanName: string | null,
): SessionMessage {
  return {
    id: -1,
    session_id: '',
    request_id: '',
    message_id: id ?? uuid(),
    role,
    user_id: null,
    user_name: null,
    agent_id: null,
    agent_name: role === 'agent' && senderType !== 'human' ? 'AI' : null,
    content,
    content_type: 'text',
    trace_id: null,
    status: 'completed',
    event_offset: offset,
    sender_type: senderType ?? 'ai',
    human_agent_name: humanName,
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  }
}
