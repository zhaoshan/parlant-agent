/** 浅色侧栏：品牌=首页入口；当前 Agent 下拉切换；平铺导航（AgentStudio 单 Agent 工作台）。 */
import { useEffect, useRef, useState, type ComponentType } from 'react'
import { NavLink, useNavigate } from 'react-router-dom'
import { agentsApi } from '../api/client'
import { useApp } from '../store/app'
import { useAuth } from '../store/auth'
import { useTenant } from '../hooks/useTenant'
import { AutoIcon, BuildIcon, ChatIcon, DeployIcon, GearIcon, HeadsetIcon, MarketIcon, PulseIcon } from './Icons'

const NAV: { to: string; label: string; Icon: ComponentType<{ size?: number; className?: string }>; reserved?: boolean }[] = [
  { to: '/build', label: 'Agent 构建', Icon: BuildIcon },
  { to: '/skills', label: '技能市场', Icon: MarketIcon },
  { to: '/deploy', label: '渠道部署', Icon: DeployIcon },
  { to: '/simulate', label: '模拟对话', Icon: ChatIcon },
  { to: '/console', label: '人工坐席', Icon: HeadsetIcon },
  { to: '/auto-sim', label: '自动仿真', Icon: AutoIcon },
  { to: '/obs', label: '追踪与观测', Icon: PulseIcon },
  { to: '/settings', label: '设置', Icon: GearIcon },
]

import { agentInitial, agentLabel } from '../utils/agent'

