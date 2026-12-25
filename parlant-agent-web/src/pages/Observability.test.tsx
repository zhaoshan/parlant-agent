// AC-UI-01：观测页会话记录按轮平铺 + 轮次窗口定位/折叠交互
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Observability from './Observability'
import { useApp } from '../store/app'
import type { AgentInfo, SessionLedgerRow, SessionMessage } from '../api/types'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  messages: vi.fn(),
  detail: vi.fn(),
  traceGet: vi.fn(),
  diagLatest: vi.fn(),
  diagStart: vi.fn(),
}))

vi.mock('../api/client', () => ({
  sessionsApi: {
    list: mocks.list,
    messages: mocks.messages,
    detail: mocks.detail,
  },
  tracesApi: {
    get: mocks.traceGet,
    artifacts: vi.fn(),
    artifact: vi.fn(),
    downloadArtifact: vi.fn(),
  },
  diagnosisApi: {
    latest: mocks.diagLatest,
    start: mocks.diagStart,
  },
}))

const agent: AgentInfo = {
  agent_id: 'agent-a',
  name: '智能问财',
  description: 'desc',
  published_version: '1.0.0',
  latest_version: '1.0.0',
  latest_status: 'published',
  loaded: true,
  updated_at: '2026-12-25T00:00:00',
  summary: { guidelines: 1, journeys: 0, states: 0, variables: 0, glossary: 0, canned_responses: 0, tools: 0 },
}

const ledger: SessionLedgerRow = {
  id: 1,
  user_id: 'cus_1',
  session_id: 'S1',
  agent_id: 'agent-a',
  agent_instance_id: 'agent-a',
  agent_version: '1.0.0',
  agent_status: 'published',
  title: '风险等级不匹配测试会话',
  status: 'active',
  source: 'auto_sim',
  ended_at: null,
  ended_reason: null,
  created_at: '2026-12-25T10:00:00',
  updated_at: '2026-12-25T10:01:00',
  last_message_at: '2026-12-25T10:01:00',
  valid: true,
  invalid_reason: null,
}

function msg(overrides: Partial<SessionMessage>): SessionMessage {
  return {
    id: 1,
    session_id: 'S1',
    request_id: 'req-1',
    message_id: 'm-1',
    role: 'customer',
    user_id: null,
    user_name: '张先生',
    agent_id: 'agent-a',
    agent_name: '智能投顾-样板Agent',
    content: '',
    content_type: 'text',
    trace_id: null,
    status: 'completed',
    event_offset: 0,
    created_at: '2026-12-25T10:00:00',
    updated_at: '2026-12-25T10:00:00',
    ...overrides,
  }
}

const messages: SessionMessage[] = [
  msg({ id: 1, request_id: 'req-1', message_id: 'm-1', role: 'customer', content: '问题一：我想买股票基金' }),
  msg({ id: 2, request_id: 'req-1', message_id: 'm-2', role: 'agent', content: '回答一：风险等级不匹配', agent_name: '智能投顾', trace_id: 'trace-1' }),
  msg({ id: 3, request_id: 'req-2', message_id: 'm-3', role: 'customer', content: '问题二：那买什么合适' }),
  msg({ id: 4, request_id: 'req-2', message_id: 'm-4', role: 'agent', content: '回答二：推荐平衡型产品', agent_name: '智能投顾', trace_id: 'trace-2' }),
]

describe('Observability conversation turn window', () => {
  beforeEach(() => {
    Object.values(mocks).forEach((m) => m.mockReset())
    useApp.setState({ agents: [agent], agentsLoaded: true, currentAgent: agent })
    mocks.list.mockResolvedValue({ sessions: [ledger], count: 1 })
    mocks.messages.mockResolvedValue({ session_id: 'S1', messages, count: messages.length })
    mocks.detail.mockResolvedValue({ session: {}, ledger })
    mocks.diagLatest.mockResolvedValue({ diagnosis: null })
  })

  it('shows turns flat, collapses/expands, and navigates rounds__AC_UI_01', async () => {
    render(
      <MemoryRouter initialEntries={['/obs']}>
        <Observability />
      </MemoryRouter>,
    )
    expect(await screen.findByText('回答一：风险等级不匹配')).toBeInTheDocument()
    expect(screen.getByText('回答二：推荐平衡型产品')).toBeInTheDocument()
    expect(screen.getByText('轮次窗口')).toBeInTheDocument()
    const prev = screen.getByRole('button', { name: '上一轮' })
    const next = screen.getByRole('button', { name: '下一轮' })
    expect(prev).toBeDisabled()
    expect(next).toBeEnabled()

    // 下一轮：窗口指示移动到第 2 / 2 轮
    fireEvent.click(next)
    expect(screen.getByRole('status')).toHaveTextContent(/第\s*2\s*\/\s*2\s*轮/)
    expect(prev).toBeEnabled()
    expect(next).toBeDisabled()

    // 单轮折叠只隐藏该轮消息
    fireEvent.click(screen.getByRole('button', { name: /第 1 轮/ }))
    expect(screen.queryByText('回答一：风险等级不匹配')).not.toBeInTheDocument()
    expect(screen.getByText('回答二：推荐平衡型产品')).toBeInTheDocument()

    // 全部收起 / 全部展开
    fireEvent.click(screen.getByRole('button', { name: '全部收起' }))
    expect(screen.queryByText('回答二：推荐平衡型产品')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '全部展开' }))
    expect(await screen.findByText('回答二：推荐平衡型产品')).toBeInTheDocument()
  })
})
