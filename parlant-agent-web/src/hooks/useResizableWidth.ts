/** 可拖动侧栏宽度 hook：拖动分隔线调整宽度、键盘方向键微调、双击恢复默认并持久化到 localStorage。 */
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'

const clampWidth = (value: number, min: number, max: number): number =>
  Math.min(max, Math.max(min, Math.round(value)))

export interface ResizableWidthOptions {
  defaultWidth?: number
  min?: number
  max?: number
}

export function useResizableWidth(key: string, options: ResizableWidthOptions = {}) {
  const { defaultWidth = 300, min = 220, max = 480 } = options
  const storageKey = `parlant_rail_width:${key}`
  const [width, setWidth] = useState<number>(() => {
    try {
      const raw = localStorage.getItem(storageKey)
      if (raw) {
        const parsed = Number(raw)
        if (Number.isFinite(parsed)) return clampWidth(parsed, min, max)
      }
    } catch {
      /* localStorage 不可用时使用默认宽度 */
    }
    return clampWidth(defaultWidth, min, max)
  })
  const [resizing, setResizing] = useState(false)
  const widthRef = useRef(width)
  const dragRef = useRef<{ move: (ev: globalThis.PointerEvent) => void; up: () => void } | null>(null)

  const stopDrag = useCallback(() => {
    const drag = dragRef.current
    if (!drag) return
    window.removeEventListener('pointermove', drag.move)
    window.removeEventListener('pointerup', drag.up)
    window.removeEventListener('pointercancel', drag.up)
    dragRef.current = null
    document.body.style.cursor = ''
    document.body.style.userSelect = ''
  }, [])

  useEffect(() => stopDrag, [stopDrag])

  const persist = useCallback(
    (next: number) => {
      try {
        localStorage.setItem(storageKey, String(next))
      } catch {
        /* 忽略持久化失败 */
      }
    },
    [storageKey],
  )

  const onPointerDown = useCallback(
    (e: PointerEvent<HTMLDivElement>) => {
      if (e.button !== 0) return
      e.preventDefault()
      stopDrag()
      const startX = e.clientX
      const startWidth = widthRef.current
      try {
        e.currentTarget.setPointerCapture(e.pointerId)
      } catch {
        /* 某些环境不支持 pointer capture */
      }
      const move = (ev: globalThis.PointerEvent) => {
        const next = clampWidth(startWidth + ev.clientX - startX, min, max)
        widthRef.current = next
        setWidth(next)
      }
      const up = () => {
        stopDrag()
        setResizing(false)
        persist(widthRef.current)
      }
      dragRef.current = { move, up }
      window.addEventListener('pointermove', move)
      window.addEventListener('pointerup', up)
      window.addEventListener('pointercancel', up)
      document.body.style.cursor = 'col-resize'
      document.body.style.userSelect = 'none'
      setResizing(true)
    },
    [max, min, persist, stopDrag],
  )

  const onKeyDown = useCallback(
    (e: KeyboardEvent<HTMLDivElement>) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return
      e.preventDefault()
      const step = e.shiftKey ? 48 : 16
      let next = widthRef.current
      if (e.key === 'ArrowLeft') next -= step
      else if (e.key === 'ArrowRight') next += step
      else if (e.key === 'Home') next = min
      else next = max
      const clamped = clampWidth(next, min, max)
      widthRef.current = clamped
      setWidth(clamped)
      persist(clamped)
    },
    [max, min, persist],
  )

  const onDoubleClick = useCallback(() => {
    const reset = clampWidth(defaultWidth, min, max)
    widthRef.current = reset
    setWidth(reset)
    try {
      localStorage.removeItem(storageKey)
    } catch {
      /* 忽略 */
    }
  }, [defaultWidth, max, min, storageKey])

  return { width, min, max, resizing, onPointerDown, onKeyDown, onDoubleClick }
}
