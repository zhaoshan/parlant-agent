// AC-UI-04：二级栏宽度支持拖动/键盘调整并持久化
import { beforeEach, describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import RailResizeHandle from './RailResizeHandle'
import { useResizableWidth } from '../hooks/useResizableWidth'

function Harness({ storageKey = 'test', defaultWidth = 300 }: { storageKey?: string; defaultWidth?: number }) {
  const rail = useResizableWidth(storageKey, { defaultWidth, min: 220, max: 480 })
  return (
    <div>
      <div data-testid="rail" style={{ width: rail.width }} />
      <RailResizeHandle {...rail} />
    </div>
  )
}

describe('RailResizeHandle', () => {
  beforeEach(() => localStorage.clear())

  it('drags to resize, clamps width, persists and resets__AC_UI_04', () => {
    render(<Harness />)
    const rail = screen.getByTestId('rail')
    const sep = screen.getByRole('separator', { name: '拖动调整侧栏宽度' })
    expect(rail).toHaveStyle({ width: '300px' })

    fireEvent.pointerDown(sep, { button: 0, clientX: 300 })
    fireEvent.pointerMove(window, { clientX: 360 })
    expect(rail).toHaveStyle({ width: '360px' })
    fireEvent.pointerUp(window)
    expect(localStorage.getItem('parlant_rail_width:test')).toBe('360')

    // 超界钳制在 [220, 480]
    fireEvent.pointerDown(sep, { button: 0, clientX: 360 })
    fireEvent.pointerMove(window, { clientX: 900 })
    expect(rail).toHaveStyle({ width: '480px' })
    fireEvent.pointerUp(window)

    // 键盘方向键微调
    fireEvent.keyDown(sep, { key: 'ArrowLeft' })
    expect(rail).toHaveStyle({ width: '464px' })
    expect(localStorage.getItem('parlant_rail_width:test')).toBe('464')

    // 双击恢复默认并清除持久化
    fireEvent.doubleClick(sep)
    expect(rail).toHaveStyle({ width: '300px' })
    expect(localStorage.getItem('parlant_rail_width:test')).toBeNull()
  })

  it('restores persisted width on mount__AC_UI_04', () => {
    localStorage.setItem('parlant_rail_width:obs', '420')
    render(<Harness storageKey="obs" />)
    expect(screen.getByTestId('rail')).toHaveStyle({ width: '420px' })
  })
})
