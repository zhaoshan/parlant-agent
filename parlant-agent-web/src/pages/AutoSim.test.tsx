// AC-SIM-09：自动仿真页面（脚本 CRUD/运行/轮询/历史对话/trace 链接/停止/错误态）
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import AutoSim from './AutoSim'
import { useApp } from '../store/app'
import type { AgentInfo, SimConfig, SimRun } from '../api/types'

const mocks = vi.hoisted(() => ({
  listConfigs: vi.fn(),
  getConfig: vi.fn(),
  createConfig: vi.fn(),
  updateConfig: vi.fn(),
  deleteConfig: vi.fn(),
  startRun: vi.fn(),
  listRuns: vi.fn(),
  getRun: vi.fn(),
  stopRun: vi.fn(),
}))

vi.mock('../api/client', () => ({
  simulationApi: {
    listConfigs: mocks.listConfigs,
    getConfig: mocks.getConfig,
    createConfig: mocks.createConfig,
    updateConfig: mocks.updateConfig,
    deleteConfig: mocks.deleteConfig,
    startRun: mocks.startRun,
    listRuns: mocks.listRuns,
    getRun: mocks.getRun,
    stopRun: mocks.stopRun,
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
  updated_at: '2026-12-24T00:00:00',
  summary: { guidelines: 1, journeys: 0, states: 0, variables: 0, glossary: 0, canned_responses: 0, tools: 0 },
}

const config: SimConfig = {
  id: 'simcfg_1',
  agent_id: 'agent-a',
  name: '苛刻投诉客户',
  description: '提前结清场景',
  customer_name: '王女士',
  customer_id: 'cust-1',
  persona: '苛刻、不愿意结清、倾向投诉',
  scenario: '收到提前结清提醒',
  goals: '拒绝结清并投诉',
  end_condition: '客服答应人工回电',
  opening_message: '我要投诉',
  variables: { isSensitive: true },
  mode: 'published',
  max_turns: 3,
  turn_timeout_seconds: 0,
  created_at: '2026-12-24T00:00:00',
  updated_at: '2026-12-24T00:00:00',
}

function makeRun(overrides: Partial<SimRun> = {}): SimRun {
  return {
    id: 'simrun_1',
    agent_id: 'agent-a',
    config_id: 'simcfg_1',
    config_name: '苛刻投诉客户',
    status: 'pending',
    stop_requested: false,
    session_id: 'sess-1',
    customer_id: 'cust-1',
    mode: 'published',
    turn_count: 0,
    max_turns: 3,
    turns: [],
    end_reason: null,
    error: null,
    progress: {},
    requested_by: 'u1',
    started_at: null,
    finished_at: null,
    created_at: '2026-12-24T10:00:00',
    updated_at: '2026-12-24T10:00:00',
    ...overrides,
  }
}

describe('AutoSim page', () => {
  beforeEach(() => {
    Object.values(mocks).forEach((m) => m.mockReset())
    useApp.setState({ agents: [agent], agentsLoaded: true, currentAgent: agent })
    mocks.listConfigs.mockResolvedValue({ configs: [config], count: 1 })
    mocks.listRuns.mockResolvedValue({ runs: [], count: 0 })
  })

  it('lists scripts/runs and creates a script with persona__AC_SIM_09', async () => {
    mocks.listRuns.mockResolvedValue({
      runs: [makeRun({ status: 'completed', turn_count: 2, end_reason: 'customer_end' })],
      count: 1,
    })
    const saved: SimConfig = { ...config, id: 'simcfg_2', name: '温和咨询客户', persona: '温和客户' }
    mocks.createConfig.mockResolvedValue(saved)

    render(
      <MemoryRouter>
        <AutoSim />
      </MemoryRouter>,
    )
    expect((await screen.findAllByText('苛刻投诉客户')).length).toBeGreaterThan(0)
    expect(screen.getAllByText('已完成').length).toBeGreaterThan(0)
    expect(screen.getByText('客户模拟器结束')).toBeInTheDocument()

    fireEvent.click(screen.getAllByRole('button', { name: /新建脚本/ })[0])
    fireEvent.change(screen.getByLabelText('脚本名称'), { target: { value: '温和咨询客户' } })
    fireEvent.change(screen.getByLabelText('客户调性 / 画像'), { target: { value: '温和客户' } })
    fireEvent.click(screen.getByRole('button', { name: '保存脚本' }))
    await waitFor(() =>
      expect(mocks.createConfig).toHaveBeenCalledWith(
        'agent-a',
        expect.objectContaining({ name: '温和咨询客户', persona: '温和客户', max_turns: 8 }),
      ),
    )
    expect((await screen.findAllByText('温和咨询客户')).length).toBeGreaterThan(0)
  })

  it('runs a simulation and renders transcript with trace link__AC_SIM_09', async () => {
    const started = makeRun({ status: 'running', started_at: '2026-12-24T10:00:01' })
    const completed = makeRun({
      status: 'completed',
      started_at: '2026-12-24T10:00:01',
      finished_at: '2026-12-24T10:00:05',
      turn_count: 1,
      end_reason: 'customer_end',
      turns: [
        {
          turn_index: 1,
          request_id: 'req-1',
          customer_message: '我要投诉你们乱收费',
          customer_reason: '继续施压',
          agent_message: '您好，已为您登记投诉',
          trace_id: 'trace-abc123',
          status: 'answered',
        },
      ],
    })
    mocks.startRun.mockResolvedValue({ run: started })
    mocks.getRun.mockResolvedValue({ run: completed, messages: [] })

    render(
      <MemoryRouter>
        <AutoSim />
      </MemoryRouter>,
    )
    await screen.findAllByText('苛刻投诉客户')
    fireEvent.click(screen.getByRole('button', { name: '运行仿真' }))
    await waitFor(() => expect(mocks.startRun).toHaveBeenCalledWith('agent-a', 'simcfg_1'))
    expect(await screen.findByText('我要投诉你们乱收费')).toBeInTheDocument()
    expect(screen.getByText('您好，已为您登记投诉')).toBeInTheDocument()
    expect(screen.getByText('模拟器理由：继续施压')).toBeInTheDocument()
    const link = screen.getByRole('link', { name: /查看链路/ })
    expect(link.getAttribute('href')).toContain('trace=trace-abc123')
    expect(link.getAttribute('href')).toContain('session=sess-1')
  })

  it('stops an active run__AC_SIM_09', async () => {
    const running = makeRun({ status: 'running', started_at: '2026-12-24T10:00:01' })
    const stopped = makeRun({ status: 'stopped', end_reason: 'stopped', stop_requested: true })
    mocks.startRun.mockResolvedValue({ run: running })
    mocks.getRun.mockResolvedValue({ run: running, messages: [] })
    mocks.stopRun.mockResolvedValue({ run: stopped })

    render(
      <MemoryRouter>
        <AutoSim />
      </MemoryRouter>,
    )
    await screen.findAllByText('苛刻投诉客户')
    fireEvent.click(screen.getByRole('button', { name: '运行仿真' }))
    const stopBtn = await screen.findByRole('button', { name: '停止仿真' })
    fireEvent.click(stopBtn)
    await waitFor(() => expect(mocks.stopRun).toHaveBeenCalledWith('agent-a', 'simrun_1'))
    expect((await screen.findAllByText('已停止')).length).toBeGreaterThan(0)
  })

  it('shows empty and error states__AC_SIM_09', async () => {
    mocks.listConfigs.mockResolvedValue({ configs: [], count: 0 })
    const { unmount } = render(
      <MemoryRouter>
        <AutoSim />
      </MemoryRouter>,
    )
    expect(await screen.findByText(/还没有自动仿真脚本/)).toBeInTheDocument()
    unmount()

    mocks.listConfigs.mockRejectedValue(new Error('后端不可用'))
    render(
      <MemoryRouter>
        <AutoSim />
      </MemoryRouter>,
    )
    expect(await screen.findByText('后端不可用')).toBeInTheDocument()
  })

  it('edits a script from the flat detail view__AC_SIM_09__AC_UI_02', async () => {
    const updated: SimConfig = { ...config, name: '苛刻投诉客户（已改）' }
    mocks.updateConfig.mockResolvedValue(updated)
    render(
      <MemoryRouter>
        <AutoSim />
      </MemoryRouter>,
    )
    await screen.findAllByText('苛刻投诉客户')
    fireEvent.click(screen.getByRole('button', { name: '编辑' }))
    expect(screen.getByLabelText('脚本名称')).toHaveValue('苛刻投诉客户')
    fireEvent.change(screen.getByLabelText('脚本名称'), { target: { value: '苛刻投诉客户（已改）' } })
    fireEvent.click(screen.getByRole('button', { name: '保存脚本' }))
    await waitFor(() =>
      expect(mocks.updateConfig).toHaveBeenCalledWith(
        'agent-a',
        'simcfg_1',
        expect.objectContaining({ name: '苛刻投诉客户（已改）' }),
      ),
    )
    expect((await screen.findAllByText('苛刻投诉客户（已改）')).length).toBeGreaterThan(0)
  })
})
