/** 检索结果融合配置编辑器（Agent 配置页使用；展示生效值，未修改项保持继承）。 */
import { useId, useState } from 'react'

type Config = Record<string, unknown>

export interface EvidenceFusionEditorProps {
  value: Config | null | undefined
  onChange: (v: Config) => void
  disabled?: boolean
}

const DEFAULT_WEIGHTS = { alpha: 0.4, beta: 0.5, gamma: 0.1, delta: 0 }
const DEFAULTS: Record<string, unknown> = {
  enabled: true,
  use_embedding: true,
  use_llm_judge: false,
  use_llm_rerank: false,
  min_final_score: 0.45,
  top_k: 6,
  conflict_tolerance: 0.005,
  max_items: 30,
  max_item_chars: 600,
  max_prompt_chars: 12000,
  llm_timeout_seconds: 8,
  llm_max_items: 12,
  max_conflicts: 5,
}

const BOOL_GROUPS: { title: string; items: { key: string; label: string; hint: string }[] }[] = [
  {
    title: '功能开关',
    items: [
      { key: 'enabled', label: '启用检索结果融合(enabled)', hint: '关闭后不处理工具/检索结果' },
      { key: 'use_embedding', label: '启用向量相关性打分(use_embedding)', hint: '计算查询与证据的语义相关性' },
      { key: 'use_llm_judge', label: '启用 LLM 冲突判定(use_llm_judge)', hint: '多源矛盾时提示用户核实（约 +2~6s）' },
      { key: 'use_llm_rerank', label: '启用 LLM 相关性重排(use_llm_rerank)', hint: '按相关性重排证据（约 +2~6s）' },
    ],
  },
]

const NUM_GROUPS: { title: string; items: { key: string; label: string; step?: string; hint: string }[] }[] = [
  {
    title: '阈值与数量',
    items: [
      { key: 'min_final_score', label: '最低保留分数(min_final_score)', step: '0.01', hint: '低于该分数的证据会被丢弃（0~1）' },
      { key: 'top_k', label: '最大保留条数(top_k)', step: '1', hint: '最终注入 LLM 的证据条数上限（1~20）' },
      { key: 'max_items', label: '归一化最大条数(max_items)', step: '1', hint: '每个来源最多解析的条目数（1~100）' },
      { key: 'max_item_chars', label: '检索项最大字符数(max_item_chars)', step: '10', hint: '单条证据正文进入提示词的最大字符数（100~2000）' },
      { key: 'max_prompt_chars', label: '证据块最大字符数(max_prompt_chars)', step: '100', hint: '整个融合证据块的最大字符数（1000~50000）' },
      { key: 'conflict_tolerance', label: '冲突判定容差(conflict_tolerance)', step: '0.005', hint: '预留数值容差配置（0~0.2）' },
    ],
  },
  {
    title: 'LLM 判定限制',
    items: [
      { key: 'llm_timeout_seconds', label: 'LLM 判定超时秒数(llm_timeout_seconds)', step: '1', hint: '超时自动降级为不判定冲突（1~60）' },
      { key: 'llm_max_items', label: 'LLM 判定每批最多条数(llm_max_items)', step: '1', hint: '超过后分片处理（2~30）' },
      { key: 'max_conflicts', label: '最多输出冲突数(max_conflicts)', step: '1', hint: '单次最多返回的冲突组数（1~20）' },
    ],
  },
]

const inp =
  'h-8 w-full rounded-md border border-[var(--line-strong)] bg-white px-2 text-[12px] text-[var(--ink)] outline-none focus:border-[var(--primary)] disabled:opacity-50'

function InfoTip({ text }: { text: string }) {
  const tipId = useId()
  return (
    <span
      className="group relative inline-flex flex-none cursor-help items-center text-[var(--muted)] hover:text-[var(--primary)] focus:text-[var(--primary)] focus:outline-none"
      tabIndex={0}
      aria-label={text}
      aria-describedby={tipId}
    >
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M9.8 9.2a2.4 2.4 0 1 1 3.9 1.8c-.7.5-1.2.9-1.2 1.8" />
        <circle cx="12" cy="17" r="0.6" fill="currentColor" />
      </svg>
      <span
        id={tipId}
        role="tooltip"
        className="pointer-events-none absolute left-1/2 top-full z-30 mt-1.5 hidden w-max max-w-[280px] -translate-x-1/2 rounded-md bg-[#1E293B] px-2.5 py-1.5 text-[11px] font-normal leading-snug text-white shadow-lg group-hover:block group-focus:block"
      >
        {text}
      </span>
    </span>
  )
}

