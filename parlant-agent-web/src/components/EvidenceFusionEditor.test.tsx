import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import EvidenceFusionEditor from './EvidenceFusionEditor'

describe('EvidenceFusionEditor', () => {
  it('shows current/default values with Chinese labels and collapsible sections__AC_EVID_25', () => {
    const onChange = vi.fn()
    render(<EvidenceFusionEditor value={{ top_k: 8 }} onChange={onChange} />)
    // 默认仅「功能开关」展开；其余收起
    expect(screen.getByLabelText(/启用向量相关性打分\(use_embedding\)/)).toHaveValue('true')
    expect(screen.queryByLabelText(/最大保留条数\(top_k\)/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /阈值与数量/ }))
    expect(screen.getByLabelText(/最大保留条数\(top_k\)/)).toHaveValue(8)
    expect(screen.getByLabelText(/检索项最大字符数\(max_item_chars\)/)).toHaveValue(600)
    expect(screen.getByRole('tooltip', { name: '最终注入 LLM 的证据条数上限（1~20）' })).toBeInTheDocument()
    expect(screen.queryByText(/继承（不覆盖）/)).not.toBeInTheDocument()
    expect(screen.getByText('功能开关')).toBeInTheDocument()
    expect(screen.getByText('阈值与数量')).toBeInTheDocument()
    expect(screen.getByText('LLM 判定限制')).toBeInTheDocument()
    expect(screen.getByText('相关性权重配置(weights)')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/最低保留分数\(min_final_score\)/), { target: { value: '0.5' } })
    expect(onChange).toHaveBeenLastCalledWith({ top_k: 8, min_final_score: 0.5 })
  })

  it('selects enable/disable and resets to defaults__AC_EVID_25', () => {
    const onChange = vi.fn()
    render(<EvidenceFusionEditor value={{ use_llm_judge: true, top_k: 4 }} onChange={onChange} />)
    fireEvent.change(screen.getByLabelText(/启用 LLM 冲突判定\(use_llm_judge\)/), { target: { value: 'false' } })
    expect(onChange).toHaveBeenLastCalledWith({ use_llm_judge: false, top_k: 4 })
    fireEvent.click(screen.getByRole('button', { name: '恢复默认配置' }))
    expect(onChange).toHaveBeenLastCalledWith({})
  })

  it('auto-computes delta and warns when weights exceed 1__AC_EVID_25', () => {
    const onChange = vi.fn()
    const { rerender } = render(<EvidenceFusionEditor value={{}} onChange={onChange} />)
    fireEvent.click(screen.getByRole('button', { name: /相关性权重配置/ }))
    fireEvent.change(screen.getByLabelText('来源分数权重(alpha)'), { target: { value: '0.5' } })
    expect(onChange).toHaveBeenLastCalledWith({ weights: { alpha: 0.5, beta: 0.5, gamma: 0.1, delta: -0.1 } })
    rerender(
      <EvidenceFusionEditor
        value={{ weights: { alpha: 0.5, beta: 0.5, gamma: 0.1, delta: -0.1 } }}
        onChange={onChange}
      />,
    )
    expect(screen.getByText(/之和超过 1/)).toBeInTheDocument()
  })
})
