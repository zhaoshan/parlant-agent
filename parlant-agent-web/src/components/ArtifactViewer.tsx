/** 链路观测原始结果 artifact 查看/下载（观测页节点详情内使用）。
 *  Langfuse span 只保留预览；完整 tool/retriever 原始结果存 artifact，经 raw_ref 按需加载。 */
import { useState } from 'react'
import { tracesApi } from '../api/client'
import { resolveArtifactId } from '../utils/artifact'

export interface ArtifactViewerProps {
  traceId: string
  rawRef?: string | null
  artifactId?: string | null
  previewTruncated?: boolean
}

const MAX_PREVIEW_CHARS = 200_000

export default function ArtifactViewer(props: ArtifactViewerProps) {
  const { traceId, rawRef, artifactId, previewTruncated } = props
  const id = resolveArtifactId(rawRef, artifactId)
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [data, setData] = useState<unknown>(null)
  const [loaded, setLoaded] = useState(false)

  if (!traceId || !id) return null

  const load = async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await tracesApi.artifact(traceId, id)
      setData(res)
      setLoaded(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载原始结果失败')
    } finally {
      setLoading(false)
    }
  }

  const openModal = () => {
    setOpen(true)
    if (!loaded && !loading) void load()
  }

  const download = () => {
    if (!loaded) return
    const text = JSON.stringify(data, null, 2)
    const blob = new Blob([text], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `artifact-${id}.json`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  }

  const fullText = loaded ? JSON.stringify(data, null, 2) : ''
  const previewText =
    fullText.length > MAX_PREVIEW_CHARS
      ? `${fullText.slice(0, MAX_PREVIEW_CHARS)}\n…(仅展示前 ${MAX_PREVIEW_CHARS} 字符，下载获取完整原文)`
      : fullText

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--primary-line)] bg-[var(--primary-weak)] px-3.5 py-2.5 text-[13px]">
      <span className="font-medium text-[var(--primary)]">原始结果已归档</span>
      {previewTruncated && (
        <span className="rounded bg-white px-1.5 py-0.5 text-[11px] text-[var(--ink-2)]">
          当前 Output 为有界预览（已截断）
        </span>
      )}
      <span className="mono text-[11px] text-[var(--muted)]">{id}</span>
      <button
        className="ml-auto inline-flex h-7 cursor-pointer items-center rounded-md border border-[var(--primary-line)] bg-white px-2.5 text-[12px] font-medium text-[var(--primary)] hover:opacity-90"
        onClick={openModal}
      >
        查看原始结果
      </button>

      {open && (
        <div
          className="fixed inset-0 z-50 grid place-items-center bg-[rgba(15,23,42,.45)]"
          onClick={() => setOpen(false)}
        >
          <div
            role="dialog"
            aria-label="原始结果"
            className="flex max-h-[86vh] w-[min(920px,calc(100vw-3rem))] flex-col rounded-xl bg-[var(--surface)] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex flex-none items-center gap-2 border-b border-[var(--line)] px-5 py-3">
              <span className="text-[15px] font-semibold text-[var(--ink)]">原始结果（artifact）</span>
              <span className="mono truncate text-[11px] text-[var(--muted)]">{id}</span>
              <button
                className="ml-auto cursor-pointer text-[var(--muted)] hover:text-[var(--ink)]"
                aria-label="关闭"
                onClick={() => setOpen(false)}
              >
                ✕
              </button>
            </div>
            <div className="min-h-[120px] flex-1 overflow-y-auto px-5 py-4">
              {loading && <div className="py-8 text-center text-[13px] text-[var(--muted)]">加载中…</div>}
              {error && (
                <div className="rounded-md border border-[#FECACA] bg-[#FEF2F2] px-3 py-2 text-[13px] text-[#b91c1c]">
                  {error}
                  <button className="ml-2 cursor-pointer underline" onClick={() => void load()}>
                    重试
                  </button>
                </div>
              )}
              {loaded && (
                <>
                  {fullText.length > MAX_PREVIEW_CHARS && (
                    <div className="mb-2 text-[12px] text-[var(--warning)]">
                      内容较长，仅展示前 {MAX_PREVIEW_CHARS} 字符；下载可获取完整原文（{fullText.length} 字符）
                    </div>
                  )}
                  <pre className="mono whitespace-pre-wrap break-all rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 text-[12px] leading-relaxed text-[var(--ink-2)]">
                    {previewText}
                  </pre>
                </>
              )}
            </div>
            <div className="flex flex-none items-center justify-end gap-2 border-t border-[var(--line)] px-5 py-3">
              <button
                className="inline-flex h-8 cursor-pointer items-center rounded-md border border-[var(--line-strong)] bg-white px-3 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9] disabled:opacity-45"
                disabled={!loaded || loading}
                onClick={download}
              >
                下载 JSON
              </button>
              <button
                className="inline-flex h-8 cursor-pointer items-center rounded-md border border-[var(--line-strong)] bg-white px-3 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                onClick={() => setOpen(false)}
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