function SectionCard({
  index,
  title,
  desc,
  open,
  onToggle,
  children,
}: {
  index: number
  title: string
  desc: string
  open: boolean
  onToggle: () => void
  children: React.ReactNode
}) {
  return (
    <section className="border-t border-[var(--line)] py-2.5 first:border-t-0">
      <button
        type="button"
        aria-expanded={open}
        className="flex w-full cursor-pointer items-center gap-2 rounded-md px-1 py-1.5 text-left hover:bg-[#F7F8FB]"
        onClick={onToggle}
      >
        <span className="grid h-5 w-5 flex-none place-items-center rounded-full bg-[var(--primary-weak)] text-[11px] font-semibold text-[var(--primary)]">
          {index}
        </span>
        <span className="text-[13px] font-semibold text-[var(--ink)]">{title}</span>
        <span className="min-w-0 flex-1 truncate text-[11px] text-[var(--muted)]">{desc}</span>
        <svg
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          className={`flex-none text-[var(--muted)] transition-transform ${open ? 'rotate-90' : ''}`}
          aria-hidden="true"
        >
          <path d="M9 6l6 6-6 6" />
        </svg>
      </button>
      {open && <div className="px-1 pb-2 pt-3">{children}</div>}
    </section>
  )
}

export default function EvidenceFusionEditor({ value, onChange, disabled }: EvidenceFusionEditorProps) {
  const uid = useId()
  const [openSections, setOpenSections] = useState<Record<string, boolean>>({
    [BOOL_GROUPS[0].title]: true,
  })
  const toggleSection = (title: string) =>
    setOpenSections((prev) => ({ ...prev, [title]: !prev[title] }))
  const cfg: Config = value && typeof value === 'object' ? value : {}
  const hasOverride = Object.keys(cfg).length > 0

  const setKey = (key: string, next: unknown) => {
    const out: Config = { ...cfg }
    if (next === undefined) delete out[key]
    else out[key] = next
    onChange(out)
  }

  const rawWeights = cfg.weights && typeof cfg.weights === 'object' ? (cfg.weights as Record<string, unknown>) : {}
  const weights = {
    alpha: typeof rawWeights.alpha === 'number' ? rawWeights.alpha : DEFAULT_WEIGHTS.alpha,
    beta: typeof rawWeights.beta === 'number' ? rawWeights.beta : DEFAULT_WEIGHTS.beta,
    gamma: typeof rawWeights.gamma === 'number' ? rawWeights.gamma : DEFAULT_WEIGHTS.gamma,
    delta:
      typeof rawWeights.delta === 'number'
        ? rawWeights.delta
        : Math.round(
            (1 -
              (typeof rawWeights.alpha === 'number' ? rawWeights.alpha : DEFAULT_WEIGHTS.alpha) -
              (typeof rawWeights.beta === 'number' ? rawWeights.beta : DEFAULT_WEIGHTS.beta) -
              (typeof rawWeights.gamma === 'number' ? rawWeights.gamma : DEFAULT_WEIGHTS.gamma)) *
              1e6,
          ) / 1e6,
  }
  const setWeight = (key: 'alpha' | 'beta' | 'gamma', raw: string) => {
    if (raw === '') return
    const n = Number(raw)
    if (!Number.isFinite(n)) return
    const next = { ...weights, [key]: n }
    const delta = Math.round((1 - next.alpha - next.beta - next.gamma) * 1e6) / 1e6
    setKey('weights', { ...next, delta })
  }

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-2 border-b border-[var(--line)] pb-2.5">
        <span className="text-[12px] text-[var(--muted)]">
          未单独修改的配置项使用系统默认/继承值；输入框直接显示当前生效值。
        </span>
        <button
          type="button"
          disabled={disabled || !hasOverride}
          className="ml-auto inline-flex h-7 cursor-pointer items-center rounded-md border border-[var(--line-strong)] bg-white px-2.5 text-[12px] text-[var(--ink-2)] hover:bg-[#F1F5F9] disabled:cursor-not-allowed disabled:opacity-40"
          onClick={() => onChange({})}
        >
          恢复默认配置
        </button>
      </div>

      {BOOL_GROUPS.map((group, gi) => (
        <SectionCard
          key={group.title}
          index={gi + 1}
          title={group.title}
          desc="控制是否启用融合及增强能力"
          open={!!openSections[group.title]}
          onToggle={() => toggleSection(group.title)}
        >
          <div className="grid grid-cols-1 gap-x-5 gap-y-3 md:grid-cols-2">
            {group.items.map((f) => {
              const cur = typeof cfg[f.key] === 'boolean' ? (cfg[f.key] as boolean) : (DEFAULTS[f.key] as boolean)
              const id = `${uid}-${f.key}`
              return (
                <div key={f.key} className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <label htmlFor={id} className="whitespace-nowrap text-[12px] font-medium text-[var(--ink-2)]">
                      {f.label}
                    </label>
                    <InfoTip text={f.hint} />
                  </div>
                  <select
                    id={id}
                    disabled={disabled}
                    className={`${inp} mt-1 cursor-pointer`}
                    value={cur ? 'true' : 'false'}
                    onChange={(e) => setKey(f.key, e.target.value === 'true')}
                  >
                    <option value="true">启用</option>
                    <option value="false">关闭</option>
                  </select>
                </div>
              )
            })}
          </div>
        </SectionCard>
      ))}

      {NUM_GROUPS.map((group, gi) => (
        <SectionCard
          key={group.title}
          index={gi + 2}
          title={group.title}
          desc={gi === 0 ? '控制证据筛选阈值、裁剪与注入规模' : '控制 LLM 判定/重排调用边界（开启对应功能后生效）'}
          open={!!openSections[group.title]}
          onToggle={() => toggleSection(group.title)}
        >
          <div className="grid grid-cols-1 gap-x-5 gap-y-3 md:grid-cols-2">
            {group.items.map((f) => {
              const cur = typeof cfg[f.key] === 'number' ? (cfg[f.key] as number) : (DEFAULTS[f.key] as number)
              const id = `${uid}-${f.key}`
              return (
                <div key={f.key} className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <label htmlFor={id} className="whitespace-nowrap text-[12px] font-medium text-[var(--ink-2)]">
                      {f.label}
                    </label>
                    <InfoTip text={f.hint} />
                  </div>
                  <input
                    id={id}
                    type="number"
                    step={f.step}
                    disabled={disabled}
                    className={`${inp} mono mt-1`}
                    value={String(cur)}
                    onChange={(e) => {
                      if (e.target.value === '') return
                      const n = Number(e.target.value)
                      if (Number.isFinite(n)) setKey(f.key, n)
                    }}
                  />
                </div>
              )
            })}
          </div>
        </SectionCard>
      ))}

      <SectionCard
        index={NUM_GROUPS.length + BOOL_GROUPS.length + 1}
        title="相关性权重配置(weights)"
        desc="四项权重之和固定为 1"
        open={!!openSections['相关性权重配置(weights)']}
        onToggle={() => toggleSection('相关性权重配置(weights)')}
      >
        <div className="grid grid-cols-2 gap-x-5 gap-y-3 md:grid-cols-4">
          {(['alpha', 'beta', 'gamma'] as const).map((k) => {
            const wid = `${uid}-weight-${k}`
            return (
              <div key={k} className="min-w-0">
                <div className="flex items-center gap-1.5">
                  <label htmlFor={wid} className="whitespace-nowrap text-[12px] font-medium text-[var(--ink-2)]">
                    {k === 'alpha' ? '来源分数权重(alpha)' : k === 'beta' ? '向量相关性权重(beta)' : '多源一致权重(gamma)'}
                  </label>
                  <InfoTip
                    text={
                      k === 'alpha'
                        ? '数据源自带分数（如 RAGFlow similarity）权重，默认 0.4'
                        : k === 'beta'
                          ? '查询与证据 embedding 相关性权重，默认 0.5'
                          : '跨源一致/多源命中加分权重，默认 0.1'
                    }
                  />
                </div>
                <input
                  id={wid}
                  type="number"
                  step="0.05"
                  disabled={disabled}
                  className={`${inp} mono mt-1`}
                  value={String(weights[k])}
                  onChange={(e) => setWeight(k, e.target.value)}
                />
              </div>
            )
          })}
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <label htmlFor={`${uid}-weight-delta`} className="whitespace-nowrap text-[12px] font-medium text-[var(--ink-2)]">
                时效权重(delta)
              </label>
              <InfoTip text="按发布时间衰减的时效加分权重；自动计算为 1 - alpha - beta - gamma，默认 0" />
            </div>
            <input id={`${uid}-weight-delta`} disabled className={`${inp} mono mt-1`} value={String(weights.delta)} />
          </div>
        </div>
        {weights.delta < 0 && (
          <div className="mt-2 text-[11px] text-[var(--danger)]">α+β+γ 之和超过 1，delta 为负，保存会被服务端校验拒绝</div>
        )}
      </SectionCard>
    </div>
  )
}
