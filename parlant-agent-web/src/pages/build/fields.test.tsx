// AC-UI-05：复杂表单长说明收敛为标题右侧「?」提示浮层
import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { F, InfoTip } from './fields'

describe('build form InfoTip', () => {
  it('renders field tip as accessible question-mark tooltip instead of inline paragraph__AC_UI_05', () => {
    const tip = '该旅程状态命中/激活时自动触发绑定的非 global 检索器（global=true 每轮自动，无需绑定）'
    render(
      <F label="绑定检索器 Retrievers" tip={tip}>
        <div>control</div>
      </F>,
    )
    const trigger = screen.getByLabelText(tip)
    expect(trigger).toBeInTheDocument()
    fireEvent.mouseEnter(trigger)
    expect(trigger).toHaveAttribute('aria-describedby')
    const tooltip = screen.getByRole('tooltip')
    expect(tooltip).toHaveTextContent(tip)
    // portal 挂到 body，fixed 定位不受编辑面板 overflow 裁剪
    expect(tooltip.parentElement).toBe(document.body)
    expect(tooltip).toHaveStyle({ position: 'fixed' })
    fireEvent.mouseLeave(trigger)
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    expect(screen.getByText('绑定检索器 Retrievers')).toBeInTheDocument()
    expect(screen.getByText('control')).toBeInTheDocument()
  })

  it('supports standalone InfoTip for complex rows__AC_UI_05', () => {
    render(<InfoTip text="响应模式 / 超时分支 / 关键词 为 schema 字段" />)
    const trigger = screen.getByLabelText('响应模式 / 超时分支 / 关键词 为 schema 字段')
    expect(trigger).toBeInTheDocument()
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toHaveTextContent('响应模式 / 超时分支 / 关键词 为 schema 字段')
    fireEvent.blur(trigger)
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  })
})
