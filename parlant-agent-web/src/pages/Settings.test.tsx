import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Settings from './Settings'
import { useApp } from '../store/app'
import type { AgentInfo } from '../api/types'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  detail: vi.fn(),
  create: vi.fn(),
  deleteAgent: vi.fn(),
  settingsGet: vi.fn(),
}))

vi.mock('../api/client', () => ({
  agentsApi: {
    list: mocks.list,
    detail: mocks.detail,
    create: mocks.create,
    deleteAgent: mocks.deleteAgent,
  },
  settingsApi: { get: mocks.settingsGet },
}))

const agent: AgentInfo = {
  agent_id: 'agent-f7c97e',
  name: '智能问财',
  description: 'desc',
  published_version: '1.0.1',
  latest_version: 'draft',
  latest_status: 'draft',
  updated_at: '2026-12-24T00:00:00',
  summary: { guidelines: 1, journeys: 0, states: 0, variables: 0, glossary: 0, canned_responses: 0, tools: 0 },
  loaded: true,
}

describe('Settings tabs', () => {
  beforeEach(() => {
    mocks.list.mockReset().mockResolvedValue([agent])
    mocks.detail.mockReset().mockResolvedValue({
      agent_id: agent.agent_id,
      version: 'draft',
      status: 'draft',
      loaded: true,
      summary: agent.summary,
      definition: { agent: { id: agent.agent_id, name: '智能问财' }, evidence_fusion: { top_k: 8 } },
    })
    mocks.create.mockReset().mockResolvedValue({})
    mocks.deleteAgent.mockReset()
    mocks.settingsGet.mockReset().mockResolvedValue({
      runtime: { service: 'parlant-agent-runtime', parlant_version: '3.3.1', main_llm_model: 'm', embedding_model: 'e' },
      runtime_unreachable: false,
      langfuse: { configured: true, base_url: 'https://lf.example' },
    })
    useApp.setState({ agents: [agent], agentsLoaded: true, currentAgent: agent })
  })

  it('defaults to Agent tab with collapsed sections; platform tab shows runtime__AC_EVID_25', async () => {
    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>,
    )
    expect(await screen.findByRole('tab', { name: 'Agent 配置' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: '平台配置' })).toBeInTheDocument()
    expect(await screen.findByText('检索结果融合配置')).toBeInTheDocument()
    expect(screen.getByText(/联网搜索\(tavily_search\)/)).toBeInTheDocument()
    expect(screen.queryByText(/平台配置 · 证据融合/)).not.toBeInTheDocument()
    // 阈值与数量默认收起，展开后编辑 top_k 并保存草稿
    expect(screen.queryByLabelText(/最大保留条数\(top_k\)/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /阈值与数量/ }))
    const topk = await screen.findByLabelText(/最大保留条数\(top_k\)/)
    expect(topk).toHaveValue(8)
    fireEvent.change(topk, { target: { value: '10' } })
    fireEvent.click(screen.getByRole('button', { name: '保存到 Agent 草稿' }))
    await vi.waitFor(() => expect(mocks.create).toHaveBeenCalled())
    const saved = mocks.create.mock.calls[0][0] as { evidence_fusion?: Record<string, unknown> }
    expect(saved.evidence_fusion).toEqual({ top_k: 10 })
    expect(await screen.findByText(/已保存到 Agent 草稿/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: '平台配置' }))
    expect(await screen.findByText('运行时')).toBeInTheDocument()
    expect(screen.getByText('可观测（langfuse）')).toBeInTheDocument()
  })
})
