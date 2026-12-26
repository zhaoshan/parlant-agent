/** EventSource 断线重连接管：浏览器原生自动重连会复用初始 URL（旧 min_offset），
 *  跨 pod/断线后会重放旧 status/handoff。这里改为 onerror 主动 close 并用最新 offset 重建连接。 */

export interface SseConnection {
  /** 将已消费到的 offset 上报（通常 ev.offset + 1）；重连时从最新值续传 */
  updateOffset: (offset: number) => void
  close: () => void
}

export interface StartSseOptions {
  initialOffset: number
  urlForOffset: (offset: number) => string
  onMessage: (event: MessageEvent) => void
  reconnectDelayMs?: number
  EventSourceImpl?: typeof EventSource
}

export function startSseWithReconnect(opts: StartSseOptions): SseConnection {
  const EventSourceImpl = opts.EventSourceImpl ?? EventSource
  const delay = opts.reconnectDelayMs ?? 500
  let offset = opts.initialOffset
  let es: EventSource | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let closed = false

  const connect = (since: number) => {
    if (closed) return
    const current = new EventSourceImpl(opts.urlForOffset(since))
    es = current
    current.onmessage = (e) => opts.onMessage(e)
    current.onerror = () => {
      current.close()
      if (closed) return
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => {
        timer = null
        if (!closed) connect(offset)
      }, delay)
    }
  }

  connect(offset)
  return {
    updateOffset: (next: number) => {
      if (next > offset) offset = next
    },
    close: () => {
      closed = true
      if (timer) {
        clearTimeout(timer)
        timer = null
      }
      es?.close()
      es = null
    },
  }
}
