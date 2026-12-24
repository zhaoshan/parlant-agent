import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ArtifactViewer from './ArtifactViewer'
import { resolveArtifactId } from '../utils/artifact'

const mocks = vi.hoisted(() => ({ artifact: vi.fn() }))

vi.mock('../api/client', () => ({
  tracesApi: { artifact: mocks.artifact },
}))

describe('ArtifactViewer', () => {
  beforeEach(() => mocks.artifact.mockReset())

  it('resolves artifact id from raw_ref or explicit id__AC_ART_06', () => {
    expect(resolveArtifactId('/api/traces/t1/artifacts/art_abc123', '')).toBe('art_abc123')
    expect(resolveArtifactId('', 'art_explicit')).toBe('art_explicit')
    expect(resolveArtifactId('/bad/path', '')).toBe('')
  })

  it('loads and displays original artifact JSON on click__AC_ART_06', async () => {
    mocks.artifact.mockResolvedValue({ status: 'ok', output: '完整原始结果' })
    render(
      <ArtifactViewer
        traceId="trace-1"
        rawRef="/api/traces/trace-1/artifacts/art_abc123"
        previewTruncated
      />,
    )
    expect(screen.getByText('原始结果已归档')).toBeInTheDocument()
    expect(screen.getByText(/当前 Output 为有界预览/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '查看原始结果' }))
    expect(await screen.findByRole('dialog', { name: '原始结果' })).toBeInTheDocument()
    expect(await screen.findByText(/"output": "完整原始结果"/)).toBeInTheDocument()
    expect(mocks.artifact).toHaveBeenCalledWith('trace-1', 'art_abc123')
    expect(screen.getByRole('button', { name: '下载 JSON' })).toBeEnabled()
  })

  it('shows error and retry when load fails__AC_ART_06', async () => {
    mocks.artifact.mockRejectedValueOnce(new Error('artifact 不存在')).mockResolvedValueOnce({ ok: true })
    render(<ArtifactViewer traceId="trace-1" artifactId="art_retry" />)
    fireEvent.click(screen.getByRole('button', { name: '查看原始结果' }))
    expect(await screen.findByText('artifact 不存在')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText(/"ok": true/)).toBeInTheDocument()
  })
})
