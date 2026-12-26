/** 简单实体表格模块：变量 / 术语表 / 预设话术 / 工具 / 检索器 —— 表格 + 行内编辑面板。 */
import { useEffect, useState, type ReactNode } from 'react'
import type { BuiltinToolInfo, CannedResponseDef, GlossaryTermDef, RetrieverDef, ToolDef, VariableDef } from '../../api/agentDefinition'
import { toolsApi } from '../../api/client'
import { useBuild } from '../../store/build'
import { ChipsInput, F, Select, Switch, TextInput } from './fields'
import { toolRefLabel, toolRefOptions, type ToolRefOption } from '../../utils/toolRefs'

type Row = { id: string }
interface Col<T extends Row> {
  key: string
  header: string
  render: (r: T) => ReactNode
}

/** 变量「工具关联」下拉：定义内声明的工具 + 无 + 其它（内置/自定义，转手输）。 */
const CUSTOM_TOOL = '__custom__'

function VariableToolField({ value, onChange, tools }: { value: string; onChange: (v: string | undefined) => void; tools: ToolRefOption[] }) {
  const known = tools.some((t) => t.value === value)
  const [custom, setCustom] = useState(() => Boolean(value && !known))
  const isCustom = custom || (Boolean(value) && !known)
  return (
    <div className="flex flex-col gap-1.5">
      <Select
        value={isCustom ? CUSTOM_TOOL : value || ''}
        onChange={(v) => {
          if (v === CUSTOM_TOOL) { setCustom(true); return }
          setCustom(false)
          onChange(v || undefined)
        }}
        options={[
          { value: '', label: '（无，仅默认值）' },
          ...tools,
          { value: CUSTOM_TOOL, label: '其它（内置/自定义）…' },
        ]}
      />
      {isCustom && (
        <TextInput mono value={value ?? ''} onChange={(x) => onChange(x || undefined)} placeholder="如 tavily_search（内置数据工具）" />
      )}
    </div>
  )
}

