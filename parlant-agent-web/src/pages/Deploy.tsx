/** 渠道部署（阶段5 §5.8 第一步：web widget）：当前 Agent 的部署实例管理。
 *
 * 每个部署实例 = 独立 public_key + 域名白名单 + 外观；业务方站点粘贴嵌入代码
 * （loader.js + data-key）即可接入。会话绑定当前 published 版本（版本×渠道
 * 部署矩阵为后续规划，见 docs/06-dev-process/06-发布与渠道部署设计.md）。
 */
import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { widgetsApi, type WidgetUpsertBody } from '../api/client'
import type { WidgetDeployment } from '../api/types'
import { useApp } from '../store/app'
import { agentInitial } from '../utils/agent'

const EMPTY_FORM: WidgetUpsertBody & { domainsText: string } = {
  name: '',
  allowed_domains: [],
  domainsText: '',
  appearance: { primary_color: '#4F46E5', title: '在线客服', subtitle: '通常几秒内回复', welcome: '你好，请问有什么可以帮你？', position: 'right' },
  enabled: true,
}

export default function Deploy() {
  const navigate = useNavigate()
  const { currentAgent } = useApp()
  const [items, setItems] = useState<WidgetDeployment[]>([])
  const [dialogOpen, setDialogOpen] = useState(false)
  const [editing, setEditing] = useState<WidgetDeployment | null>(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState<string | null>(null)

  const load = useCallback(() => {
    if (!currentAgent) return
    widgetsApi
      .list(currentAgent.agent_id)
      .then((r) => setItems(r.deployments))
      .catch((e) => setError(e instanceof Error ? e.message : '加载失败'))
  }, [currentAgent])

  useEffect(() => { load() }, [load])

  const openCreate = () => {
    setEditing(null)
    setForm(EMPTY_FORM)
    setDialogOpen(true)
  }
  const openEdit = (d: WidgetDeployment) => {
    setEditing(d)
    setForm({
      name: d.name,
      allowed_domains: d.allowed_domains,
      domainsText: d.allowed_domains.join('\n'),
      appearance: { ...EMPTY_FORM.appearance, ...d.appearance },
      enabled: d.enabled,
    })
    setDialogOpen(true)
  }

  const save = async () => {
    if (!currentAgent || !form.name.trim()) return
    setError(null)
    const body: WidgetUpsertBody = {
      name: form.name.trim(),
      allowed_domains: form.domainsText.split('\n').map((s) => s.trim()).filter(Boolean),
      appearance: form.appearance,
      enabled: form.enabled,
    }
    try {
      if (editing) await widgetsApi.update(currentAgent.agent_id, editing.deployment_id, body)
      else await widgetsApi.create(currentAgent.agent_id, body)
      setDialogOpen(false)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存失败')
    }
  }

  const toggle = async (d: WidgetDeployment) => {
    if (!currentAgent) return
    try {
      await widgetsApi.update(currentAgent.agent_id, d.deployment_id, {
        name: d.name, allowed_domains: d.allowed_domains, appearance: d.appearance, enabled: !d.enabled,
      })
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败')
    }
  }

  const remove = async (d: WidgetDeployment) => {
    if (!currentAgent) return
    if (!window.confirm(`删除部署实例「${d.name}」？已嵌入该 key 的站点将立即不可用。`)) return
    try {
      await widgetsApi.remove(currentAgent.agent_id, d.deployment_id)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败')
    }
  }

  const copy = (text: string, tag: string) => {
    navigator.clipboard.writeText(text).then(() => {
      setCopied(tag)
      setTimeout(() => setCopied(null), 1500)
    })
  }

  if (!currentAgent) {
    return <div className="grid h-screen place-items-center text-[14px] text-[var(--muted)]">请先在侧栏选择 Agent</div>
  }

  return (
    <div className="flex h-screen min-w-0 flex-col">
      {/* topbar */}
      <div className="flex h-[56px] flex-none items-center gap-3 border-b border-[var(--line)] bg-[var(--surface)] px-4">
        <div className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--primary-weak)] text-[14px] font-semibold text-[var(--primary)]">
          {agentInitial(currentAgent)}
        </div>
        <div>
          <div className="text-[14px] font-semibold">渠道部署</div>
          <div className="mono text-[12px] text-[var(--muted)]">{currentAgent.agent_id}</div>
        </div>
      </div>

      {error && (
        <div className="mx-auto mt-3 flex w-[min(880px,calc(100%-2rem))] items-center gap-2 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3.5 py-2.5 text-[13px] text-[var(--danger)]">
          <span className="h-1.5 w-1.5 flex-none rounded-full bg-[var(--danger)]" />
          {error}
          <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setError(null)}>✕</button>
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto bg-[var(--surface)] p-6">
        <div className="mx-auto max-w-[880px]">
          {/* 渠道总览：横向卡片（替代左侧菜单） */}
          <div className="mb-5 grid grid-cols-3 gap-3">
            <button
              className="flex cursor-pointer flex-col gap-1 rounded-xl border border-[var(--primary-line)] bg-[var(--surface)] p-4 text-left transition hover:shadow-sm"
              onClick={() => document.getElementById('channel-widget')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
            >
              <div className="flex items-center gap-2">
                <span className="text-[14px] font-semibold">Web Widget</span>
                <span
                  className={`ml-auto inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                    items.length
                      ? 'bg-[var(--success-weak)] text-[var(--success)]'
                      : 'bg-[var(--bg)] text-[var(--muted)]'
                  }`}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${items.length ? 'bg-[var(--success)]' : 'bg-[var(--muted)]'}`} />
                  {items.length ? '已接入' : '未部署'}
                </span>
              </div>
              <div className="text-[12px] text-[var(--muted)]">业务站点挂一段 script，访客气泡对话</div>
              <div className="mt-1 text-[12px] text-[var(--ink-2)]">
                {items.length} 个部署实例 · {items.filter((d) => d.enabled).length} 个已启用
              </div>
            </button>
            <div className="flex flex-col gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] p-4 opacity-80">
              <div className="flex items-center gap-2">
                <span className="text-[14px] font-semibold">钉钉机器人</span>
                <span className="ml-auto rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">即将支持</span>
              </div>
              <div className="text-[12px] text-[var(--muted)]">钉钉开放平台机器人 · 事件订阅</div>
            </div>
            <div className="flex flex-col gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] p-4 opacity-80">
              <div className="flex items-center gap-2">
                <span className="text-[14px] font-semibold">飞书机器人</span>
                <span className="ml-auto rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">即将支持</span>
              </div>
              <div className="text-[12px] text-[var(--muted)]">飞书事件订阅 + 机器人消息 API</div>
            </div>
          </div>

          {/* 实例区头 */}
          <div id="channel-widget" className="scroll-mt-4 mb-4 flex items-center gap-2">
            <span className="text-[14px] font-semibold">Web Widget 部署实例</span>
            <span className="text-[12px] text-[var(--muted)]">会话绑定当前已发布版本</span>
            <button
              className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-md bg-[var(--primary)] px-3.5 text-[13px] font-medium text-white hover:opacity-90"
              onClick={openCreate}
            >
              ＋ 新建部署实例
            </button>
          </div>
          {/* 接入指引 */}
          <div className="mb-5 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-5 py-4">
            <div className="text-[14px] font-semibold">如何接入业务站点</div>
            <div className="mt-2 grid grid-cols-3 gap-3 text-[13px] leading-relaxed text-[var(--ink-2)]">
              <div><b className="text-[var(--primary)]">1.</b> 新建部署实例，配置域名白名单与外观</div>
              <div><b className="text-[var(--primary)]">2.</b> 复制嵌入代码（含该实例的 pk_ key）</div>
              <div><b className="text-[var(--primary)]">3.</b> 粘贴到站点 <code className="rounded bg-[var(--bg)] px-1">{'</body>'}</code> 前，替换 user-id 为登录用户标识</div>
            </div>
          </div>

          {/* 实例列表 */}
          {!items.length && (
            <div className="rounded-xl border border-dashed border-[var(--line-strong)] py-16 text-center text-[14px] text-[var(--muted)]">
              还没有部署实例——点右上「新建 web widget 部署」开始
            </div>
          )}
          {items.map((d) => (
            <div key={d.deployment_id} className="mb-3 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-5 py-4">
              <div className="flex items-center gap-2.5">
                <span className="inline-block h-3 w-3 flex-none rounded-full border border-[var(--line)]" style={{ background: d.appearance?.primary_color || '#4F46E5' }} />
                <span className="text-[14px] font-semibold">{d.name}</span>
                <span className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${d.enabled ? 'bg-[var(--success-weak)] text-[var(--success)]' : 'bg-[var(--bg)] text-[var(--muted)]'}`}>
                  {d.enabled ? '已启用' : '已停用'}
                </span>
                <span className="mono text-[12px] text-[var(--muted)]">{d.deployment_id}</span>
                <div className="ml-auto flex items-center gap-1.5">
                  <button className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[12px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={() => toggle(d)}>
                    {d.enabled ? '停用' : '启用'}
                  </button>
                  <button className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[12px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={() => openEdit(d)}>
                    编辑
                  </button>
                  <button className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[12px] text-[var(--danger)] hover:bg-[#FEF2F2]" onClick={() => remove(d)}>
                    删除
                  </button>
                </div>
              </div>
              <div className="mt-2.5 grid grid-cols-[88px_1fr] gap-y-1.5 text-[13px]">
                <span className="text-[var(--muted)]">渠道 Key</span>
                <span className="flex items-center gap-2">
                  <code className="mono rounded bg-[var(--bg)] px-1.5 py-0.5 text-[12px]">{d.public_key}</code>
                  <button className="text-[12px] text-[var(--primary)] hover:underline" onClick={() => copy(d.public_key, `k-${d.deployment_id}`)}>
                    {copied === `k-${d.deployment_id}` ? '已复制' : '复制'}
                  </button>
                </span>
                <span className="text-[var(--muted)]">域名白名单</span>
                <span className="text-[var(--ink-2)]">
                  {d.allowed_domains.length ? d.allowed_domains.join('、') : <span className="text-[var(--warning)]">未限制（任何站点可嵌入，建议配置）</span>}
                </span>
                <span className="text-[var(--muted)]">嵌入代码</span>
                <span>
                  <pre className="mono overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--bg)] p-2.5 text-[12px] leading-relaxed text-[var(--ink-2)]">{d.embed_code}</pre>
                  <button className="mt-1 text-[12px] text-[var(--primary)] hover:underline" onClick={() => copy(d.embed_code || '', `e-${d.deployment_id}`)}>
                    {copied === `e-${d.deployment_id}` ? '✓ 已复制' : '复制嵌入代码'}
                  </button>
                  <button
                    className="mt-1 ml-3 text-[12px] text-[var(--primary)] hover:underline"
                    onClick={() => window.open(`/widget/demo.html?key=${encodeURIComponent(d.public_key)}&user=demo-user`, '_blank')}
                  >
                    预览（打开 demo 页试聊）
                  </button>
                </span>
                <span className="text-[var(--muted)]">使用情况</span>
                <span className="text-[var(--ink-2)]">
                  {(d.session_count ?? 0)} 个会话
                  {d.last_session_at && ` · 最近活跃 ${new Date(d.last_session_at).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })}`}
                  <button
                    className="ml-2 text-[12px] text-[var(--primary)] hover:underline"
                    onClick={() => navigate('/obs?source=web_widget')}
                  >
                    查看会话 →
                  </button>
                </span>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* 新建/编辑对话框 */}
      {dialogOpen && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/30" onClick={() => setDialogOpen(false)}>
          <div className="w-[520px] rounded-2xl bg-[var(--surface)] p-6 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="text-[16px] font-semibold">{editing ? '编辑部署实例' : '新建 web widget 部署'}</div>

            <label className="mt-4 block text-[13px] font-medium text-[var(--ink-2)]">名称 *</label>
            <input
              className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[14px] outline-none focus:border-[var(--primary)]"
              placeholder="如：官网客服 / App 内嵌版"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />

            <label className="mt-3 block text-[13px] font-medium text-[var(--ink-2)]">
              域名白名单（每行一个，支持 *.example.com；<span className="text-[var(--warning)]">留空 = 不限制，生产环境建议配置</span>）
            </label>
            <textarea
              className="mt-1 h-20 w-full resize-none rounded-lg border border-[var(--line-strong)] px-3 py-2 text-[13px] outline-none focus:border-[var(--primary)]"
              placeholder={'www.example.com\n*.example.com\nlocalhost'}
              value={form.domainsText}
              onChange={(e) => setForm({ ...form, domainsText: e.target.value })}
            />

            <div className="mt-3 grid grid-cols-2 gap-3">
              <div>
                <label className="block text-[13px] font-medium text-[var(--ink-2)]">主色</label>
                <div className="mt-1 flex items-center gap-2">
                  <input
                    type="color"
                    className="h-9 w-12 cursor-pointer rounded border border-[var(--line-strong)]"
                    value={form.appearance?.primary_color || '#4F46E5'}
                    onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, primary_color: e.target.value } })}
                  />
                  <code className="mono text-[12px] text-[var(--muted)]">{form.appearance?.primary_color}</code>
                </div>
              </div>
              <div>
                <label className="block text-[13px] font-medium text-[var(--ink-2)]">气泡位置</label>
                <select
                  className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-2 text-[14px] outline-none"
                  value={form.appearance?.position || 'right'}
                  onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, position: e.target.value as 'right' | 'left' } })}
                >
                  <option value="right">右下角</option>
                  <option value="left">左下角</option>
                </select>
              </div>
            </div>

            <div className="mt-3 grid grid-cols-2 gap-3">
              <div>
                <label className="block text-[13px] font-medium text-[var(--ink-2)]">面板标题</label>
                <input
                  className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[14px] outline-none focus:border-[var(--primary)]"
                  value={form.appearance?.title || ''}
                  onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, title: e.target.value } })}
                />
              </div>
              <div>
                <label className="block text-[13px] font-medium text-[var(--ink-2)]">副标题</label>
                <input
                  className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[14px] outline-none focus:border-[var(--primary)]"
                  value={form.appearance?.subtitle || ''}
                  onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, subtitle: e.target.value } })}
                />
              </div>
            </div>

            <label className="mt-3 block text-[13px] font-medium text-[var(--ink-2)]">欢迎语（新会话首条，仅前端展示）</label>
            <input
              className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[14px] outline-none focus:border-[var(--primary)]"
              value={form.appearance?.welcome || ''}
              onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, welcome: e.target.value } })}
            />

            <div className="mt-5 flex justify-end gap-2">
              <button className="rounded-lg border border-[var(--line-strong)] px-4 py-2 text-[13px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={() => setDialogOpen(false)}>
                取消
              </button>
              <button
                className="rounded-lg bg-[var(--primary)] px-4 py-2 text-[13px] font-medium text-white hover:opacity-90 disabled:opacity-40"
                disabled={!form.name.trim()}
                onClick={save}
              >
                {editing ? '保存' : '创建'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
