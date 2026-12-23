/** 会话诊断面板（追踪与观测 · 会话记录右栏）：发起异步诊断、轮询状态、查看/再次查看诊断结果。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { diagnosisApi, type DiagnosisRecord } from '../api/client'

const STATUS_LABEL: Record<string, string> = {
  pending: '已发起',
  running: '执行中',
  completed: '诊断完成',
  failed: '诊断失败',
}
const SEV_CLS: Record<string, string> = {
  error: 'bg-[#FEF2F2] text-[var(--danger)] border-[#F3C2C2]',
  warning: 'bg-[var(--warning-weak)] text-[var(--warning)] border-[#E7C08B]',
  info: 'bg-[var(--bg)] text-[var(--ink-2)] border-[var(--line)]',
}

function isActive(d: DiagnosisRecord | null): boolean {
  return !!d && (d.status === 'pending' || d.status === 'running')
}

export default function DiagnosisPanel(props: { sessionId: string; pollMs?: number }) {
  const { sessionId, pollMs = 2000 } = props
  const [diagnosis, setDiagnosis] = useState<DiagnosisRecord | null>(null)
  const [starting, setStarting] = useState(false)
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const stopPoll = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current)
      timerRef.current = null
    }
  }, [])

  const refresh = useCallback(async () => {
    try {
      const r = await diagnosisApi.latest(sessionId)
      setDiagnosis(r.diagnosis)
      if (!isActive(r.diagnosis)) stopPoll()
    } catch {
      /* 轮询失败忽略，下次再试 */
    }
  }, [sessionId, stopPoll])

  useEffect(() => {
    stopPoll()
    const t = setTimeout(() => void refresh(), 0)
    return () => {
      clearTimeout(t)
      stopPoll()
    }
  }, [sessionId, refresh, stopPoll])

  useEffect(() => {
    if (isActive(diagnosis) && !timerRef.current) {
      timerRef.current = setInterval(refresh, pollMs)
    } else if (!isActive(diagnosis)) {
      stopPoll()
    }
    return () => {
      if (!isActive(diagnosis)) stopPoll()
    }
  }, [diagnosis, pollMs, refresh, stopPoll])

  const start = async () => {
    setStarting(true)
    setError(null)
    try {
      const r = await diagnosisApi.start(sessionId)
      setDiagnosis(r.diagnosis)
      if (!isActive(r.diagnosis)) await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : '发起诊断失败')
    } finally {
      setStarting(false)
    }
  }

  const progress = diagnosis?.progress
  const progressText =
    progress && progress.total_turns
      ? `${progress.stage ?? ''} ${progress.turn ?? 0}/${progress.total_turns}`
      : ''
  const staleDraft = !!diagnosis && !!diagnosis.is_draft && diagnosis.is_current_version === false
  const staleVersion = !!diagnosis && !diagnosis.is_draft && diagnosis.is_current_version === false

  return (
    <div className="flex items-center gap-1.5">
      {diagnosis && (
        <span
          className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
            diagnosis.status === 'failed'
              ? 'bg-[#FEF2F2] text-[var(--danger)]'
              : diagnosis.status === 'completed'
                ? 'bg-[var(--success-weak)] text-[var(--success)]'
                : 'bg-[var(--warning-weak)] text-[var(--warning)]'
          }`}
          title={progressText}
        >
          {isActive(diagnosis) && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current" />}
          {STATUS_LABEL[diagnosis.status] ?? diagnosis.status}
          {isActive(diagnosis) && progressText ? ` · ${progressText}` : ''}
        </span>
      )}
      {isActive(diagnosis) ? (
        <button
          className="inline-flex cursor-default items-center rounded-md border border-[var(--line-strong)] px-2 py-0.5 text-[12px] text-[var(--muted)]"
          disabled
        >
          诊断中…
        </button>
      ) : (
        <button
          className="inline-flex cursor-pointer items-center rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2 py-0.5 text-[12px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9] disabled:opacity-50"
          disabled={starting}
          onClick={start}
        >
          {starting ? '发起中…' : diagnosis ? '重新诊断' : '诊断'}
        </button>
      )}
      {diagnosis?.status === 'completed' && (
        <button
          className="inline-flex cursor-pointer items-center rounded-md border border-[var(--primary-line)] bg-[var(--primary-weak)] px-2 py-0.5 text-[12px] font-medium text-[var(--primary)] hover:opacity-90"
          onClick={() => setOpen(true)}
        >
          查看诊断结果
        </button>
      )}
      {diagnosis?.status === 'failed' && (
        <span className="max-w-[260px] truncate text-[11px] text-[var(--danger)]" title={diagnosis.error ?? ''}>
          {diagnosis.error ?? '诊断失败'}
        </span>
      )}
      {error && <span className="text-[11px] text-[var(--danger)]">{error}</span>}
      {diagnosis?.status === 'completed' && (staleDraft || staleVersion) && (
        <span
          className="rounded bg-[var(--warning-weak)] px-1.5 py-0.5 text-[11px] text-[var(--warning)]"
          title={`诊断时定义 hash=${(diagnosis.definition_hash ?? '').slice(0, 8)}，当前 hash=${(diagnosis.current_definition_hash ?? '').slice(0, 8)}`}
        >
          {staleDraft ? '草稿已更新' : '版本已更新'}
        </span>
      )}
      {diagnosis?.status === 'completed' && diagnosis.has_new_messages && (
        <span className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">有新消息</span>
      )}

      {open && diagnosis?.result && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-[rgba(15,23,42,.45)]" onClick={() => setOpen(false)}>
          <div
            className="flex max-h-[84vh] w-[min(860px,calc(100vw-3rem))] flex-col rounded-xl bg-[var(--surface)] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex flex-none items-center gap-2 border-b border-[var(--line)] px-5 py-3">
              <span className="text-[15px] font-semibold text-[var(--ink)]">会话诊断结果</span>
              <span className="text-[12px] text-[var(--muted)]">
                {diagnosis.agent_status === 'draft' ? '草稿问答' : `正式版本 ${diagnosis.agent_version ?? ''}`}
                {' · '}
                {diagnosis.turn_count ?? 0} 轮 · {diagnosis.model || '—'}
              </span>
              <button className="ml-auto cursor-pointer text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setOpen(false)}>
                ✕
              </button>
            </div>
            <div className="flex-1 overflow-y-auto px-5 py-4">
              <div className="rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 text-[13px] leading-relaxed text-[var(--ink-2)]">
                <div className="mb-1 text-[12px] font-semibold text-[var(--ink)]">
                  总体结论（问题 {diagnosis.result.overall?.issue_count ?? 0} 个，其中 error{' '}
                  {diagnosis.result.overall?.error_count ?? 0} 个）
                </div>
                {diagnosis.result.summary}
              </div>
              <div className="mt-3 flex flex-col gap-3">
                {(diagnosis.result.turns ?? []).map((t) => (
                  <div key={t.turn_index} className="rounded-lg border border-[var(--line)] p-3">
                    <div className="flex items-center gap-2">
                      <span className="text-[13px] font-semibold text-[var(--ink)]">第 {t.turn_index} 轮</span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                          t.verdict === 'issue'
                            ? 'bg-[#FEF2F2] text-[var(--danger)]'
                            : t.verdict === 'unknown'
                              ? 'bg-[var(--bg)] text-[var(--muted)]'
                              : 'bg-[var(--success-weak)] text-[var(--success)]'
                        }`}
                      >
                        {t.verdict === 'issue' ? '发现问题' : t.verdict === 'unknown' ? '无法判定' : '符合预期'}
                      </span>
                      {t.trace_id && <span className="mono ml-auto text-[11px] text-[var(--muted)]">{t.trace_id.slice(0, 8)}…</span>}
                    </div>
                    {t.user_message && (
                      <div className="mt-1 line-clamp-2 text-[12px] text-[var(--ink-2)]">提问：{t.user_message}</div>
                    )}
                    {t.issues.length === 0 ? (
                      <div className="mt-1 text-[12px] text-[var(--muted)]">未发现问题</div>
                    ) : (
                      <div className="mt-2 flex flex-col gap-2">
                        {t.issues.map((it, i) => (
                          <div key={`${it.type}-${i}`} className="rounded-md border border-[var(--line)] bg-[var(--bg)] p-2.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className={`rounded border px-1.5 py-0.5 text-[11px] font-medium ${SEV_CLS[it.severity] ?? SEV_CLS.info}`}>
                                {it.severity}
                              </span>
                              <span className="mono text-[11px] text-[var(--muted)]">{it.type}</span>
                              <span className="text-[13px] font-medium text-[var(--ink)]">{it.title}</span>
                            </div>
                            {it.detail && <div className="mt-1 text-[12px] leading-relaxed text-[var(--ink-2)]">{it.detail}</div>}
                            {it.suggestion && <div className="mt-1 text-[12px] text-[var(--ink-2)]">建议：{it.suggestion}</div>}
                            {it.evidence?.length > 0 && (
                              <div className="mono mt-1 break-all text-[11px] text-[var(--muted)]">
                                证据：{it.evidence.join('，')}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
            <div className="flex flex-none justify-end border-t border-[var(--line)] px-5 py-3">
              <button
                className="rounded-lg border border-[var(--line-strong)] px-3 py-1.5 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                onClick={() => setOpen(false)}
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