function TableView<T extends Row>(props: {
  title: string
  addLabel: string
  cols: Col<T>[]
  rows: T[]
  onAdd: () => void
  onDelete: (id: string) => void
  renderEditor: (r: T) => ReactNode
  selectedId: string | null
  onSelect: (id: string | null) => void
  genId: (prefix: string) => string
  prefix: string
}) {
  const cur = props.rows.find((r) => r.id === props.selectedId) ?? null
  return (
    <div className="flex min-h-0 flex-1">
      <div className="flex min-w-0 flex-1 flex-col border-r border-[var(--line)] bg-[var(--surface)]">
        <div className="flex items-center gap-2 border-b border-[var(--line)] px-3 py-2.5">
          <span className="text-[13px] font-semibold">{props.title}</span>
          <span className="mono text-[12px] text-[var(--muted)]">{props.rows.length}</span>
          <button className="ml-auto inline-flex h-8 cursor-pointer items-center rounded-md bg-[var(--primary)] px-2.5 text-[12px] font-medium text-white" onClick={props.onAdd}>
            ＋ {props.addLabel}
          </button>
        </div>
        <div className="flex-1 overflow-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-[var(--line)] bg-[#FBFCFD]">
                {props.cols.map((c) => (
                  <th key={c.key} className="whitespace-nowrap px-3.5 py-2 text-[12px] font-medium text-[var(--muted)]">{c.header}</th>
                ))}
                <th className="w-10" />
              </tr>
            </thead>
            <tbody>
              {props.rows.map((r) => (
                <tr key={r.id} className={`cursor-pointer border-b border-[var(--line)] hover:bg-[#FAFBFF] ${r.id === props.selectedId ? 'bg-[var(--primary-weak)]' : ''}`} onClick={() => props.onSelect(r.id)}>
                  {props.cols.map((c) => (
                    <td key={c.key} className="px-3.5 py-2.5 text-[13px] text-[var(--ink-2)]">{c.render(r)}</td>
                  ))}
                  <td className="px-2 text-right">
                    <button className="cursor-pointer text-[13px] text-[var(--muted)] hover:text-[var(--danger)]" onClick={(e) => { e.stopPropagation(); props.onDelete(r.id) }}>✕</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!props.rows.length && <div className="px-6 py-14 text-center text-[13px] text-[var(--muted)]">暂无数据</div>}
        </div>
      </div>
      <div className="w-[400px] flex-none overflow-y-auto bg-[var(--surface)]">
        {cur ? (
          <div className="p-5">
            <div className="mb-4 flex items-center gap-2">
              <span className="text-[14px] font-semibold">编辑{props.title}</span>
              <span className="mono text-[11px] text-[var(--muted)]">{cur.id}</span>
            </div>
            {props.renderEditor(cur)}
          </div>
        ) : (
          <div className="px-6 py-20 text-center text-[13px] text-[var(--muted)]">选择左侧一行进行编辑</div>
        )}
      </div>
    </div>
  )
}

const gid = (p: string) => `${p}_${Math.random().toString(36).slice(2, 8)}`
/** 查重重抽：生成 id 若与现有行冲突则重抽（Math.random 不保证唯一，撞号会导致引擎静默覆盖） */
const uniqueGid = (p: string, existing: Iterable<string>) => {
  const taken = new Set(existing)
  let id = gid(p)
  while (taken.has(id)) id = gid(p)
  return id
}

/* ---------------- 变量 ---------------- */
export function Variables() {
  const { definition, update, selectedId, setSelected } = useBuild()
  const rows = definition?.variables?.variables ?? []
  const setRows = (fn: (arr: VariableDef[]) => VariableDef[]) => update((d) => (d.variables!.variables = fn(d.variables!.variables ?? [])))
  return (
    <TableView<VariableDef>
      title="变量"
      addLabel="新建变量"
      prefix="var"
      genId={gid}
      rows={rows}
      selectedId={selectedId}
      onSelect={setSelected}
      onAdd={() => { const id = uniqueGid('var', rows.map((r) => r.id)); setRows((a) => [...a, { id, name: '', type: 'boolean', description: '' }]); setSelected(id) }}
      onDelete={(id) => setRows((a) => a.filter((v) => v.id !== id))}
      cols={[
        { key: 'name', header: '名称', render: (v) => <span className="mono font-medium text-[var(--ink)]">{v.name || '—'}</span> },
        { key: 'type', header: '类型', render: (v) => <span>{v.type}</span> },
        { key: 'default', header: '默认值', render: (v) => <span className="max-w-[180px] truncate">{String(v.default_value ?? '')}</span> },
        { key: 'tool', header: '工具', render: (v) => (v.tool ? <span className="mono text-[12px] text-[var(--success)]">{toolRefLabel(v.tool, definition?.tools?.tools)}</span> : <span className="text-[var(--muted)]">—</span>) },
        { key: 'desc', header: '描述', render: (v) => <span className="line-clamp-1 max-w-[220px]">{v.description || ''}</span> },
      ]}
      renderEditor={(v) => {
        const set = (patch: Partial<VariableDef>) => setRows((a) => a.map((x) => (x.id === v.id ? { ...x, ...patch } : x)))
        return (
          <div className="flex flex-col gap-4">
            <F label="名称" hint="旅程/指南引用">
              <TextInput mono value={v.name} onChange={(n) => set({ name: n })} />
            </F>
            <F label="类型">
              <Select value={v.type} onChange={(t) => set({ type: t })} options={[{ value: 'boolean', label: 'boolean 布尔' }, { value: 'string', label: 'string 字符串' }, { value: 'number', label: 'number 数字' }]} />
            </F>
            <F label="默认值" hint="按类型渲染">
              {v.type === 'boolean' ? (
                <Switch checked={Boolean(v.default_value)} onChange={(b) => set({ default_value: b })} />
              ) : v.type === 'string' ? (
                <TextInput rows={4} mono value={String(v.default_value ?? '')} onChange={(x) => set({ default_value: x })} />
              ) : (
                <TextInput mono value={String(v.default_value ?? '')} onChange={(x) => set({ default_value: Number(x) })} />
              )}
            </F>
            <F label="允许值 Allowed Values" hint="枚举约束（逗号分隔）">
              <ChipsInput value={Array.isArray(v.allowed_values) ? (v.allowed_values as string[]) : []} onChange={(x) => set({ allowed_values: x })} />
            </F>
            <F label="描述">
              <TextInput rows={2} value={v.description ?? ''} onChange={(x) => set({ description: x })} />
            </F>
            <F label="工具（动态刷新）" hint="为空=静态值；绑定工具后按 freshness 自动调工具刷新变量">
              <VariableToolField
                value={v.tool ?? ''}
                onChange={(x) => set({ tool: x })}
                tools={toolRefOptions(definition?.tools?.tools)}
              />
            </F>
            <F label="刷新规则 freshness_rules" hint="cron 表达式">
              <TextInput mono value={v.freshness_rules ?? ''} onChange={(x) => set({ freshness_rules: x || null })} />
            </F>
          </div>
        )
      }}
    />
  )
}

/* ---------------- 术语表 ---------------- */
export function Glossary() {
  const { definition, update, selectedId, setSelected } = useBuild()
  const rows = definition?.glossary?.glossary ?? []
  const setRows = (fn: (a: GlossaryTermDef[]) => GlossaryTermDef[]) => update((d) => (d.glossary!.glossary = fn(d.glossary!.glossary ?? [])))
  return (
    <TableView<GlossaryTermDef>
      title="术语表"
      addLabel="新建词条"
      prefix="gls"
      genId={gid}
      rows={rows}
      selectedId={selectedId}
      onSelect={setSelected}
      onAdd={() => { const id = uniqueGid('gls', rows.map((r) => r.id)); setRows((a) => [...a, { id, name: '', description: '' }]); setSelected(id) }}
      onDelete={(id) => setRows((a) => a.filter((x) => x.id !== id))}
      cols={[
        { key: 'name', header: '词条', render: (t) => <span className="font-medium text-[var(--ink)]">{t.name}</span> },
        { key: 'syn', header: '同义词', render: (t) => <span className="text-[var(--muted)]">{(t.synonyms ?? []).join('，')}</span> },
        { key: 'desc', header: '描述', render: (t) => <span className="line-clamp-1 max-w-[260px]">{t.description}</span> },
      ]}
      renderEditor={(t) => {
        const set = (patch: Partial<GlossaryTermDef>) => setRows((a) => a.map((x) => (x.id === t.id ? { ...x, ...patch } : x)))
        return (
          <div className="flex flex-col gap-4">
            <F label="词条名称"><TextInput value={t.name} onChange={(x) => set({ name: x })} /></F>
            <F label="同义词" hint="逗号分隔，帮助命中">
              <ChipsInput value={t.synonyms ?? []} onChange={(x) => set({ synonyms: x })} />
            </F>
            <F label="描述"><TextInput rows={3} value={t.description ?? ''} onChange={(x) => set({ description: x })} /></F>
          </div>
        )
      }}
    />
  )
}

/* ---------------- 预设话术 ---------------- */
export function Canned() {
  const { definition, update, selectedId, setSelected } = useBuild()
  const rows = definition?.canned_responses?.responses ?? []
  const setRows = (fn: (a: CannedResponseDef[]) => CannedResponseDef[]) => update((d) => (d.canned_responses!.responses = fn(d.canned_responses!.responses ?? [])))
  return (
    <TableView<CannedResponseDef>
      title="预设话术"
      addLabel="新建话术"
      prefix="rsp"
      genId={gid}
      rows={rows}
      selectedId={selectedId}
      onSelect={setSelected}
      onAdd={() => { const id = uniqueGid('rsp', rows.map((r) => r.id)); setRows((a) => [...a, { id, template: '' }]); setSelected(id) }}
      onDelete={(id) => setRows((a) => a.filter((x) => x.id !== id))}
      cols={[
        { key: 'template', header: '模板', render: (c) => <span className="block max-w-[320px] truncate whitespace-nowrap">{c.template || '（空模板）'}</span> },
        { key: 'signals', header: '信号', render: (c) => <span className="text-[var(--muted)]">{(c.signals ?? []).length}</span> },
        { key: 'id', header: 'ID', render: (c) => <span className="mono text-[12px] text-[var(--muted)]">{c.id}</span> },
      ]}
      renderEditor={(c) => {
        const set = (patch: Partial<CannedResponseDef>) => setRows((a) => a.map((x) => (x.id === c.id ? { ...x, ...patch } : x)))
        return (
          <div className="flex flex-col gap-4">
            <F label="模板" hint={'支持 {{var}} 插值'}>
              <TextInput rows={4} value={c.template} onChange={(x) => set({ template: x })} />
            </F>
            <F label="标题"><TextInput value={c.title ?? ''} onChange={(x) => set({ title: x })} /></F>
            <F label="触发信号 signals"><ChipsInput value={c.signals ?? []} onChange={(x) => set({ signals: x })} /></F>
            <F label="字段依赖 field_dependencies" hint="需从对话抽取的字段">
              <ChipsInput value={c.field_dependencies ?? []} onChange={(x) => set({ field_dependencies: x })} />
            </F>
            <F label="描述"><TextInput rows={2} value={c.description ?? ''} onChange={(x) => set({ description: x })} /></F>
          </div>
        )
      }}
    />
  )
}

/* ---------------- 工具 ---------------- */
export function Tools() {
  const { definition, update, selectedId, setSelected } = useBuild()
  const rows = definition?.tools?.tools ?? []
  const setRows = (fn: (a: ToolDef[]) => ToolDef[]) => update((d) => (d.tools!.tools = fn(d.tools!.tools ?? [])))
  // 内置工具目录：runtime @p.tool 定义是唯一事实源（GET /api/tools/builtin）——
  // builtin 来源不再手写定义，而是从目录选（选中带出描述/Schema/超时/consequential）
  const [catalog, setCatalog] = useState<BuiltinToolInfo[]>([])
  const [catalogError, setCatalogError] = useState(false)
  useEffect(() => {
    toolsApi
      .builtin()
      .then((r) => {
        setCatalog(r.tools ?? [])
        setCatalogError(Boolean(r.runtime_unreachable))
      })
      .catch(() => setCatalogError(true))
  }, [])
  return (
    <TableView<ToolDef>
      title="工具"
      addLabel="新建工具"
      prefix="tool"
      genId={gid}
      rows={rows}
      selectedId={selectedId}
      onSelect={setSelected}
      onAdd={() => { const id = uniqueGid('tool', rows.map((r) => r.id)); setRows((a) => [...a, { id, name: '', description: '', source: 'remote' }]); setSelected(id) }}
      onDelete={(id) => setRows((a) => a.filter((x) => x.id !== id))}
      cols={[
        { key: 'name', header: '名称', render: (t) => <span className="mono font-medium text-[var(--ink)]">{t.name}</span> },
        { key: 'source', header: '来源', render: (t) => <span>{t.source === 'builtin' ? <span className="text-[var(--success)]">builtin</span> : <span className="text-[var(--primary)]">remote</span>}</span> },
        { key: 'desc', header: '描述', render: (t) => <span className="line-clamp-1 max-w-[240px]">{t.description}</span> },
        { key: 'timeout', header: '超时', render: (t) => <span className="mono text-[12px]">{t.timeout_seconds}s</span> },
      ]}
      renderEditor={(t) => {
        const set = (patch: Partial<ToolDef>) => setRows((a) => a.map((x) => (x.id === t.id ? { ...x, ...patch } : x)))
        const isBuiltin = t.source === 'builtin'
        // 内置工具：id 即内置工具名（定义引用按 id → resolve_tool 按名命中 BUILTIN_TOOLS）
        const usedByOthers = new Set(rows.filter((r) => r.id !== t.id).map((r) => r.id))
        // 当前值不在目录（旧定义 / runtime 不可达）时仍要能显示出来
        const currentMissing = Boolean(t.name) && !catalog.some((b) => b.name === t.name)
        // 全部内置工具都列出；已被其它行使用的标灰（避免让人以为目录里少了工具）
        const builtinOptions = [
          {
            value: '',
            label: catalog.length
              ? '— 选择内置工具 —'
              : catalogError
                ? '内置工具目录不可用（runtime 未连接）'
                : '加载中…',
          },
          ...(currentMissing ? [{ value: t.name, label: t.name }] : []),
          ...catalog.map((b) => {
            const used = b.name !== t.name && usedByOthers.has(b.name)
            return { value: b.name, label: used ? `${b.name}（已添加）` : b.name, disabled: used }
          }),
        ]
        const pickBuiltin = (name: string) => {
          const info = catalog.find((b) => b.name === name)
          if (!info) return
          setRows((a) =>
            a.map((x) =>
              x.id === t.id
                ? {
                    ...x,
                    id: info.name,
                    name: info.name,
                    type: 'builtin',
                    description: info.description,
                    input_schema: info.input_schema,
                    input_fields: info.input_fields,
                    timeout_seconds: info.timeout_seconds,
                    consequential: info.consequential,
                    // 换工具时清掉旧工具的工具级配置（如 tavily api_key）；同工具重选保留
                    config: x.name === info.name ? x.config : {},
                  }
                : x,
            ),
          )
          setSelected(info.name) // 行 id 随内置名变化，选中态同步跟过去
        }
        // 当前选中内置工具的配置字段（如 tavily_search → api_key），值存 t.config
        const selectedBuiltin = isBuiltin ? catalog.find((b) => b.name === t.name) : undefined
        const configFields = selectedBuiltin?.config_fields ?? []
        const configValues: Record<string, string> = t.config && typeof t.config === 'object' ? t.config : {}
        const switchSource = (src: string) => {
          if (src === 'builtin') {
            // 切到内置：清掉 remote 的名称/请求配置，等待从内置工具列表中选择
            setRows((a) =>
              a.map((x) =>
                x.id === t.id
                  ? { ...x, source: 'builtin', type: 'builtin', name: '', method: undefined, url: '' }
                  : x,
              ),
            )
            return
          }
          // 切回 remote：重抽行 id（若旧 id 是内置名，remote 注册会被 resolve_tool 的
          // 内置优先遮蔽、且可能与其它行相撞），名称归用户手填
          const freshId = uniqueGid('tool', rows.map((r) => r.id))
          setRows((a) =>
            a.map((x) => (x.id === t.id ? { ...x, id: freshId, source: 'remote', type: 'http', name: '' } : x)),
          )
          setSelected(freshId)
        }
        return (
          <div className="flex flex-col gap-3.5">
            <section className="rounded-xl border border-[var(--line)] bg-[var(--bg)] p-3.5">
              <div className="-mx-3.5 -mt-3.5 mb-3 flex items-center gap-2 rounded-t-xl border-b border-[var(--line)] bg-[var(--surface)] px-3.5 py-2.5">
                <span className="h-3.5 w-1 flex-none rounded-full bg-[var(--primary)]" aria-hidden="true" />
                <span className="text-[13px] font-semibold text-[var(--ink)]">基础信息</span>
              </div>
              <F label="来源" tip="remote 工具 = 通用 HTTP 调用：声明 method / url / headers，发起请求并自动注入当前会话的 customer_id。{customer_id} 占位可做路径参数。">
                <Select
                  value={t.source ?? 'remote'}
                  onChange={switchSource}
                  options={[{ value: 'remote', label: 'remote 远程服务' }, { value: 'builtin', label: 'builtin 内置' }]}
                />
              </F>
              {isBuiltin ? (
                <div className="mt-3">
                  <F label="名称（内置工具）" tip="从列表选择，自动带出该工具的全部定义">
                    <Select value={t.name} onChange={pickBuiltin} options={builtinOptions} />
                  </F>
                </div>
              ) : (
                <div className="mt-3 grid grid-cols-[minmax(0,1fr)_112px] gap-2.5">
                  <F label="名称">
                    <TextInput mono value={t.name} onChange={(x) => set({ name: x })} />
                  </F>
                  <F label="请求方法">
                    <Select value={t.method ?? 'GET'} onChange={(x) => set({ method: x })} options={[{ value: 'GET', label: 'GET' }, { value: 'POST', label: 'POST' }, { value: 'PUT', label: 'PUT' }, { value: 'DELETE', label: 'DELETE' }]} />
                  </F>
                </div>
              )}
              {isBuiltin && configFields.length > 0 && (
                <div className="mt-3 flex flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface)] p-3">
                  <div className="text-[12px] font-medium text-[var(--ink-2)]">工具配置</div>
                  {configFields.map((cf) => (
                    <F key={cf.name} label={cf.label || cf.name} hint={cf.required ? '必填' : undefined} tip={cf.desc}>
                      <TextInput
                        mono
                        value={configValues[cf.name] ?? ''}
                        placeholder={cf.placeholder}
                        onChange={(x) => set({ config: { ...configValues, [cf.name]: x } })}
                      />
                    </F>
                  ))}
                </div>
              )}
            </section>

            {!isBuiltin && (
              <section className="rounded-xl border border-[var(--line)] bg-[var(--bg)] p-3.5">
                <div className="-mx-3.5 -mt-3.5 mb-3 flex items-center gap-2 rounded-t-xl border-b border-[var(--line)] bg-[var(--surface)] px-3.5 py-2.5">
                  <span className="h-3.5 w-1 flex-none rounded-full bg-[var(--primary)]" aria-hidden="true" />
                  <span className="text-[13px] font-semibold text-[var(--ink)]">请求配置</span>
                </div>
                <F label="URL" tip={'支持 {param} 路径占位，如 http://127.0.0.1:8300/customer/{customer_id}'}>
                  <TextInput mono value={t.url ?? ''} onChange={(x) => set({ url: x })} placeholder="http://127.0.0.1:8300/…" />
                </F>
                <div className="mt-3">
                  <F label="Headers（JSON）" tip={'固定请求头，如 {"Content-Type": "application/json"}'}>
                    <TextInput rows={2} mono value={JSON.stringify(t.headers ?? {}, null, 2)} onChange={(x) => { try { set({ headers: JSON.parse(x) }) } catch { /* 非法 JSON 不落 */ } }} />
                  </F>
                </div>
                <div className="mt-3">
                  <F label="结果回写变量（JSON）" tip={'仅成功响应时执行：{变量名: 结果取值路径}。路径基于 {"status","data"} 点号寻址，如 {"order_status": "data.orderStatus"}；写入 key=customer_id，失败/超时不写。配了即可摘掉变量上的工具绑定。'}>
                    <TextInput rows={3} mono value={JSON.stringify(t.variable_mappings ?? {}, null, 2)} onChange={(x) => { try { set({ variable_mappings: JSON.parse(x) }) } catch { /* 非法 JSON 不落 */ } }} placeholder='{"order_status": "data.orderStatus"}' />
                  </F>
                </div>
              </section>
            )}

            <section className="rounded-xl border border-[var(--line)] bg-[var(--bg)] p-3.5">
              <div className="-mx-3.5 -mt-3.5 mb-3 flex items-center gap-2 rounded-t-xl border-b border-[var(--line)] bg-[var(--surface)] px-3.5 py-2.5">
                <span className="h-3.5 w-1 flex-none rounded-full bg-[var(--primary)]" aria-hidden="true" />
                <span className="text-[13px] font-semibold text-[var(--ink)]">参数与行为</span>
              </div>
              <F label="描述" tip={isBuiltin ? '来自 runtime 工具定义（只读）' : '给 LLM 看的工具用途说明，影响工具选择与参数推断'}>
                <TextInput rows={2} value={t.description ?? ''} readOnly={isBuiltin} onChange={(x) => set({ description: x })} />
              </F>
              <div className="mt-3">
                <F
                  label="入参 Schema（JSON）"
                  tip={
                    isBuiltin
                      ? '来自 runtime 工具定义（只读）'
                      : '按 JSON Schema 描述入参：{"type":"object","properties":{"symbol":{"type":"string","description":"股票代码"}},"required":["symbol"]}。properties 中的参数交给 LLM 推断传参，required 为必填参数名数组；remote 工具会把 URL 中 {参数名} 占位替换掉，GET/DELETE 剩余参数作 query，POST/PUT/PATCH 剩余参数作 JSON body（可用 request_body 字符串整体覆盖）；未显式传 customer_id 时自动注入当前客户。'
                  }
                >
                  <TextInput rows={6} mono readOnly={isBuiltin} value={JSON.stringify(t.input_schema ?? {}, null, 2)} onChange={(x) => { try { set({ input_schema: JSON.parse(x) }) } catch { /* 非法 JSON 不落 */ } }} />
                </F>
              </div>
              <div className="mt-3">
                <F label="超时（秒）"><TextInput mono readOnly={isBuiltin} value={String(t.timeout_seconds ?? '')} onChange={(x) => set({ timeout_seconds: Number(x) || 0 })} /></F>
              </div>
              <div className="mt-3">
                <F label="重要结果 Consequential" tip="命中后重新评估指南">
                  <div className="flex items-center gap-2"><Switch checked={t.consequential ?? false} onChange={isBuiltin ? undefined : (x) => set({ consequential: x })} /><span className="text-[13px] text-[var(--ink-2)]">{t.consequential ? '是' : '否'}</span></div>
                </F>
              </div>
            </section>
          </div>
        )
      }}
    />
  )
}

/* ---------------- 检索器 ---------------- */
export function Retrievers() {
  const { definition, update, selectedId, setSelected } = useBuild()
  const rows = definition?.retrievers?.retrievers ?? []
  const setRows = (fn: (a: RetrieverDef[]) => RetrieverDef[]) => update((d) => (d.retrievers!.retrievers = fn(d.retrievers!.retrievers ?? [])))
  return (
    <TableView<RetrieverDef>
      title="检索器"
      addLabel="新建检索器"
      prefix="rtr"
      genId={gid}
      rows={rows}
      selectedId={selectedId}
      onSelect={setSelected}
      onAdd={() => { const id = uniqueGid('rtr', rows.map((r) => r.id)); setRows((a) => [...a, { id, title: '', description: '', type: 'ragflow_http' }]); setSelected(id) }}
      onDelete={(id) => setRows((a) => a.filter((x) => x.id !== id))}
      cols={[
        { key: 'title', header: '名称', render: (r) => <span className="font-medium text-[var(--ink)]">{r.title}</span> },
        { key: 'type', header: '类型', render: (r) => <span className="mono text-[12px]">{r.type}</span> },
        { key: 'endpoint', header: 'Endpoint', render: (r) => <span className="line-clamp-1 max-w-[200px] text-[var(--muted)]">{r.endpoint || '—'}</span> },
        { key: 'topk', header: 'Top-K', render: (r) => <span className="mono text-[12px]">{r.top_k ?? '—'}</span> },
        { key: 'status', header: '状态', render: (r) => <span className={r.status === 'inactive' ? 'text-[var(--muted)]' : 'text-[var(--success)]'}>{r.status ?? 'active'}{r.global === false ? ' · 按引用' : ''}</span> },
      ]}
      renderEditor={(r) => {
        const set = (patch: Partial<RetrieverDef>) => setRows((a) => a.map((x) => (x.id === r.id ? { ...x, ...patch } : x)))
        const configured = Boolean(r.endpoint?.trim() && (r.dataset_ids ?? []).length)
        return (
          <div className="flex flex-col gap-4">
            <F label="名称"><TextInput value={r.title} onChange={(x) => set({ title: x })} /></F>
            <F label="类型" tip="ragflow_http = RAGFlow 知识库检索（POST {endpoint}/retrieval，question=客户本轮消息）：检索结果以 tool event 注入回复生成的 STAGED EVENTS。需配置 Endpoint + API Key + 数据集 ID。"><TextInput mono value={r.type ?? ''} onChange={(x) => set({ type: x })} /></F>
            <F label="描述"><TextInput rows={2} value={r.description ?? ''} onChange={(x) => set({ description: x })} /></F>
            <F label="RAGFlow Endpoint" tip="API 基址，如 http://localhost/api/v1">
              <TextInput mono value={r.endpoint ?? ''} onChange={(x) => set({ endpoint: x })} placeholder="http://localhost/api/v1" />
            </F>
            <F label="API Key" tip="ragflow-xxx；留空回退 runtime 环境变量 RAGFLOW_API_KEY">
              <TextInput mono value={r.api_key ?? ''} onChange={(x) => set({ api_key: x })} placeholder="ragflow-..." />
            </F>
            <F label="数据集 IDs（datasets）" tip="RAGFlow 知识库 ID，可填多个；必填">
              <ChipsInput value={r.dataset_ids ?? []} onChange={(x) => set({ dataset_ids: x })} placeholder="输入知识库 ID 回车/逗号分隔" />
            </F>
            <F label="限定文档 IDs（可选）" tip="document_ids：只在这些文档内检索">
              <ChipsInput value={r.document_ids ?? []} onChange={(x) => set({ document_ids: x })} placeholder="留空 = 整个数据集" />
            </F>
            {!configured && (
              <div className="text-[12px] text-[var(--warning)]">未配置完整（缺 Endpoint 或数据集 IDs）→ 加载时跳过、不生效</div>
            )}
            <F label="检索参数">
              <div className="grid grid-cols-2 gap-2">
                <TextInput mono value={String(r.top_k ?? '')} onChange={(x) => set({ top_k: Number(x) || 0 })} placeholder="top_k（返回条数）" />
                <TextInput mono value={String(r.min_score ?? '')} onChange={(x) => set({ min_score: x ? Number(x) : null })} placeholder="min_score（相似度阈值）" />
                <TextInput mono value={String(r.fetch_limit ?? '')} onChange={(x) => set({ fetch_limit: Number(x) || 0 })} placeholder="fetch_limit" />
                <TextInput mono value={String(r.timeout_seconds ?? '')} onChange={(x) => set({ timeout_seconds: Number(x) || 0 })} placeholder="timeout(s)" />
                <TextInput mono value={String(r.min_query_length ?? '')} onChange={(x) => set({ min_query_length: Number(x) || 0 })} placeholder="min_query_length（最小提问长度）" />
              </div>
            </F>
            <F label="全局检索 Global" tip="开启 = Agent 级（每轮客户消息自动检索，与准备迭代并行）；关闭 = 仅按引用挂载（后续支持）">
              <div className="flex items-center gap-2">
                <Switch checked={r.global !== false} onChange={(x) => set({ global: x })} />
                <span className="text-[13px] text-[var(--ink-2)]">{r.global !== false ? '全局（每轮自动）' : '仅按引用'}</span>
              </div>
            </F>
            <F label="状态">
              <Select value={r.status ?? 'active'} onChange={(x) => set({ status: x })} options={[{ value: 'active', label: 'active（生效）' }, { value: 'inactive', label: 'inactive（停用）' }]} />
            </F>
          </div>
        )
      }}
    />
  )
}
