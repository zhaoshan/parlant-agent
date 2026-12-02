/** 渠道部署（阶段5 §5.8 第一步：web widget）：当前 Agent 的部署实例管理。
 *
 * 每个部署实例 = 独立 public_key + 域名白名单 + 外观；业务方站点粘贴嵌入代码
 * （loader.js + data-key）即可接入。会话绑定当前 published 版本（版本×渠道
 * 部署矩阵为后续规划，见 docs/06-dev-process/06-发布与渠道部署设计.md）。
 */
import { useCallback, useEffect, useState } from 'react'
import { widgetsApi, type WidgetUpsertBody } from '../api/client'
import type { WidgetDeployment } from '../api/types'
import { useApp } from '../store/app'
import { agentInitial } from '../utils/agent'

/** 渠道清单：web_widget 已落地；钉钉/飞书为阶段5 §5.8 后续项（先占位菜单，布局就位） */
const CHANNELS = [
  { key: 'widget', label: 'Web Widget', en: 'Web Widget', tip: '业务站点挂一段 script，访客气泡对话', ready: true },
  { key: 'dingtalk', label: '钉钉机器人', en: 'DingTalk Bot', tip: '钉钉开放平台机器人 webhook / 事件订阅（规划见 plan/阶段5 §5.8）', ready: false },
  { key: 'feishu', label: '飞书机器人', en: 'Feishu Bot', tip: '飞书事件订阅 + 机器人消息 API（规划见 plan/阶段5 §5.8）', ready: false },
] as const
type ChannelKey = (typeof CHANNELS)[number]['key']

const EMPTY_FORM: WidgetUpsertBody & { domainsText: string } = {
  name: '',
  allowed_domains: [],
  domainsText: '',
  appearance: { primary_color: '#4F46E5', title: '在线客服', subtitle: '通常几秒内回复', welcome: '你好，请问有什么可以帮你？', position: 'right' },
  enabled: true,
}

