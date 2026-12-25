// AC-SKILLEXEC-12：技能详情页预检 / 试运行展示（规格 docs/specs/skill-invoke-execution.md）
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import Skills from './Skills'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  detail: vi.fn(),
  preflight: vi.fn(),
  test: vi.fn(),
  parsePreview: vi.fn(),
  updateContract: vi.fn(),
  update: vi.fn(),
}))

vi.mock('../api/client', () => ({
  skillsApi: {
    list: mocks.list,
    detail: mocks.detail,
    preflight: mocks.preflight,
    test: mocks.test,
    parsePreview: mocks.parsePreview,
    updateContract: mocks.updateContract,
    update: mocks.update,
    download: vi.fn(),
    remove: vi.fn(),
    create: vi.fn(),
    importZip: vi.fn(),
    file: vi.fn(),
  },
}))

const skill = {
  id: 'skl_1',
  name: 'eastmoney_financial_data',
  description: '测试技能',
  version: '1.0.0',
  category: '金融数据',
  tags: [],
  source: 'preset',
  is_preset: true,
  files: [{ path: 'SKILL.md', size: 10, content_type: 'text/markdown' }],
  file_count: 1,
  total_size: 10,
  status: 'active',
  created_at: '2026-12-22T00:00:00',
  updated_at: '2026-12-22T00:00:00',
}

describe('Skills detail preflight & test run', () => {
  beforeEach(() => {
    mocks.list.mockResolvedValue({ skills: [skill], count: 1 })
    mocks.detail.mockResolvedValue({ ...skill, skill_md: '# 文档' })
    mocks.preflight.mockResolvedValue({
      ok: false,
      errors: ['[SKILL_NO_ENTRY] 技能不含可执行脚本'],
      warnings: ['缺少环境变量：NEED_ENV_X（请配置到 server .env）'],
      entry: null,
      input_mode: 'argv',
      timeout_seconds: 30,
      scripts: [],
    })
    mocks.test.mockResolvedValue({
      status: 'ok',
      skill: skill.name,
      exit_code: 0,
      output: '试运行输出',
      truncated: false,
      output_empty: false,
      warnings: [],
    })
    mocks.parsePreview.mockResolvedValue({
      ok: true,
      parse_mode: 'generic',
      item_count: 1,
      rejected_count: 0,
      truncated: false,
      items: [{ title: '条目一', content_preview: '内容预览', url: 'https://ex.test/1' }],
    })
    mocks.updateContract.mockResolvedValue({
      ...skill,
      is_preset: false,
      output_contract: { format: 'json' },
    })
  })

  it('displays preflight and test run results__AC_SKILLEXEC_12', async () => {
    render(<Skills />)
    fireEvent.click(await screen.findByText('eastmoney_financial_data'))
    await screen.findByText('执行检查')

    fireEvent.click(screen.getByRole('button', { name: '预检' }))
    expect(await screen.findByText(/SKILL_NO_ENTRY/)).toBeInTheDocument()
    expect(screen.getByText(/缺少环境变量：NEED_ENV_X/)).toBeInTheDocument()
    expect(mocks.preflight).toHaveBeenCalledWith('skl_1')

    const input = screen.getByPlaceholderText(/试运行输入/)
    fireEvent.change(input, { target: { value: '中证医疗指数点位' } })
    fireEvent.click(screen.getByRole('button', { name: '试运行' }))
    expect(await screen.findByText('试运行输出')).toBeInTheDocument()
    expect(mocks.test).toHaveBeenCalledWith('skl_1', '中证医疗指数点位')
    expect(await screen.findByText('解析预览')).toBeInTheDocument()
    expect(screen.getByText('条目一')).toBeInTheDocument()
    expect(screen.getByText('内容预览')).toBeInTheDocument()
  })

  it('edits output contract for non-preset skill__AC_EVID_24', async () => {
    const editable = { ...skill, id: 'skl_2', name: 'custom_skill', is_preset: false, source: 'manual' }
    mocks.list.mockResolvedValueOnce({ skills: [editable], count: 1 })
    mocks.detail.mockResolvedValueOnce({ ...editable, skill_md: '# doc', output_contract: null })
    mocks.updateContract.mockResolvedValueOnce({ ...editable, output_contract: { format: 'json' } })
    render(<Skills />)
    fireEvent.click(await screen.findByText('custom_skill'))
    await screen.findByText('输出契约（output_contract）')
    fireEvent.click(screen.getByRole('button', { name: '编辑契约' }))
    const area = screen.getByPlaceholderText(/items_pointer/)
    fireEvent.change(area, { target: { value: '{"format":"json"}' } })
    fireEvent.click(screen.getByRole('button', { name: '保存契约' }))
    expect(mocks.updateContract).toHaveBeenCalledWith('skl_2', { format: 'json' })
  })

  it('shows llm plan for text-only skill__AC_SKILLEXEC_17', async () => {
    mocks.test.mockResolvedValueOnce({
      status: 'requires_llm',
      mode: 'llm',
      skill: skill.name,
      instructions: '# 流程\n1. 先分析\n2. 再输出结论',
      input: '测试',
      timeout_seconds: 60,
    })
    render(<Skills />)
    fireEvent.click(await screen.findByText('eastmoney_financial_data'))
    await screen.findByText('执行检查')
    const input = screen.getByPlaceholderText(/试运行输入/)
    fireEvent.change(input, { target: { value: '测试' } })
    fireEvent.click(screen.getByRole('button', { name: '试运行' }))
    expect(await screen.findByText(/文本型技能（LLM 模式）/)).toBeInTheDocument()
    expect(screen.getByText(/1\. 先分析/)).toBeInTheDocument()
  })

  it('edits evidence fusion setting for non-preset skill__AC_EVID_26', async () => {
    const editable = {
      ...skill,
      id: 'skl_3',
      name: 'custom_skill',
      is_preset: false,
      source: 'manual',
      evidence_fusion: false,
    }
    mocks.list.mockResolvedValueOnce({ skills: [editable], count: 1 })
    mocks.detail.mockResolvedValueOnce({ ...editable, skill_md: '# doc' })
    mocks.update.mockResolvedValueOnce({ ...editable, evidence_fusion: true })
    render(<Skills />)
    fireEvent.click(await screen.findByText('custom_skill'))
    await screen.findByText('执行检查')
    expect(screen.getByText('完整保留原始结果')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '编辑元数据' }))
    fireEvent.change(screen.getByLabelText('证据融合'), { target: { value: 'merge' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await vi.waitFor(() =>
      expect(mocks.update).toHaveBeenCalledWith(
        'skl_3',
        expect.objectContaining({ evidence_fusion: true }),
      ),
    )
  })

  it('shows system scope badge__AC_SCOPE_06', async () => {
    mocks.list.mockResolvedValueOnce({
      skills: [{ ...skill, scope: 'system' }, skill],
      count: 2,
    })
    render(<Skills />)
    expect(await screen.findByText('系统级')).toBeInTheDocument()
  })
})
