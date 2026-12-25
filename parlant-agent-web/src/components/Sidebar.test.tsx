// AC-UI-03：左侧一级菜单文案与单行展示
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Sidebar from './Sidebar'
import { useApp } from '../store/app'
import { useAuth } from '../store/auth'
import type { AgentInfo } from '../api/types'

const mocks = vi.hoisted(() => ({ list: vi.fn() }))

vi.mock('../api/client', () => ({
  agentsApi: { list: mocks.list },
  authApi: { memberships: vi.fn().mockResolvedValue({ memberships: [] }) },
}))

const agent: AgentInfo = {
  agent_id: 'agent-a',
  name: '智能投顾-样板Agent',
  description: 'desc',
  published_version: '1.0.0',
  latest_version: '1.0.0',
  latest_status: 'published',
  loaded: true,
  updated_at: '2026-12-25T00:00:00',
  summary: { guidelines: 0, journeys: 0, states: 0, variables: 0, glossary: 0, canned_responses: 0, tools: 0 },
}

describe('Sidebar', () => {
  beforeEach(() => {
    mocks.list.mockReset().mockResolvedValue([agent])
    useApp.setState({ agents: [agent], agentsLoaded: true, currentAgent: agent })
    useAuth.setState({ token: 'dev', user: { user_id: 'dev-admin', user_name: 'dev-admin' } })
  })

  it('renders Agent构建 without space and keeps menu items single-line__AC_UI_03', async () => {
    render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    )
    const buildLink = await screen.findByRole('link', { name: 'Agent构建' })
    expect(buildLink).toBeInTheDocument()
    expect(buildLink).toHaveAttribute('href', '/build')
    expect(screen.queryByRole('link', { name: 'Agent 构建' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '追踪与观测' })).toBeInTheDocument()
    // 菜单项文本单行不换行（whitespace-nowrap + truncate）
    expect(buildLink.className).toContain('whitespace-nowrap')
  })
})
