/** 二级栏宽度拖动手柄：贴在栏右侧分割线上（不占布局宽度），可拖动 / 键盘微调 / 双击恢复默认。 */
import type { KeyboardEvent, PointerEvent } from 'react'

export interface RailResizeHandleProps {
  width: number
  min: number
  max: number
  resizing: boolean
  onPointerDown: (e: PointerEvent<HTMLDivElement>) => void
  onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => void
  onDoubleClick: () => void
  label?: string
}

export default function RailResizeHandle({
  width,
  min,
  max,
  resizing,
  onPointerDown,
  onKeyDown,
  onDoubleClick,
  label = '拖动调整侧栏宽度',
}: RailResizeHandleProps) {
  return (
    <div className="relative z-20 w-0 flex-none">
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={label}
        aria-valuenow={width}
        aria-valuemin={min}
        aria-valuemax={max}
        tabIndex={0}
        title="拖动调整宽度（双击恢复默认，方向键微调）"
        onPointerDown={onPointerDown}
        onKeyDown={onKeyDown}
        onDoubleClick={onDoubleClick}
        className="group absolute top-0 bottom-0 left-[-4px] w-[8px] cursor-col-resize touch-none select-none outline-none"
      >
        <span
          className={`pointer-events-none absolute inset-y-0 left-1/2 w-[2px] -translate-x-1/2 rounded-full transition-colors ${
            resizing
              ? 'bg-[var(--primary)]'
              : 'bg-transparent group-hover:bg-[var(--primary-line)] group-focus-visible:bg-[var(--primary)]'
          }`}
        />
      </div>
    </div>
  )
}
