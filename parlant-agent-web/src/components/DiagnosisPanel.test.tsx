import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import DiagnosisPanel from './DiagnosisPanel'

const mocks = vi.hoisted(() => ({ latest: vi.fn(), start: vi.fn() }))

vi.mock('../api/client', () => ({
  diagnosisApi: { latest: mocks.latest, start: mocks.start },
}))

const completed = {
  id: 'diag_1',
  session_id: 's1',
  agent_id: 'agent-f7c97e',
  agent_version: 'draft',
  agent_status: 'draft',
  definition_hash: 'aaaa1111bbbb2222',
  current_definition_hash: 'aaaa1111bbbb2222',
  turn_count: 1,
  message_count: 2,
  status: 'completed',
  model: 'diag-model',
  is_draft: true,
  is_current_version: true,
  has_new_messages: false,
  result: {
    summary: '第 1 轮工具空结果但回复给出了数值',
    overall: { verdict: 'issue', issue_count: 1, error_count: 1 },
    turns: [
      {
        turn_index: 1,
        verdict: 'issue',
        user_message: '中证医疗指数现在多少点',
        issues: [
          {
            type: 'LLM_HALLUCINATION',
            severity: 'error',
            title: '编造了未在证据中的点位',
            detail: '工具返回空结果但回复给出具体数字',
            evidence: ['span:span-tool'],
            suggestion: '无工具数据时如实说明',
          },
        ],
      },
    ],
  },
}

describe('DiagnosisPanel', () => {
  beforeEach(() => {
    mocks.latest.mockReset()
    mocks.start.mockReset()
  })

  it('starts diagnosis polls status and opens result__AC_DIAG_09', async () => {
    mocks.latest.mockResolvedValueOnce({ diagnosis: null })
    mocks.start.mockResolvedValue({
      diagnosis: {
        id: 'diag_1',
        session_id: 's1',
        agent_id: 'agent-f7c97e',
        status: 'running',
        progress: { stage: 'collecting', turn: 0, total_turns: 1 },
      },
      reused: false,
    })
    render(<DiagnosisPanel sessionId="s1" pollMs={5} />)
    const startBtn = await screen.findByRole('button', { name: '诊断' })
    mocks.latest.mockResolvedValue({ diagnosis: completed })
    fireEvent.click(startBtn)
    expect(await screen.findByText(/诊断完成/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '查看诊断结果' }))
    expect(screen.getByText('会话诊断结果')).toBeInTheDocument()
    expect(screen.getByText(/工具返回空结果但回复给出具体数字/)).toBeInTheDocument()
    expect(screen.getByText('LLM_HALLUCINATION')).toBeInTheDocument()
    expect(screen.getByText(/证据：span:span-tool/)).toBeInTheDocument()
    expect(screen.getByText(/建议：无工具数据时如实说明/)).toBeInTheDocument()
  })

  it('shows stale badges and failed error__AC_DIAG_09', async () => {
    mocks.latest.mockResolvedValue({
      diagnosis: {
        ...completed,
        is_current_version: false,
        has_new_messages: true,
        current_message_count: 4,
      },
    })
    const { unmount } = render(<DiagnosisPanel sessionId="s1" pollMs={5} />)
    expect(await screen.findByText('草稿已更新')).toBeInTheDocument()
    expect(screen.getByText('有新消息')).toBeInTheDocument()
    unmount()

    mocks.latest.mockResolvedValue({
      diagnosis: {
        id: 'diag_2',
        session_id: 's1',
        agent_id: 'a1',
        status: 'failed',
        error: 'DiagnosisError: 未配置诊断模型',
      },
    })
    render(<DiagnosisPanel sessionId="s2" pollMs={5} />)
    expect(await screen.findByText(/诊断失败/)).toBeInTheDocument()
    expect(screen.getByText(/未配置诊断模型/)).toBeInTheDocument()
  })
})
