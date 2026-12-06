/** 租户菜单（首页右上角）：展示当前租户名 + 下拉切换租户 + 退出登录。
 *
 * - 数据源/当前租户认领：共享 hook useTenant（JWT membershipId → memberships → tenant_name）。
 * - 切换：POST /api/auth/switch-tenant 用目标 membership 重签新 token → 整页回 '/'
 *   （token 已持久化 localStorage，reload 后各页面按新租户作用域重取，避免残留旧租户状态）。
 * - dev 模式（token='dev'，无 IAM）：退化为静态「本地开发」标签，不可点。
 */
import { useEffect, useRef, useState } from 'react'
import { authApi } from '../api/client'
import type { MembershipInfo } from '../api/client'
import { useTenant } from '../hooks/useTenant'
import { useAuth, userFromToken } from '../store/auth'

export default function TenantMenu() {
  const { isDev, list, current, currentMid, tenantName } = useTenant()
  const [open, setOpen] = useState(false)
  const [switching, setSwitching] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const boxRef = useRef<HTMLDivElement>(null)

  // 点击菜单外部收起
  useEffect(() => {
    if (!open) return
    const onDoc = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [open])

  const doSwitch = async (m: MembershipInfo) => {
    if (switching || m.membership_id === (current?.membership_id ?? currentMid)) return
    setErr('')
    setSwitching(m.membership_id)
    try {
      const res = await authApi.switchTenant(m.membership_id)
      useAuth.getState().setAuth(res.access_token, userFromToken(res.access_token), res.refresh_token ?? null)
      window.location.assign('/') // 整页重进：新 token 生效，Agent 列表等按新租户重取
    } catch (e) {
      setErr(e instanceof Error ? e.message : '切换失败')
      setSwitching(null)
    }
  }

  return (
    <div ref={boxRef} className="relative">
      <button
        className="flex h-8 items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-2.5 text-[12.5px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9] disabled:cursor-default disabled:hover:bg-[var(--surface)]"
        disabled={isDev}
        onClick={() => setOpen((v) => !v)}
        title={isDev ? 'dev 模式无租户概念' : '切换租户'}
      >
        {/* 租户图标 */}
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M3 21h18M5 21V7l7-4 7 4v14M9 21v-4h6v4" />
        </svg>
        <span className="max-w-[160px] truncate">{tenantName}</span>
        {!isDev && (
          <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
            <path d="M6 9l6 6 6-6" />
          </svg>
        )}
      </button>

      {open && !isDev && (
        <div className="absolute right-0 top-[38px] z-30 w-[240px] rounded-lg border border-[var(--line)] bg-[var(--surface)] py-1.5 shadow-[0_8px_24px_rgba(15,23,42,.12)]">
          <div className="px-3 pb-1.5 pt-1 text-[10.5px] font-medium tracking-wide text-[var(--muted)]">切换租户</div>
          {list.length === 0 && <div className="px-3 py-2 text-[12px] text-[var(--muted)]">无可切换租户</div>}
          {list.map((m) => {
            const isCur = m.membership_id === (current?.membership_id ?? currentMid)
            return (
              <button
                key={m.membership_id}
                className={`flex w-full items-center gap-2 px-3 py-2 text-left text-[12.5px] hover:bg-[#F1F5F9] ${
                  isCur ? 'font-medium text-[var(--primary)]' : 'text-[var(--ink-2)]'
                }`}
                disabled={switching !== null}
                onClick={() => doSwitch(m)}
              >
                <span className="min-w-0 flex-1 truncate">{m.tenant_name || m.tenant_code || m.tenant_id}</span>
                {switching === m.membership_id ? (
                  <span className="text-[11px] text-[var(--muted)]">切换中…</span>
                ) : isCur ? (
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4">
                    <path d="M20 6L9 17l-5-5" />
                  </svg>
                ) : null}
              </button>
            )
          })}
          {err && <div className="px-3 py-1.5 text-[11.5px] text-[var(--danger,#DC2626)]">{err}</div>}
          {/* 退出登录：清本地凭证整页回 '/'，AuthBootstrap 重新分流（gateway→跳 IAM hub 重登） */}
          <div className="my-1 border-t border-[var(--line)]" />
          <button
            className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12.5px] text-[#DC2626] hover:bg-[#FEF2F2]"
            onClick={() => {
              useAuth.getState().clearAuth()
              window.location.href = '/'
            }}
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path d="M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9" />
            </svg>
            退出登录
          </button>
        </div>
      )}
    </div>
  )
}
