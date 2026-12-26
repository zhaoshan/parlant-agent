import { describe, expect, it, vi } from 'vitest'
import { startSseWithReconnect } from './sse'

// AC-MPOD-23: SSE 断线后用最新 offset 主动重建连接（不依赖 EventSource 原生自动重连旧 URL）
describe('startSseWithReconnect', () => {
  it('reconnects with latest offset after error__AC_MPOD_23', () => {
    vi.useFakeTimers()
    const instances: Array<{
      url: string
      closed: boolean
      onmessage: ((e: MessageEvent) => void) | null
      onerror: (() => void) | null
      close: () => void
    }> = []
    class FakeES {
      url: string
      closed = false
      onmessage: ((e: MessageEvent) => void) | null = null
      onerror: (() => void) | null = null
      constructor(url: string) {
        this.url = url
        instances.push(this as unknown as (typeof instances)[number])
      }
      close() {
        this.closed = true
      }
    }
    const conn = startSseWithReconnect({
      initialOffset: 3,
      urlForOffset: (o) => `/events?min_offset=${o}`,
      onMessage: () => {},
      EventSourceImpl: FakeES as unknown as typeof EventSource,
    })
    expect(instances.map((i) => i.url)).toEqual(['/events?min_offset=3'])
    conn.updateOffset(9)
    instances[0].onerror?.()
    expect(instances[0].closed).toBe(true)
    vi.advanceTimersByTime(500)
    expect(instances.map((i) => i.url)).toEqual([
      '/events?min_offset=3',
      '/events?min_offset=9',
    ])
    conn.close()
    expect(instances[1].closed).toBe(true)
    // close 后错误不再重连
    instances[1].onerror?.()
    vi.advanceTimersByTime(1000)
    expect(instances.length).toBe(2)
    vi.useRealTimers()
  })
})
