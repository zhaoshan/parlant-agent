/** 工具引用 canonical id 契约测试（docs/specs/runtime-multi-pod.md AC-MPOD-09）。 */
import { describe, expect, it } from 'vitest'
import type { ToolDef } from '../api/agentDefinition'
import { toolRefLabel, toolRefOptions } from './toolRefs'

describe('toolRefs canonical id', () => {
  it('uses tool id as option value and shows name label__AC_MPOD_09', () => {
    const tools: ToolDef[] = [
      { id: 'tool_abc', name: 'get_customer_profile', source: 'remote' },
      { id: 'tavily_search', name: 'tavily_search', source: 'builtin' },
    ]
    expect(toolRefOptions(tools)).toEqual([
      { value: 'tool_abc', label: 'get_customer_profile (tool_abc)' },
      { value: 'tavily_search', label: 'tavily_search' },
    ])
    expect(toolRefLabel('tool_abc', tools)).toBe('get_customer_profile')
    expect(toolRefLabel('tavily_search', tools)).toBe('tavily_search')
    // 旧定义仍按 name 引用时展示可读名称
    expect(toolRefLabel('get_customer_profile', tools)).toBe('get_customer_profile')
  })
})
