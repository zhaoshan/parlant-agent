/** 当前租户解析（共享 hook）：JWT membershipId 认领 memberships → tenant_name。
 *
 * 数据源 GET /api/auth/memberships（BFF 转发 IAM），按 token 做模块级缓存——
 * TenantMenu（首页右上）与 Sidebar（详情页左下退出按钮）共用一次拉取。
 * dev 模式（token='dev'，无 IAM）返回「本地开发」。
 */
import { useEffect, useState } from 'react'
import { authApi, type MembershipInfo } from '../api/client'
import { decodeJwtPayload, useAuth } from '../store/auth'

let cache: { token: string; list: MembershipInfo[] } | null = null
let inflight: { token: string; promise: Promise<MembershipInfo[]> } | null = null

function fetchMemberships(token: string): Promise<MembershipInfo[]> {
  if (cache?.token === token) return Promise.resolve(cache.list)
  if (inflight?.token === token) return inflight.promise
  const promise = authApi
    .memberships()
    .then((r) => {
      const list = r.memberships.filter((m) => !m.membership_status || m.membership_status === 'ACTIVE')
      cache = { token, list }
      return list
    })
    .catch(() => {
      inflight = null // 失败不留缓存，下次挂载重试
      return [] as MembershipInfo[]
    })
  inflight = { token, promise }
  return promise
}

export function useTenant() {
  const token = useAuth((s) => s.token)
  const isDev = token === 'dev'
  const claims = token && !isDev ? decodeJwtPayload<Record<string, unknown>>(token) : null
  const currentMid = String(claims?.membershipId ?? '')
  const [list, setList] = useState<MembershipInfo[]>(cache?.token === token ? cache.list : [])

  useEffect(() => {
    if (!token || isDev) return
    let alive = true
    fetchMemberships(token).then((l) => {
      if (alive) setList(l)
    })
    return () => {
      alive = false
    }
  }, [token, isDev])

  const current = list.find((m) => m.membership_id === currentMid) ?? list.find((m) => m.is_current)
  const tenantName = isDev
    ? '本地开发'
    : current?.tenant_name || String(claims?.tenantId ?? '') || '当前租户'

  return { isDev, list, current, currentMid, tenantName }
}
