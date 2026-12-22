/** 全局状态：当前 Agent 上下文 + 当前用户（AgentStudio 单 Agent 工作台）。 */
import { create } from 'zustand'
import type { AgentInfo } from '../api/types'

export interface CurrentUser {
  user_id: string
  user_name: string
}

const SIDEBAR_COLLAPSED_KEY = 'parlant_sidebar_collapsed'
function loadSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1'
  } catch {
    return false
  }
}

const CURRENT_AGENT_KEY = 'parlant_current_agent_id'
/** 上次选中的 Agent id（刷新后恢复选择，避免回落到列表第一个）。 */
export function loadCurrentAgentId(): string | null {
  try {
    return localStorage.getItem(CURRENT_AGENT_KEY)
  } catch {
    return null
  }
}
function saveCurrentAgentId(agentId: string | null): void {
  try {
    if (agentId) localStorage.setItem(CURRENT_AGENT_KEY, agentId)
    else localStorage.removeItem(CURRENT_AGENT_KEY)
  } catch {
    /* ignore */
  }
}

interface AppState {
  agents: AgentInfo[]
  /** Agent 列表是否已拉取过（刷新后等待恢复 currentAgent 用，避免误跳首页） */
  agentsLoaded: boolean
  currentAgent: AgentInfo | null
  currentUser: CurrentUser
  /** 全局侧栏折叠为 icon rail（Sheet1） */
  sidebarCollapsed: boolean
  setAgents: (agents: AgentInfo[]) => void
  setAgentsLoaded: (v: boolean) => void
  setCurrentAgent: (agent: AgentInfo | null) => void
  setCurrentUser: (user: CurrentUser) => void
  setSidebarCollapsed: (v: boolean) => void
}

export const useApp = create<AppState>((set) => ({
  agents: [],
  agentsLoaded: false,
  // 默认演示用户；登录态确立后由 AuthBootstrap 从 auth.user 同步（doc11 形态 B）
  currentAgent: null,
  currentUser: { user_id: 'u-demo', user_name: '演示用户' },
  sidebarCollapsed: loadSidebarCollapsed(),
  setAgents: (agents) => {
    // 列表到达时**原子**确定当前 Agent（恢复记住的 → 已发布优先 → 列表第一个），
    // 避免 Sidebar 与 Build 等多个 effect 抢占竞态导致误跳首页
    let currentAgent = useApp.getState().currentAgent
    if (!currentAgent || !agents.some((a) => a.agent_id === currentAgent!.agent_id)) {
      const savedId = loadCurrentAgentId()
      currentAgent =
        (savedId ? agents.find((a) => a.agent_id === savedId) : undefined) ??
        agents.find((a) => a.loaded && a.published_version) ??
        agents[0] ??
        null
      saveCurrentAgentId(currentAgent?.agent_id ?? null)
    }
    set({ agents, agentsLoaded: true, currentAgent })
  },
  setAgentsLoaded: (agentsLoaded) => set({ agentsLoaded }),
  setCurrentAgent: (currentAgent) => {
    saveCurrentAgentId(currentAgent?.agent_id ?? null)
    set({ currentAgent })
  },
  setCurrentUser: (currentUser) => set({ currentUser }),
  setSidebarCollapsed: (v) => {
    try {
      localStorage.setItem(SIDEBAR_COLLAPSED_KEY, v ? '1' : '0')
    } catch {
      /* ignore */
    }
    set({ sidebarCollapsed: v })
  },
}))