export default function Deploy() {
  const { currentAgent } = useApp()
  const [channel, setChannel] = useState<ChannelKey>('widget')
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
    return <div className="grid h-screen place-items-center text-[13px] text-[var(--muted)]">请先在侧栏选择 Agent</div>
  }

  return (
    <div className="flex h-screen min-w-0 flex-col">
      {/* topbar */}
      <div className="flex h-[52px] flex-none items-center gap-3 border-b border-[var(--line)] bg-[var(--surface)] px-4">
        <div className="grid h-7 w-7 place-items-center rounded-lg bg-[var(--primary-weak)] text-[13px] font-semibold text-[var(--primary)]">
          {agentInitial(currentAgent)}
        </div>
        <div>
          <div className="text-[13px] font-semibold">渠道部署</div>
          <div className="mono text-[11px] text-[var(--muted)]">{currentAgent.agent_id}</div>
        </div>
      </div>

      {error && (
        <div className="mx-auto mt-3 flex w-[min(880px,calc(100%-2rem))] items-center gap-2 rounded-lg border border-[#F3C2C2] bg-[#FEF2F2] px-3.5 py-2.5 text-[12px] text-[var(--danger)]">
          <span className="h-1.5 w-1.5 flex-none rounded-full bg-[var(--danger)]" />
          {error}
          <button className="ml-auto text-[var(--muted)] hover:text-[var(--ink)]" onClick={() => setError(null)}>✕</button>
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        {/* 渠道导航（与 Agent 构建页组件导航同款式） */}
        <nav className="w-[196px] flex-none overflow-y-auto border-r border-[var(--line)] bg-[var(--surface)] p-2">
          <div className="px-2.5 pb-1 pt-2.5 text-[10.5px] text-[var(--muted)]">接入渠道</div>
          {CHANNELS.map((c) => (
            <div
              key={c.key}
              title={`${c.label} · ${c.en} — ${c.tip}`}
              className={`flex cursor-pointer items-center gap-2 whitespace-nowrap rounded-md px-2.5 py-1.5 text-[12.5px] ${
                channel === c.key ? 'bg-[var(--primary-weak)] font-medium text-[var(--primary)]' : 'text-[var(--ink-2)] hover:bg-[#F1F5F9]'
              }`}
              onClick={() => setChannel(c.key)}
            >
              {c.label}
              {!c.ready && (
                <span className="ml-auto rounded bg-[var(--bg)] px-1 py-0.5 text-[9.5px] text-[var(--muted)]">即将支持</span>
              )}
            </div>
          ))}
        </nav>

        {channel !== 'widget' ? (
          <div className="flex min-w-0 flex-1 items-center justify-center bg-[var(--bg)]">
            <div className="text-center">
              <div className="text-[14px] font-medium text-[var(--ink-2)]">{CHANNELS.find((c) => c.key === channel)?.label}</div>
              <div className="mt-1.5 text-[12px] text-[var(--muted)]">{CHANNELS.find((c) => c.key === channel)?.tip}</div>
            </div>
          </div>
        ) : (
        <div className="min-w-0 flex-1 overflow-y-auto bg-[var(--bg)] p-6">
        <div className="mx-auto max-w-[880px]">
          {/* 实例区头 */}
          <div className="mb-4 flex items-center gap-2">
            <span className="text-[13.5px] font-semibold">Web Widget 部署实例</span>
            <span className="text-[11.5px] text-[var(--muted)]">会话绑定当前已发布版本</span>
            <button
              className="ml-auto inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--primary)] px-3.5 text-[12.5px] font-medium text-white hover:opacity-90"
              onClick={openCreate}
            >
              ＋ 新建部署实例
            </button>
          </div>
          {/* 接入指引 */}
          <div className="mb-5 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-5 py-4">
            <div className="text-[13px] font-semibold">如何接入业务站点</div>
            <div className="mt-2 grid grid-cols-3 gap-3 text-[12px] leading-relaxed text-[var(--ink-2)]">
              <div><b className="text-[var(--primary)]">1.</b> 新建部署实例，配置域名白名单与外观</div>
              <div><b className="text-[var(--primary)]">2.</b> 复制嵌入代码（含该实例的 pk_ key）</div>
              <div><b className="text-[var(--primary)]">3.</b> 粘贴到站点 <code className="rounded bg-[var(--bg)] px-1">{'</body>'}</code> 前，替换 user-id 为登录用户标识</div>
            </div>
          </div>

          {/* 实例列表 */}
          {!items.length && (
            <div className="rounded-xl border border-dashed border-[var(--line-strong)] py-16 text-center text-[13px] text-[var(--muted)]">
              还没有部署实例——点右上「新建 web widget 部署」开始
            </div>
          )}
          {items.map((d) => (
            <div key={d.deployment_id} className="mb-3 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-5 py-4">
              <div className="flex items-center gap-2.5">
                <span className="inline-block h-3 w-3 flex-none rounded-full border border-[var(--line)]" style={{ background: d.appearance?.primary_color || '#4F46E5' }} />
                <span className="text-[13.5px] font-semibold">{d.name}</span>
                <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${d.enabled ? 'bg-[var(--success-weak)] text-[var(--success)]' : 'bg-[var(--bg)] text-[var(--muted)]'}`}>
                  {d.enabled ? '已启用' : '已停用'}
                </span>
                <span className="mono text-[11px] text-[var(--muted)]">{d.deployment_id}</span>
                <div className="ml-auto flex items-center gap-1.5">
                  <button className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[11.5px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={() => toggle(d)}>
                    {d.enabled ? '停用' : '启用'}
                  </button>
                  <button className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[11.5px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={() => openEdit(d)}>
                    编辑
                  </button>
                  <button className="rounded-md border border-[var(--line-strong)] px-2.5 py-1 text-[11.5px] text-[var(--danger)] hover:bg-[#FEF2F2]" onClick={() => remove(d)}>
                    删除
                  </button>
                </div>
              </div>
              <div className="mt-2.5 grid grid-cols-[88px_1fr] gap-y-1.5 text-[12px]">
                <span className="text-[var(--muted)]">渠道 Key</span>
                <span className="flex items-center gap-2">
                  <code className="mono rounded bg-[var(--bg)] px-1.5 py-0.5 text-[11px]">{d.public_key}</code>
                  <button className="text-[11px] text-[var(--primary)] hover:underline" onClick={() => copy(d.public_key, `k-${d.deployment_id}`)}>
                    {copied === `k-${d.deployment_id}` ? '已复制' : '复制'}
                  </button>
                </span>
                <span className="text-[var(--muted)]">域名白名单</span>
                <span className="text-[var(--ink-2)]">
                  {d.allowed_domains.length ? d.allowed_domains.join('、') : <span className="text-[var(--warning)]">未限制（任何站点可嵌入，建议配置）</span>}
                </span>
                <span className="text-[var(--muted)]">嵌入代码</span>
                <span>
                  <pre className="mono overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--bg)] p-2.5 text-[11px] leading-relaxed text-[var(--ink-2)]">{d.embed_code}</pre>
                  <button className="mt-1 text-[11px] text-[var(--primary)] hover:underline" onClick={() => copy(d.embed_code || '', `e-${d.deployment_id}`)}>
                    {copied === `e-${d.deployment_id}` ? '✓ 已复制' : '复制嵌入代码'}
                  </button>
                </span>
              </div>
            </div>
          ))}
        </div>
        </div>
        )}
      </div>

      {/* 新建/编辑对话框 */}
      {dialogOpen && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/30" onClick={() => setDialogOpen(false)}>
          <div className="w-[520px] rounded-2xl bg-[var(--surface)] p-6 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="text-[15px] font-semibold">{editing ? '编辑部署实例' : '新建 web widget 部署'}</div>

            <label className="mt-4 block text-[12px] font-medium text-[var(--ink-2)]">名称 *</label>
            <input
              className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[13px] outline-none focus:border-[var(--primary)]"
              placeholder="如：官网客服 / App 内嵌版"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />

            <label className="mt-3 block text-[12px] font-medium text-[var(--ink-2)]">
              域名白名单（每行一个，支持 *.example.com；<span className="text-[var(--warning)]">留空 = 不限制，生产环境建议配置</span>）
            </label>
            <textarea
              className="mt-1 h-20 w-full resize-none rounded-lg border border-[var(--line-strong)] px-3 py-2 text-[12.5px] outline-none focus:border-[var(--primary)]"
              placeholder={'www.example.com\n*.example.com\nlocalhost'}
              value={form.domainsText}
              onChange={(e) => setForm({ ...form, domainsText: e.target.value })}
            />

            <div className="mt-3 grid grid-cols-2 gap-3">
              <div>
                <label className="block text-[12px] font-medium text-[var(--ink-2)]">主色</label>
                <div className="mt-1 flex items-center gap-2">
                  <input
                    type="color"
                    className="h-9 w-12 cursor-pointer rounded border border-[var(--line-strong)]"
                    value={form.appearance?.primary_color || '#4F46E5'}
                    onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, primary_color: e.target.value } })}
                  />
                  <code className="mono text-[11.5px] text-[var(--muted)]">{form.appearance?.primary_color}</code>
                </div>
              </div>
              <div>
                <label className="block text-[12px] font-medium text-[var(--ink-2)]">气泡位置</label>
                <select
                  className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-2 text-[13px] outline-none"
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
                <label className="block text-[12px] font-medium text-[var(--ink-2)]">面板标题</label>
                <input
                  className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[13px] outline-none focus:border-[var(--primary)]"
                  value={form.appearance?.title || ''}
                  onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, title: e.target.value } })}
                />
              </div>
              <div>
                <label className="block text-[12px] font-medium text-[var(--ink-2)]">副标题</label>
                <input
                  className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[13px] outline-none focus:border-[var(--primary)]"
                  value={form.appearance?.subtitle || ''}
                  onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, subtitle: e.target.value } })}
                />
              </div>
            </div>

            <label className="mt-3 block text-[12px] font-medium text-[var(--ink-2)]">欢迎语（新会话首条，仅前端展示）</label>
            <input
              className="mt-1 h-9 w-full rounded-lg border border-[var(--line-strong)] px-3 text-[13px] outline-none focus:border-[var(--primary)]"
              value={form.appearance?.welcome || ''}
              onChange={(e) => setForm({ ...form, appearance: { ...form.appearance, welcome: e.target.value } })}
            />

            <div className="mt-5 flex justify-end gap-2">
              <button className="rounded-lg border border-[var(--line-strong)] px-4 py-2 text-[12.5px] text-[var(--ink-2)] hover:bg-[#F1F5F9]" onClick={() => setDialogOpen(false)}>
                取消
              </button>
              <button
                className="rounded-lg bg-[var(--primary)] px-4 py-2 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-40"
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
