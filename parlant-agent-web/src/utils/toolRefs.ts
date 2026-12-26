/** 工具引用 canonical 形式：统一使用 ToolDef.id（无 id 时兼容回退 name）。
 *  定义层 guidelines.tools / journeys.tool_state / variables.tool / relationships 的
 *  source/target 均按此引用；UI 与 runtime resolve_tool 保持一致。
 */
import type { ToolDef } from '../api/agentDefinition'

export interface ToolRefOption {
  value: string
  label: string
}

export function toolRefOptions(tools: ToolDef[] | undefined): ToolRefOption[] {
  return (tools ?? [])
    .map((t) => {
      const id = (t.id || t.name || '').trim()
      const name = (t.name || t.id || '').trim()
      return id ? { value: id, label: name === id ? name : `${name} (${id})` } : null
    })
    .filter((o): o is ToolRefOption => Boolean(o))
}

export function toolRefLabel(ref: string, tools: ToolDef[] | undefined): string {
  if (!ref) return ''
  const found =
    (tools ?? []).find((t) => t.id === ref) ||
    (tools ?? []).find((t) => t.name === ref)
  return found?.name || found?.id || ref
}
