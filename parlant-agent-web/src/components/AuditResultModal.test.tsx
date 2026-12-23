import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import AuditResultModal from './AuditResultModal'

describe('AuditResultModal', () => {
  it('renders issues sorted with summary and suggestions__AC_AUDIT_06', () => {
    render(
      <AuditResultModal
        open
        loading={false}
        onClose={vi.fn()}
        result={{
          ok: false,
          summary: { errors: 1, warnings: 1, infos: 0 },
          issues: [
            {
              code: 'GUIDELINE_EMPTY_CONDITION',
              severity: 'warning',
              entity_type: 'guideline',
              entity_id: 'gdl_1',
              path: 'guidelines.guidelines[0].condition',
              message: '指南条件为空',
              suggestion: '补充触发条件',
            },
            {
              code: 'GUIDELINE_UNKNOWN_TOOL',
              severity: 'error',
              entity_type: 'guideline',
              entity_id: 'gdl_1',
              path: 'guidelines.guidelines[0].tools',
              message: "引用了未定义的工具 'x'",
              suggestion: '在工具中定义该工具',
            },
          ],
        }}
      />,
    )
    expect(screen.getByText(/错误 1 · 警告 1 · 提示 0/)).toBeInTheDocument()
    const errorTitle = screen.getByText("引用了未定义的工具 'x'")
    const warningTitle = screen.getByText('指南条件为空')
    // 严重级排序：error 在 warning 之前
    expect(errorTitle.compareDocumentPosition(warningTitle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByText('GUIDELINE_UNKNOWN_TOOL')).toBeInTheDocument()
    expect(screen.getByText(/建议：在工具中定义该工具/)).toBeInTheDocument()
    expect(screen.getByText('guidelines.guidelines[0].tools')).toBeInTheDocument()
  })

  it('renders pass state when no issues__AC_AUDIT_06', () => {
    render(
      <AuditResultModal
        open
        loading={false}
        onClose={vi.fn()}
        result={{ ok: true, summary: { errors: 0, warnings: 0, infos: 0 }, issues: [] }}
      />,
    )
    expect(screen.getByText(/未发现配置问题/)).toBeInTheDocument()
  })
})