export default function Sidebar() {
  const navigate = useNavigate()
  const { agents, currentAgent, setAgents, setAgentsLoaded, setCurrentAgent, sidebarCollapsed, setSidebarCollapsed } = useApp()
  const collapsed = sidebarCollapsed
  const user = useAuth((s) => s.user)
  const clearAuth = useAuth((s) => s.clearAuth)
  const { tenantName } = useTenant()
  const [menuOpen, setMenuOpen] = useState(false)
  const boxRef = useRef<HTMLDivElement>(null)

  // 加载 agent 列表；默认选第一个（已发布优先）
  useEffect(() => {
    agentsApi.list().then(setAgents).catch(() => {}).finally(() => setAgentsLoaded(true))
  }, [setAgents])

  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setMenuOpen(false)
    }
    document.addEventListener('click', onDoc)
    return () => document.removeEventListener('click', onDoc)
  }, [])

  return (
    <aside className={`fixed top-0 bottom-0 left-0 z-30 flex ${collapsed ? 'w-16' : 'w-56'} flex-col border-r border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)] transition-[width] duration-200`}>
      {/* 品牌：点击回首页 + 折叠/展开侧栏 */}
      <div className="flex items-center gap-1 border-b border-[var(--line)] px-3 py-3.5">
        <div
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5"
          onClick={() => navigate('/')}
        >
          <div className="grid h-9 w-9 flex-none place-items-center rounded-lg bg-[var(--primary)] text-sm font-bold text-white">
            P
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="truncate text-[14px] font-semibold text-[var(--ink)]">AgentStudio</div>
              <div className="truncate text-[12px] text-[var(--muted)]">Agent 工作台</div>
            </div>
          )}
        </div>
        {!collapsed && (
          <button
            className="grid h-7 w-7 flex-none cursor-pointer place-items-center rounded text-[14px] text-[var(--muted)] hover:bg-[#F1F5F9] hover:text-[var(--ink)]"
            title="收起侧边栏"
            aria-label="收起侧边栏"
            onClick={() => setSidebarCollapsed(true)}
          >
            «
          </button>
        )}
      </div>
      {collapsed && (
        <button
          className="mx-2 mt-2 grid h-8 cursor-pointer place-items-center rounded-md text-[14px] text-[var(--muted)] hover:bg-[#F1F5F9] hover:text-[var(--ink)]"
          title="展开侧边栏"
          aria-label="展开侧边栏"
          onClick={() => setSidebarCollapsed(false)}
        >
          »
        </button>
      )}

      {/* 当前 Agent：下拉切换（折叠态只显示头像，点击展开侧栏） */}
      {collapsed ? (
        <div className="relative mx-2 mb-1.5 mt-3 flex justify-center">
          <button
            className="grid h-9 w-9 cursor-pointer place-items-center rounded-lg border border-[var(--line)] bg-[var(--bg)] hover:bg-[#F1F5F9]"
            title={agentLabel(currentAgent)}
            aria-label={`当前 Agent：${agentLabel(currentAgent)}`}
            onClick={() => setSidebarCollapsed(false)}
          >
            <span className="grid h-7 w-7 place-items-center rounded-md bg-[var(--primary)] text-[12px] font-bold text-white">
              {agentInitial(currentAgent)}
            </span>
          </button>
        </div>
      ) : (
      <div className="relative mx-3 mb-1.5 mt-3">
        <div
          ref={boxRef}
          className="flex cursor-pointer items-center gap-2.5 rounded-lg border border-[var(--line)] bg-[var(--bg)] px-2.5 py-2 hover:bg-[#F1F5F9] hover:border-[var(--line-strong)]"
          onClick={(e) => {
            e.stopPropagation()
            setMenuOpen((v) => !v)
          }}
        >
          <span className="grid h-7 w-7 flex-none place-items-center rounded-md bg-[var(--primary)] text-[12px] font-bold text-white">
            {agentInitial(currentAgent)}
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-1 text-[13px] font-semibold text-[var(--ink)]">
              <span className="truncate">{agentLabel(currentAgent)}</span>
              <span className="text-[11px] text-[var(--muted)]">▾</span>
            </div>
            <div className="mono truncate text-[11px] text-[var(--muted)]">{currentAgent?.agent_id}</div>
          </div>
          {/* 下拉列表 */}
          {menuOpen && (
            <div className="absolute left-0 right-0 top-[calc(100%+6px)] z-50 overflow-hidden rounded-lg border border-[var(--line-strong)] bg-white shadow-[0_10px_30px_rgba(15,23,42,.14)]">
              <div className="px-3 pb-1 pt-2 text-[11px] font-semibold tracking-wider text-[var(--muted)]">
                切换 Agent
              </div>
              {agents.map((a) => (
                <div
                  key={a.agent_id}
                  className={`flex cursor-pointer items-center gap-2 px-3 py-2 hover:bg-[var(--bg)] ${
                    currentAgent?.agent_id === a.agent_id ? 'bg-[var(--primary-weak)]' : ''
                  }`}
                  onClick={(e) => {
                    e.stopPropagation()
                    setCurrentAgent(a)
                    setMenuOpen(false)
                  }}
                >
                  <span
                    className={`grid h-5.5 w-5.5 flex-none place-items-center rounded-md text-[11px] font-bold ${
                      currentAgent?.agent_id === a.agent_id ? 'bg-[var(--primary)] text-white' : 'bg-[var(--primary-weak)] text-[var(--primary)]'
                    }`}
                  >
                    {agentInitial(a)}
                  </span>
                  <div className="min-w-0">
                    <div className="truncate text-[13px] font-semibold text-[var(--ink)]">{agentLabel(a)}</div>
                    <div className="mono truncate text-[11px] text-[var(--muted)]">{a.agent_id}</div>
                  </div>
                  {currentAgent?.agent_id === a.agent_id && (
                    <span className="ml-auto text-[12px] text-[var(--primary)]">✓</span>
                  )}
                </div>
              ))}
              <div
                className="cursor-pointer border-t border-[var(--line)] px-3 py-2 text-[12px] text-[var(--primary)] hover:bg-[var(--primary-weak)]"
                onClick={() => {
                  setMenuOpen(false)
                  navigate('/')
                }}
              >
                ＋ 查看全部 / 创建 Agent
              </div>
            </div>
          )}
        </div>
      </div>

      )}

      {/* 导航 */}
      <nav className="flex-1 overflow-y-auto p-2">
        {NAV.map(({ to, label, Icon, reserved }) => (
          <NavLink
            key={to}
            to={to}
            title={collapsed ? label : undefined}
            aria-label={label}
            className={({ isActive }) =>
              collapsed
                ? `mx-auto mb-1 flex h-9 w-9 items-center justify-center rounded-md ${
                    isActive
                      ? 'bg-[var(--primary-weak)] font-medium text-[var(--primary)]'
                      : 'text-[var(--ink-2)] hover:bg-[#F1F5F9] hover:text-[var(--ink)]'
                  }`
                : `mb-0.5 flex items-center gap-2.5 rounded-md px-2.5 py-[7px] text-[14px] ${
                    isActive
                      ? 'bg-[var(--primary-weak)] font-medium text-[var(--primary)]'
                      : 'text-[var(--ink-2)] hover:bg-[#F1F5F9] hover:text-[var(--ink)]'
                  }`
            }
          >
            <Icon className="opacity-75" />
            {!collapsed && label}
            {!collapsed && reserved && (
              <span className="ml-auto rounded bg-[#F1F5F9] px-1 py-px text-[11px] font-medium text-[var(--muted)]">预留</span>
            )}
          </NavLink>
        ))}
      </nav>

      <div className="border-t border-[var(--line)] p-2.5">
        {!collapsed && (
          <div className="mb-1.5 flex items-center gap-2 px-1.5 text-[12px] text-[var(--muted)]">
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--success)]" />
            <span className="min-w-0 flex-1 truncate">server · v3.3.1</span>
          </div>
        )}
        {/* 退出登录：整宽按钮（此前只是状态行角落的小字，太隐蔽） */}
        <button
          className={`${
            collapsed
              ? 'mx-auto flex h-9 w-9 items-center justify-center'
              : 'flex w-full items-center gap-2 px-2.5 py-1.5'
          } cursor-pointer rounded-md border border-[var(--line-strong)] text-[13px] font-medium text-[var(--ink-2)] transition hover:border-[#FCA5A5] hover:bg-[#FEF2F2] hover:text-[#DC2626]`}
          onClick={() => {
            clearAuth()
            // 整页回 '/'：AuthBootstrap 重新分流（dev→直进 / gateway→跳 IAM hub 重新登录）
            window.location.href = '/'
          }}
          title={`退出登录（${tenantName}${user?.user_name ? ` · ${user.user_name}` : ''}）`}
          aria-label="退出登录"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
            <path d="M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9" />
          </svg>
          {!collapsed && (
            <>
              {/* 展示租户名称（user_name 在 IAM token 里常缺省、会回落成 ID）；用户名挪到 tooltip */}
              <span className="min-w-0 flex-1 truncate text-left">{tenantName}</span>
              <span>退出登录</span>
            </>
          )}
        </button>
      </div>
    </aside>
  )
}
