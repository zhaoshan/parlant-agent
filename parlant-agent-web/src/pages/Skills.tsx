/** 技能市场：Agent Skills 技能包（SKILL.md + scripts/）目录 —— 预置 / 手动创建 / zip 导入。
 *
 * 文件内容存 MinIO（bucket parlant-skills，key {skill_id}/{version}/{path}），元数据 MySQL skills。
 * 列表支持关键词筛选；详情查看 SKILL.md 全文与文件清单；支持下载 zip / 编辑元数据 / 删除。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { skillsApi, type SkillCreateBody, type SkillUpdateBody } from '../api/client'
import type { Skill } from '../api/types'

const SOURCE_LABEL: Record<string, string> = { preset: '预置', manual: '手动创建', zip: 'zip 导入' }

function fmtSize(n: number) {
  if (!n) return '0 B'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function fmtTime(t: string | null | undefined) {
  if (!t) return '—'
  return new Date(t).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export default function Skills() {
  const [skills, setSkills] = useState<Skill[]>([])
  const [q, setQ] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [detail, setDetail] = useState<Skill | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [viewing, setViewing] = useState<{ path: string; content: string } | null>(null)
  const [fileLoading, setFileLoading] = useState<string | null>(null)

  // 执行检查（预检）+ 试运行
  const [preflight, setPreflight] = useState<Awaited<ReturnType<typeof skillsApi.preflight>> | null>(null)
  const [preflightLoading, setPreflightLoading] = useState(false)
  const [testInput, setTestInput] = useState('')
  const [testResult, setTestResult] = useState<Awaited<ReturnType<typeof skillsApi.test>> | null>(null)
  const [testLoading, setTestLoading] = useState(false)
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof skillsApi.parsePreview>> | null>(null)
  const [previewErr, setPreviewErr] = useState<string | null>(null)
  const [contractOpen, setContractOpen] = useState(false)

  const [createOpen, setCreateOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [editOpen, setEditOpen] = useState(false)

  const load = useCallback((kw: string) => {
    setLoading(true)
    skillsApi
      .list({ q: kw.trim() || undefined })
      .then((r) => setSkills(r.skills))
      .catch((e) => setError(e instanceof Error ? e.message : '加载技能列表失败'))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    const t = setTimeout(() => load(q), 200)
    return () => clearTimeout(t)
  }, [q, load])

  const openDetail = (s: Skill) => {
    setDetail({ ...s, skill_md: null })
    setDetailLoading(true)
    setPreflight(null)
    setTestResult(null)
    setPreview(null)
    setPreviewErr(null)
    setTestInput('')
    skillsApi
      .detail(s.id)
      .then((d) => setDetail(d))
      .catch((e) => setError(e instanceof Error ? e.message : '加载详情失败'))
      .finally(() => setDetailLoading(false))
  }

  const runPreflight = (skillId: string) => {
    setPreflightLoading(true)
    skillsApi
      .preflight(skillId)
      .then(setPreflight)
      .catch((e) => setError(e instanceof Error ? e.message : '预检失败'))
      .finally(() => setPreflightLoading(false))
  }

  const runTest = (skillId: string) => {
    setTestLoading(true)
    setTestResult(null)
    setPreview(null)
    setPreviewErr(null)
    skillsApi
      .test(skillId, testInput)
      .then((r) => {
        setTestResult(r)
        if (r.status === 'ok' && r.output) {
          skillsApi
            .parsePreview(skillId, r.output)
            .then(setPreview)
            .catch((e) => setPreviewErr(e instanceof Error ? e.message : '解析预览失败'))
        }
      })
      .catch((e) => setError(e instanceof Error ? e.message : '试运行失败'))
      .finally(() => setTestLoading(false))
  }

  const openFile = (skillId: string, path: string) => {
    setFileLoading(path)
    skillsApi
      .file(skillId, path)
      .then((f) => setViewing({ path: f.path, content: f.content }))
      .catch((e) => setError(e instanceof Error ? e.message : '读取文件失败'))
      .finally(() => setFileLoading(null))
  }

  const removeSkill = async (s: Skill) => {
    if (!window.confirm(`删除技能「${s.name}」？将同时删除其 MinIO 文件目录。`)) return
    try {
      await skillsApi.remove(s.id)
      setDetail(null)
      load(q)
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败')
    }
  }

  return (
    <div className="flex h-screen min-w-0 flex-col">
      {/* topbar */}
      <div className="flex h-[56px] flex-none items-center gap-3 border-b border-[var(--line)] bg-[var(--surface)] px-4">
        <div className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--primary-weak)] text-[14px] font-semibold text-[var(--primary)]">
          技
        </div>
        <div>
          <div className="text-[14px] font-semibold">技能市场</div>
          <div className="text-[12px] text-[var(--muted)]">Agent Skills 技能包（SKILL.md + scripts/）· 文件存 MinIO · 元数据 MySQL</div>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <div className="flex h-9 w-[220px] items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--bg)] px-2.5 text-[var(--muted)]">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <circle cx="11" cy="11" r="7" />
              <path d="M21 21l-4.35-4.35" />
            </svg>
            <input
              className="flex-1 border-0 bg-transparent text-[13px] text-[var(--ink)] outline-none"
              placeholder="搜索技能…"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <button
            className="inline-flex h-9 items-center gap-1.5 rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[13px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9]"
            onClick={() => setImportOpen(true)}
          >
            导入 zip 包
          </button>
          <button
            className="inline-flex h-9 items-center gap-1.5 rounded-md bg-[var(--primary)] px-3 text-[13px] font-medium text-white hover:opacity-90"
            onClick={() => setCreateOpen(true)}
          >
            ＋ 手动创建
          </button>
        </div>
      </div>

      {error && (
        <div className="mx-auto mt-3 flex w-[min(1100px,calc(100%-2rem))] items-center gap-2 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3.5 py-2.5 text-[13px] text-[var(--danger)]">
          <span className="h-1.5 w-1.5 flex-none rounded-full bg-[var(--danger)]" />
          {error}
          <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setError(null)}>✕</button>
        </div>
      )}

      <div className="flex-1 overflow-y-auto bg-[var(--surface)] p-6">
        <div className="mx-auto max-w-[1100px]">
          {loading && !skills.length && <div className="py-16 text-center text-[14px] text-[var(--muted)]">加载中…</div>}
          {!loading && !skills.length && (
            <div className="rounded-xl border border-dashed border-[var(--line-strong)] py-16 text-center text-[14px] text-[var(--muted)]">
              {q.trim() ? '没有匹配的技能' : '还没有技能——点击「手动创建」或「导入 zip 包」开始'}
            </div>
          )}
          <div className="grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">
            {skills.map((s) => (
              <div
                key={s.id}
                className="flex cursor-pointer flex-col gap-2 rounded-xl border border-[var(--line)] bg-[var(--surface)] p-4 text-left transition hover:border-[var(--primary-line)] hover:shadow-sm"
                onClick={() => openDetail(s)}
              >
                <div className="flex items-center gap-2">
                  <span className="mono truncate text-[14px] font-semibold text-[var(--ink)]">{s.name}</span>
                  <span className="mono flex-none rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">v{s.version}</span>
                  <span
                    className={`ml-auto flex-none rounded px-1.5 py-0.5 text-[11px] font-medium ${
                      s.is_preset || s.source === 'preset'
                        ? 'bg-[var(--success-weak)] text-[var(--success)]'
                        : s.source === 'manual'
                          ? 'bg-[var(--primary-weak)] text-[var(--primary)]'
                          : 'bg-[var(--warning-weak)] text-[var(--warning)]'
                    }`}
                  >
                    {s.is_preset ? '预置' : SOURCE_LABEL[s.source] ?? s.source}
                  </span>
                  {s.scope === 'system' && (
                    <span className="flex-none rounded bg-[#1E293B] px-1.5 py-0.5 text-[11px] font-medium text-white">系统级</span>
                  )}
                </div>
                <div className="line-clamp-2 min-h-[34px] text-[13px] leading-relaxed text-[var(--ink-2)]">
                  {s.description || '（无描述）'}
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  {s.category && (
                    <span className="rounded bg-[var(--primary-weak)] px-1.5 py-0.5 text-[11px] text-[var(--primary)]">{s.category}</span>
                  )}
                  {(s.tags ?? []).slice(0, 4).map((t) => (
                    <span key={t} className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">#{t}</span>
                  ))}
                  {s.status === 'disabled' && (
                    <span className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">已停用</span>
                  )}
                </div>
                <div className="mt-auto flex items-center gap-2 border-t border-[var(--line)] pt-2 text-[11px] text-[var(--muted)]">
                  <span>{s.file_count} 个文件 · {fmtSize(s.total_size)}</span>
                  {(s.required_env_vars ?? []).length > 0 && (
                    <span className="text-[var(--warning)]" title={`需要环境变量：${s.required_env_vars?.join(', ')}`}>
                      需 {s.required_env_vars?.length} 个环境变量
                    </span>
                  )}
                  <span className="ml-auto">{fmtTime(s.updated_at)}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* 详情 */}
      {detail && (
        <div className="fixed inset-0 z-40 grid place-items-center bg-black/30" onClick={() => setDetail(null)}>
          <div className="flex max-h-[86vh] w-[min(820px,calc(100vw-3rem))] flex-col rounded-2xl bg-[var(--surface)] shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex flex-none items-center gap-2 border-b border-[var(--line)] px-5 py-3.5">
              <span className="mono text-[15px] font-semibold">{detail.name}</span>
              <span className="mono rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">v{detail.version}</span>
              <span className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
                {detail.is_preset ? '预置' : SOURCE_LABEL[detail.source] ?? detail.source}
              </span>
              {detail.category && <span className="rounded bg-[var(--primary-weak)] px-1.5 py-0.5 text-[11px] text-[var(--primary)]">{detail.category}</span>}
              {detail.scope === 'system' && (
                <span className="rounded bg-[#1E293B] px-1.5 py-0.5 text-[11px] font-medium text-white">系统级 · 不供 Agent 工具调用</span>
              )}
              <button className="ml-auto grid h-8 w-8 cursor-pointer place-items-center rounded-md text-[var(--muted)] hover:bg-[var(--bg)] hover:text-[var(--ink)]" onClick={() => setDetail(null)}>
                ✕
              </button>
            </div>

            <div className="flex-1 overflow-y-auto px-5 py-4">
              <div className="text-[13px] leading-relaxed text-[var(--ink-2)]">{detail.description || '（无描述）'}</div>
              <div className="mt-2 flex flex-wrap gap-1">
                {(detail.tags ?? []).map((t) => (
                  <span key={t} className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">#{t}</span>
                ))}
              </div>

              {(detail.required_env_vars ?? []).length > 0 && (
                <div className="mt-3 rounded-lg border border-[var(--warning-line,var(--line))] bg-[var(--warning-weak)] px-3 py-2 text-[12px] text-[var(--warning)]">
                  运行需配置环境变量：<span className="mono">{(detail.required_env_vars ?? []).join('、')}</span>
                </div>
              )}

              <div className="mt-4 flex items-center gap-2">
                <span className="text-[13px] font-semibold text-[var(--ink)]">SKILL.md</span>
                {detailLoading && <span className="text-[12px] text-[var(--muted)]">加载中…</span>}
                {detail.file_error && <span className="text-[12px] text-[var(--danger)]">{detail.file_error}</span>}
              </div>
              <pre className="mono mt-1.5 max-h-[300px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 text-[12px] leading-relaxed text-[var(--ink-2)]">
                {detailLoading ? '…' : detail.skill_md || '（未能读取 SKILL.md）'}
              </pre>

              <div className="mt-4 text-[13px] font-semibold text-[var(--ink)]">文件清单（{detail.file_count}）</div>
              <div className="mt-1.5 overflow-hidden rounded-lg border border-[var(--line)]">
                {(detail.files ?? []).map((f) => (
                  <div
                    key={f.path}
                    className="flex cursor-pointer items-center gap-2 border-b border-[var(--line)] px-3 py-1.5 text-[12px] last:border-b-0 hover:bg-[var(--bg)]"
                    onClick={() => openFile(detail.id, f.path)}
                  >
                    <span className="mono truncate text-[var(--ink-2)]">{f.path}</span>
                    <span className="ml-auto flex-none text-[11px] text-[var(--muted)]">{fmtSize(f.size)}</span>
                    {fileLoading === f.path && <span className="text-[11px] text-[var(--primary)]">读取中…</span>}
                  </div>
                ))}
              </div>

              <div className="mt-4 rounded-lg border border-[var(--line)] p-3">
                <div className="flex items-center gap-2">
                  <span className="text-[13px] font-semibold text-[var(--ink)]">输出契约（output_contract）</span>
                  {detail.output_contract ? (
                    <span className="rounded bg-[var(--success-weak)] px-1.5 py-0.5 text-[11px] text-[var(--success)]">已声明</span>
                  ) : (
                    <span className="rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">未声明（通用 JSON/文本解析）</span>
                  )}
                  {!detail.is_preset && (
                    <button
                      className="ml-auto inline-flex h-8 items-center rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[12px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                      onClick={() => setContractOpen(true)}
                    >
                      编辑契约
                    </button>
                  )}
                </div>
                <pre className="mono mt-2 max-h-[160px] overflow-auto whitespace-pre-wrap break-words rounded-md border border-[var(--line)] bg-[var(--bg)] p-2 text-[11px] leading-relaxed text-[var(--ink-2)]">
                  {detail.output_contract ? JSON.stringify(detail.output_contract, null, 2) : '（未声明；按通用对象数组/文本切块解析）'}
                </pre>
              </div>

              <div className="mt-4 rounded-lg border border-[var(--line)] p-3">
                <div className="flex items-center gap-2">
                  <span className="text-[13px] font-semibold text-[var(--ink)]">执行检查</span>
                  <button
                    className="ml-auto inline-flex h-8 items-center rounded-md border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-[12px] font-medium text-[var(--ink-2)] hover:bg-[#F1F5F9] disabled:opacity-50"
                    disabled={preflightLoading}
                    onClick={() => runPreflight(detail.id)}
                  >
                    {preflightLoading ? '检查中…' : '预检'}
                  </button>
                </div>
                {preflight && (
                  <div className="mt-2 space-y-1 text-[12px] leading-relaxed">
                    <div className="text-[var(--ink-2)]">
                      入口：<span className="mono">{preflight.entry ?? '—'}</span> · input_mode=
                      <span className="mono">{preflight.input_mode}</span> · timeout=
                      <span className="mono">{preflight.timeout_seconds}s</span>
                    </div>
                    {preflight.ok && preflight.errors.length === 0 && (
                      <div className="text-[var(--success)]">预检通过</div>
                    )}
                    {preflight.errors.map((e) => (
                      <div key={e} className="text-[var(--danger)]">✕ {e}</div>
                    ))}
                    {preflight.warnings.map((w) => (
                      <div key={w} className="text-[var(--warning)]">⚠ {w}</div>
                    ))}
                  </div>
                )}
                <div className="mt-3 flex items-center gap-2">
                  <input
                    className="h-8 min-w-0 flex-1 rounded-md border border-[var(--line-strong)] bg-[var(--bg)] px-2.5 text-[12px] text-[var(--ink)] outline-none"
                    placeholder="试运行输入（传给脚本的自然语言/参数）"
                    value={testInput}
                    onChange={(e) => setTestInput(e.target.value)}
                  />
                  <button
                    className="inline-flex h-8 flex-none items-center rounded-md bg-[var(--primary)] px-3 text-[12px] font-medium text-white hover:opacity-90 disabled:opacity-50"
                    disabled={testLoading}
                    onClick={() => runTest(detail.id)}
                  >
                    {testLoading ? '执行中…' : '试运行'}
                  </button>
                </div>
                {testResult && (
                  <pre
                    className={`mono mt-2 max-h-[180px] overflow-auto whitespace-pre-wrap break-words rounded-md border p-2 text-[11px] leading-relaxed ${
                      testResult.status === 'ok' || testResult.status === 'requires_llm'
                        ? 'border-[var(--line)] bg-[var(--bg)] text-[var(--ink-2)]'
                        : 'border-[#F3C2C2] bg-[#FEF2F2] text-[var(--danger)]'
                    }`}
                  >
                    {testResult.status === 'ok'
                      ? testResult.output || '（空输出）'
                      : testResult.status === 'requires_llm'
                        ? `文本型技能（LLM 模式）：将在运行时按 SKILL.md 指令执行。\n\n${testResult.instructions ?? ''}`
                        : `${testResult.error_code ? `[${testResult.error_code}] ` : ''}${testResult.error || '执行失败'}`}
                  </pre>
                )}
                {previewErr && <div className="mt-2 text-[12px] text-[var(--danger)]">解析预览失败：{previewErr}</div>}
                {preview && (
                  <div className="mt-2 rounded-md border border-[var(--line)] bg-[var(--surface)] p-2.5">
                    <div className="flex flex-wrap items-center gap-2 text-[12px]">
                      <span className="font-medium text-[var(--ink-2)]">解析预览</span>
                      <span className="mono rounded bg-[#F1F5F9] px-1.5 py-0.5 text-[11px] text-[var(--ink-2)]">{preview.parse_mode}</span>
                      <span className="text-[var(--muted)]">
                        {preview.item_count} 条{preview.rejected_count > 0 ? ` · 拒绝 ${preview.rejected_count}` : ''}
                        {preview.truncated ? ' · 仅展示前若干条' : ''}
                      </span>
                    </div>
                    {!preview.ok && preview.error && (
                      <div className="mt-1.5 text-[12px] text-[var(--danger)]">{preview.error}</div>
                    )}
                    {preview.items?.length > 0 && (
                      <div className="mt-2 flex flex-col gap-1.5">
                        {preview.items.map((it, idx) => (
                          <div key={idx} className="rounded border border-[var(--line)] bg-[var(--bg)] px-2 py-1.5 text-[12px]">
                            <div className="truncate font-medium text-[var(--ink-2)]">{it.title || '（无标题）'}</div>
                            <div className="text-[var(--muted)]">{it.content_preview}</div>
                            {it.url && <div className="mono truncate text-[11px] text-[var(--primary)]">{it.url}</div>}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="mt-4 grid grid-cols-2 gap-x-4 gap-y-1 text-[12px] text-[var(--muted)]">
                <span>ID：<span className="mono text-[var(--ink-2)]">{detail.id}</span></span>
                <span>slug：<span className="mono text-[var(--ink-2)]">{detail.slug || '—'}</span></span>
                <span>owner：<span className="mono text-[var(--ink-2)]">{detail.owner || '—'}</span></span>
                <span>更新：{fmtTime(detail.updated_at)}</span>
                <span>存储前缀：<span className="mono text-[var(--ink-2)]">{detail.storage_prefix || '—'}</span></span>
                <span>状态：{detail.status}</span>
                <span>
                  证据融合：
                  <span className={detail.evidence_fusion ? 'text-[var(--primary)]' : 'text-[var(--ink-2)]'}>
                    {detail.evidence_fusion ? '参与融合' : '完整保留原始结果'}
                  </span>
                </span>
              </div>
            </div>

            <div className="flex flex-none items-center justify-end gap-2 border-t border-[var(--line)] px-5 py-3">
              <button
                className="rounded-lg border border-[var(--line-strong)] px-3 py-1.5 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                onClick={() => skillsApi.download(detail.id, `${detail.name}-${detail.version}.zip`).catch((e) => setError(String(e)))}
              >
                下载 zip
              </button>
              {detail.is_preset ? (
                <span className="text-[12px] text-[var(--muted)]">预置技能（只读，不可修改/删除）</span>
              ) : (
                <>
                  <button
                    className="rounded-lg border border-[var(--line-strong)] px-3 py-1.5 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9]"
                    onClick={() => setEditOpen(true)}
                  >
                    编辑元数据
                  </button>
                  <button
                    className="rounded-lg border border-[var(--line-strong)] px-3 py-1.5 text-[13px] text-[var(--danger)] hover:bg-[#FEF2F2]"
                    onClick={() => removeSkill(detail)}
                  >
                    删除
                  </button>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* 文件查看 */}
      {viewing && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/40" onClick={() => setViewing(null)}>
          <div className="flex max-h-[80vh] w-[min(720px,calc(100vw-3rem))] flex-col rounded-2xl bg-[var(--surface)] shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center gap-2 border-b border-[var(--line)] px-4 py-3">
              <span className="mono truncate text-[13px] font-semibold">{viewing.path}</span>
              <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setViewing(null)}>✕</button>
            </div>
            <pre className="mono flex-1 overflow-auto whitespace-pre-wrap break-words px-4 py-3 text-[12px] leading-relaxed text-[var(--ink-2)]">{viewing.content}</pre>
          </div>
        </div>
      )}

      {/* 手动创建 */}
      {createOpen && (
        <CreateDialog
          onClose={() => setCreateOpen(false)}
          onCreated={(s) => {
            setCreateOpen(false)
            load(q)
            if (s) openDetail(s)
          }}
        />
      )}

      {/* 导入 zip */}
      {importOpen && (
        <ImportDialog
          onClose={() => setImportOpen(false)}
          onImported={(s) => {
            setImportOpen(false)
            load(q)
            if (s) openDetail(s)
          }}
        />
      )}

      {/* 编辑输出契约 */}
      {contractOpen && detail && (
        <ContractDialog
          skill={detail}
          onClose={() => setContractOpen(false)}
          onUpdated={(s) => {
            setContractOpen(false)
            setDetail(s)
            load(q)
          }}
        />
      )}

      {/* 编辑元数据 */}
      {editOpen && detail && (
        <EditDialog
          skill={detail}
          onClose={() => setEditOpen(false)}
          onUpdated={(s) => {
            setEditOpen(false)
            setDetail(s)
            load(q)
          }}
        />
      )}
    </div>
  )
}

/* ---------------- 手动创建 ---------------- */
function CreateDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (s: Skill | null) => void }) {
  const [form, setForm] = useState<SkillCreateBody>({ name: '', description: '', instructions: '', category: '', tags: [], version: '1.0.0' })
  const [tagsText, setTagsText] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => { inputRef.current?.focus() }, [])

  const submit = async () => {
    if (!form.name.trim()) return
    setBusy(true)
    setErr(null)
    try {
      const s = await skillsApi.create({
        ...form,
        name: form.name.trim(),
        tags: tagsText.split(/[,，]/).map((t) => t.trim()).filter(Boolean),
      })
      onCreated(s)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '创建失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="手动创建技能" onClose={onClose}>
      {err && <div className="mb-3 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3 py-2 text-[13px] text-[var(--danger)]">{err}</div>}
      <Field label="名称 name *">
        <input ref={inputRef} className={inputCls} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如 eastmoney_financial_data（字母/数字/._-）" />
      </Field>
      <Field label="描述 description">
        <input className={inputCls} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="做什么、何时使用" />
      </Field>
      <div className="grid grid-cols-3 gap-3">
        <Field label="分类 category">
          <input className={inputCls} value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })} placeholder="如 金融数据" />
        </Field>
        <Field label="标签 tags（逗号分隔）">
          <input className={inputCls} value={tagsText} onChange={(e) => setTagsText(e.target.value)} placeholder="东方财富, 金融" />
        </Field>
        <Field label="版本 version">
          <input className={`${inputCls} mono`} value={form.version} onChange={(e) => setForm({ ...form, version: e.target.value })} />
        </Field>
      </div>
      <Field label="使用说明（SKILL.md 正文 Markdown）">
        <textarea
          className={`${inputCls} h-[160px] resize-y py-2 leading-relaxed`}
          value={form.instructions}
          onChange={(e) => setForm({ ...form, instructions: e.target.value })}
          placeholder={'# 使用方法\n\n1. ...\n2. ...'}
        />
      </Field>
      <div className="mt-4 flex justify-end gap-2">
        <button className="rounded-lg border border-[var(--line-strong)] px-4 py-2 text-[13px] text-[var(--ink-2)]" onClick={onClose}>取消</button>
        <button className="rounded-lg bg-[var(--primary)] px-4 py-2 text-[13px] font-medium text-white disabled:opacity-40" disabled={busy || !form.name.trim()} onClick={submit}>
          {busy ? '创建中…' : '创建'}
        </button>
      </div>
    </Modal>
  )
}

/* ---------------- 导入 zip ---------------- */
function ImportDialog({ onClose, onImported }: { onClose: () => void; onImported: (s: Skill | null) => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [category, setCategory] = useState('')
  const [tags, setTags] = useState('')
  const [overwrite, setOverwrite] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const submit = async () => {
    if (!file) return
    setBusy(true)
    setErr(null)
    try {
      const s = await skillsApi.importZip(file, { category, tags, overwrite })
      onImported(s)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '导入失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="导入技能 zip 包" onClose={onClose}>
      {err && <div className="mb-3 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3 py-2 text-[13px] text-[var(--danger)]">{err}</div>}
      <div className="rounded-lg border border-dashed border-[var(--line-strong)] bg-[var(--bg)] p-4 text-center">
        <input
          type="file"
          accept=".zip,application/zip"
          className="text-[13px]"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)}
        />
        <div className="mt-2 text-[12px] leading-relaxed text-[var(--muted)]">
          zip 内需含 <span className="mono">SKILL.md</span>（位于根目录或单一顶层目录内）；可选 scripts/、references/、assets/、_meta.json
        </div>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-3">
        <Field label="分类 category（可选）">
          <input className={inputCls} value={category} onChange={(e) => setCategory(e.target.value)} placeholder="如 金融数据" />
        </Field>
        <Field label="标签 tags（可选，逗号分隔）">
          <input className={inputCls} value={tags} onChange={(e) => setTags(e.target.value)} placeholder="东方财富, 金融" />
        </Field>
      </div>
      <label className="mt-3 flex items-center gap-2 text-[13px] text-[var(--ink-2)]">
        <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />
        覆盖同名技能（已存在时替换）
      </label>
      <div className="mt-4 flex justify-end gap-2">
        <button className="rounded-lg border border-[var(--line-strong)] px-4 py-2 text-[13px] text-[var(--ink-2)]" onClick={onClose}>取消</button>
        <button className="rounded-lg bg-[var(--primary)] px-4 py-2 text-[13px] font-medium text-white disabled:opacity-40" disabled={busy || !file} onClick={submit}>
          {busy ? '导入中…' : '导入'}
        </button>
      </div>
    </Modal>
  )
}

/* ---------------- 编辑元数据 ---------------- */
function EditDialog({ skill, onClose, onUpdated }: { skill: Skill; onClose: () => void; onUpdated: (s: Skill) => void }) {
  const [description, setDescription] = useState(skill.description ?? '')
  const [category, setCategory] = useState(skill.category ?? '')
  const [tagsText, setTagsText] = useState((skill.tags ?? []).join(', '))
  const [status, setStatus] = useState(skill.status || 'active')
  const [evidenceFusion, setEvidenceFusion] = useState(Boolean(skill.evidence_fusion))
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const submit = async () => {
    setBusy(true)
    setErr(null)
    try {
      const body: SkillUpdateBody = {
        description,
        category,
        tags: tagsText.split(/[,，]/).map((t) => t.trim()).filter(Boolean),
        status,
        evidence_fusion: evidenceFusion,
      }
      const s = await skillsApi.update(skill.id, body)
      onUpdated(s)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title={`编辑元数据 · ${skill.name}`} onClose={onClose}>
      {err && <div className="mb-3 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3 py-2 text-[13px] text-[var(--danger)]">{err}</div>}
      <Field label="描述 description">
        <textarea className={`${inputCls} h-[70px] resize-y py-2`} value={description} onChange={(e) => setDescription(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="分类 category">
          <input className={inputCls} value={category} onChange={(e) => setCategory(e.target.value)} />
        </Field>
        <Field label="标签 tags（逗号分隔）">
          <input className={inputCls} value={tagsText} onChange={(e) => setTagsText(e.target.value)} />
        </Field>
      </div>
      <Field label="状态">
        <select className={`${inputCls} cursor-pointer`} value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="active">active（启用）</option>
          <option value="disabled">disabled（停用）</option>
        </select>
      </Field>
      <Field label="证据融合">
        <select
          aria-label="证据融合"
          className={`${inputCls} cursor-pointer`}
          value={evidenceFusion ? 'merge' : 'keep'}
          onChange={(e) => setEvidenceFusion(e.target.value === 'merge')}
        >
          <option value="keep">完整保留原始结果</option>
          <option value="merge">参与证据融合</option>
        </select>
      </Field>
      <div className="mt-4 flex justify-end gap-2">
        <button className="rounded-lg border border-[var(--line-strong)] px-4 py-2 text-[13px] text-[var(--ink-2)]" onClick={onClose}>取消</button>
        <button className="rounded-lg bg-[var(--primary)] px-4 py-2 text-[13px] font-medium text-white disabled:opacity-40" disabled={busy} onClick={submit}>
          {busy ? '保存中…' : '保存'}
        </button>
      </div>
    </Modal>
  )
}

/* ---------------- 输出契约编辑 ---------------- */
function ContractDialog({ skill, onClose, onUpdated }: { skill: Skill; onClose: () => void; onUpdated: (s: Skill) => void }) {
  const [text, setText] = useState(skill.output_contract ? JSON.stringify(skill.output_contract, null, 2) : '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const submit = async () => {
    setErr(null)
    let contract: Record<string, unknown> | null = null
    if (text.trim()) {
      try {
        const parsed = JSON.parse(text)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('契约必须是 JSON 对象')
        }
        contract = parsed as Record<string, unknown>
      } catch (e) {
        setErr(`JSON 解析失败：${e instanceof Error ? e.message : String(e)}`)
        return
      }
    }
    setBusy(true)
    try {
      const s = await skillsApi.updateContract(skill.id, contract)
      onUpdated(s)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存契约失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title={`编辑输出契约 · ${skill.name}`} onClose={onClose}>
      {err && <div className="mb-3 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3 py-2 text-[13px] text-[var(--danger)]">{err}</div>}
      <div className="text-[12px] leading-relaxed text-[var(--muted)]">
        可选：声明 format(json/text)、schema、adapter(items_pointer/fields)；留空保存表示清除契约（走通用解析）。
      </div>
      <textarea
        className={`${inputCls} mono mt-3 h-[260px] resize-y py-2 text-[12px] leading-relaxed`}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={'{"format":"json","adapter":{"items_pointer":"/data/list","fields":{"title":"title","content":"content"}}}'}
      />
      <div className="mt-4 flex justify-end gap-2">
        <button className="rounded-lg border border-[var(--line-strong)] px-4 py-2 text-[13px] text-[var(--ink-2)]" onClick={onClose}>取消</button>
        <button className="rounded-lg bg-[var(--primary)] px-4 py-2 text-[13px] font-medium text-white disabled:opacity-40" disabled={busy} onClick={submit}>
          {busy ? '保存中…' : '保存契约'}
        </button>
      </div>
    </Modal>
  )
}

/* ---------------- 通用小组件 ---------------- */
const inputCls = 'mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] bg-white px-3 text-[13px] text-[var(--ink)] outline-none focus:border-[var(--primary)]'

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="mt-3">
      <label className="block text-[13px] font-medium text-[var(--ink-2)]">{label}</label>
      {children}
    </div>
  )
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="fixed inset-0 z-[60] grid place-items-center bg-black/30" onClick={onClose}>
      <div className="w-[min(560px,calc(100vw-3rem))] rounded-2xl bg-[var(--surface)] p-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-2 flex items-center gap-2">
          <span className="text-[15px] font-semibold">{title}</span>
          <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={onClose}>✕</button>
        </div>
        {children}
      </div>
    </div>
  )
}