/** Agent 定义静态审计结果弹窗（Agent 构建页「配置审计」用）。 */
import type { AuditIssue, AuditResult } from '../api/client'

const SEV_LABEL: Record<AuditIssue['severity'], string> = { error: '错误', warning: '警告', info: '提示' }
const SEV_CLS: Record<AuditIssue['severity'], string> = {
  error: 'bg-[#FEF2F2] text-[var(--danger)] border-[#F3C2C2]',
  warning: 'bg-[var(--warning-weak)] text-[var(--warning)] border-[#E7C08B]',
  info: 'bg-[var(--bg)] text-[var(--ink-2)] border-[var(--line)]',
}

export default function AuditResultModal(props: {
  open: boolean
  loading: boolean
  result: AuditResult | null
  onClose: () => void
}) {
  const { open, loading, result, onClose } = props
  if (!open) return null
  const order: Record<string, number> = { error: 0, warning: 1, info: 2 }
  const issues = [...(result?.issues ?? [])].sort((a, b) => (order[a.severity] ?? 9) - (order[b.severity] ?? 9))
  return (
    <div className="fixed inset-0 z-60 grid place-items-center bg-[rgba(15,23,42,.45)]" onClick={onClose}>
      <div
        className="flex max-h-[82vh] w-[min(760px,calc(100vw-3rem))] flex-col rounded-xl bg-[var(--surface)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex flex-none items-center gap-2 border-b border-[var(--line)] px-5 py-3.5">
          <span className="text-[15px] font-semibold text-[var(--ink)]">配置审计</span>
          {result && !loading && (
            <span className="ml-1 text-[12px] text-[var(--muted)]">
              错误 {result.summary.errors} · 警告 {result.summary.warnings} · 提示 {result.summary.infos}
            </span>
          )}
          <button className="ml-auto cursor-pointer text-[var(--muted)] hover:text-[var(--ink)]" onClick={onClose}>✕</button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4">
          {loading && <div className="py-10 text-center text-[13px] text-[var(--muted)]">审计中…</div>}
          {!loading && result && issues.length === 0 && (
            <div className="rounded-lg border border-[#B7E4C7] bg-[var(--success-weak)] px-3.5 py-2.5 text-[13px] text-[var(--success)]">
              未发现配置问题（确定性规则检查通过）
            </div>
          )}
          {!loading && result && issues.length > 0 && (
            <div className="flex flex-col gap-2">
              {issues.map((it, i) => (
                <div key={`${it.code}-${it.path}-${i}`} className="rounded-lg border border-[var(--line)] bg-[var(--bg)] p-2.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={`rounded border px-1.5 py-0.5 text-[11px] font-medium ${SEV_CLS[it.severity]}`}>
                      {SEV_LABEL[it.severity] ?? it.severity}
                    </span>
                    <span className="mono text-[11px] text-[var(--muted)]">{it.code}</span>
                    <span className="truncate text-[13px] font-medium text-[var(--ink)]">{it.message}</span>
                  </div>
                  <div className="mono mt-1 truncate text-[11px] text-[var(--muted)]" title={it.path}>{it.path}</div>
                  {it.suggestion && <div className="mt-1 text-[12px] text-[var(--ink-2)]">建议：{it.suggestion}</div>}
                </div>
              ))}
            </div>
          )}
        </div>
        <div className="flex flex-none justify-end border-t border-[var(--line)] px-5 py-3">
          <button className="rounded-lg border border-[var(--line-strong)] px-3 py-1.5 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </div>
  )
}
