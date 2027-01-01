import { Children, isValidElement, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { connectSettingsCard } from '../src/client/SettingsCard.tsx'
import { SettingsForm } from '../src/client/SettingsForm.tsx'
import type { SettingsFormProps } from '../src/client/SettingsForm.tsx'
import { NS, SETTINGS_SAVED, WRITE_CONFIRMATION } from '../src/client/settings.ts'
import { RESTORE, planSettings } from '../src/client/settings-scope.ts'
import type { ScopeSnapshot, SettingsOp, SettingsScopeLike } from '../src/client/settings-scope.ts'
import { buildSettingsPayload, resolveSettingsLayers } from '../src/route-settings.ts'
import type { SettingsKey, SettingsValue } from '../src/settings-validation.ts'

function snapshot(overrides: Partial<ScopeSnapshot> = {}): ScopeSnapshot {
  const base = { catchupMode: 'write', recallLimit: 5, recallInstructions: true, recallMinQueryChars: 6 }
  const user = { catchupMode: 'check', recallInstructions: false, recallMinQueryChars: 0 }
  return { status: 'ready', writable: true, revision: 0, value: { ...base, ...user }, base, user, ...overrides }
}

function mount(initial = snapshot()) {
  let current = initial
  const listeners = new Set<() => void>()
  const publish = (changes: Partial<ScopeSnapshot>) => {
    current = { ...current, ...changes }
    listeners.forEach((listener) => listener())
  }
  const accept = (ops: SettingsOp[], revision: number) => {
    const user = { ...current.user }
    for (const change of ops) {
      const [key] = change.path
      if (change.op === 'unset') delete user[key]
      else user[key] = change.value
    }
    publish({ value: { ...current.base, ...user }, user, revision: revision + 1 })
  }
  const set = vi.fn(async (key: SettingsKey, value: SettingsValue, revision: number) => {
    accept([{ op: 'set', path: [key], value }], revision)
  })
  const unset = vi.fn(async (key: SettingsKey, revision: number) => {
    accept([{ op: 'unset', path: [key] }], revision)
  })
  const mutate = vi.fn(async (ops: SettingsOp[], revision: number) => accept(ops, revision))
  const scope: SettingsScopeLike = {
    getSnapshot: () => current, set, unset, mutate,
    subscribe(listener) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
  }
  const bind = vi.fn(() => scope)
  const render = vi.fn<(view: SettingsFormProps | string) => void>()
  const close = connectSettingsCard({ bind }, render)!
  const view = () => render.mock.lastCall![0]
  const form = () => {
    const latest = view()
    if (typeof latest === 'string') throw new Error('expected the settings form')
    return latest
  }
  const restore = (key: SettingsKey) => form().restore(form().fields.find((field) => field.key === key)!)
  return { bind, scope, render, close, listeners, publish, form, view, restore, set, unset, mutate }
}

afterEach(() => vi.unstubAllGlobals())

interface FormElement {
  children?: ReactNode
  'aria-label'?: string
  disabled?: boolean
  value?: string
  checked?: boolean
  open?: boolean
  ref?: (node: { open: boolean }) => void
  onChange?: (event: { target: { value: string } }) => void
}

function elements(node: ReactNode, tag: string): FormElement[] {
  return Children.toArray(node).flatMap(child => {
    if (!isValidElement<FormElement>(child)) return []
    return child.type === tag ? [child.props] : elements(child.props.children, tag)
  })
}

function text(node: ReactNode): string {
  return Children.toArray(node).map(child => isValidElement<FormElement>(child) ? text(child.props.children) : child).join('')
}

describe('settings card disclosure', () => {
  it('shows the effective modes without promising autonomous execution or writing any settings', async () => {
    const layers = resolveSettingsLayers({}, { env: {} })
    const card = mount(snapshot({ ...layers, user: {} }))
    const form = SettingsForm(card.form())
    expect(text(form)).toContain('当前有效配置：补跑自动执行 · 召回按需')
    expect(text(form)).not.toMatch(/无需配置|默认自主运行|正在自主运行/)
    expect(text(form)).toContain('记忆库未连接')
    const modes = elements(form, 'select')
    expect(modes.map(mode => [mode['aria-label'], mode.value])).toEqual([['到期补跑', 'write'], ['自动召回', 'auto']])
    expect(modes.map(mode => elements(mode.children, 'option').map(option => [option.value, option.children]))).toEqual([
      [['write', '自动执行'], ['check', '仅检查']], [['auto', '按需'], ['always', '每个合格轮次'], ['off', '关闭']],
    ])
    const groups = elements(form, 'details')
    expect(groups).toHaveLength(3)
    expect(groups.every(group => !group.open && !group.ref && !elements(group.children, 'select').length)).toBe(true)
    expect(groups.map(group => elements(group.children, 'input').map(input => input['aria-label']))).toEqual([
      ['最短查询长度', '注入使用规则'], ['每次召回条数', '召回字符上限', '召回超时（毫秒）'],
      ['记忆库路径', '提交前缀', 'Python 可执行文件', 'Core 路径'],
    ])
    expect(elements(form, 'input')).toHaveLength(9)
    expect(elements(form, 'summary').map(item => text(item.children))).toEqual([
      expect.stringMatching(/召回行为.*6 字符.*附带规则/), expect.stringMatching(/召回预算.*5 条.*1600 字符.*8 秒/),
      expect.stringContaining('库、来源与运行环境'),
    ])
    expect(elements(form, 'button')).toMatchObject([{ children: '保存设置', disabled: true }])
    await card.form().save()
    expect(card.set).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.mutate).not.toHaveBeenCalled()
  })

  it('S05 distinguishes same-value overrides from evidence that a scheduler is running', () => {
    const value = { vaultPath: '/vault', catchupMode: 'write', recall: 'auto' }
    const card = mount(snapshot({ value, base: value, user: { catchupMode: 'write', recall: 'auto' } }))
    const content = text(SettingsForm(card.form()))
    expect(content).toContain('当前有效配置：补跑自动执行 · 召回按需')
    expect(content).toContain('到期补跑已覆盖')
    expect(content).toContain('自动召回已覆盖')
    expect(content).not.toMatch(/默认|自主运行|调度已启动|无需配置|已覆盖 · 已覆盖/)
    expect(card.set).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.mutate).not.toHaveBeenCalled()
  })

  it.each([
    [undefined, '覆盖情况未知（宿主未完整上报）'], [{}, '未覆盖'], [{ recallLimit: 5 }, '未覆盖'],
    [{ agentName: 'desk', recallLimit: 5 }, '1 项已覆盖'],
    [{ agentName: 'desk', pythonPath: undefined }, '1 项已覆盖 · 其余覆盖情况未知（宿主未完整上报）'],
  ] as const)('S32 counts only confirmed environment overrides: %j', (user, expected) => {
    const value = { vaultPath: '/vault', agentName: 'desk', pythonPath: 'python', corePath: '/core', recallLimit: 5 }
    const card = mount(snapshot({ value, base: value, user }))
    const before = structuredClone(card.scope.getSnapshot())
    const summary = () => text(elements(SettingsForm(card.form()), 'summary').at(-1)!.children)
    expect(summary()).toBe(`库、来源与运行环境${expected}`)
    card.form().change('vaultPath', '/draft')
    if (user && 'agentName' in user) card.restore('agentName')
    expect(summary()).toBe(`库、来源与运行环境未保存 · ${expected}`)
    expect(summary()).not.toContain('自动值')
    expect(card.scope.getSnapshot()).toEqual(before)
    expect(card.set).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.mutate).not.toHaveBeenCalled()
  })

  it.each(['核心配置文件', '内置默认', '未命中', '不可判别'] as const)('T25 shows only a current, allowlisted source: %s', source => {
    const card = mount(snapshot({ value: { vaultPath: '/vault' }, user: {},
      sources: { revision: 0, fields: { vaultPath: source } } }))
    expect(card.form().fields[0]).toMatchObject({ source, overridden: false })
    expect(text(SettingsForm(card.form()))).toContain(source)
    card.publish({ revision: 1 })
    expect(card.form().fields[0].source).toBe('来源未知')
    card.close()
  })

  it('S19 stops displaying a reported source when the host revision advances', () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const card = mount(snapshot({ value: { agentName: 'desk' }, user: undefined,
      sources: { revision: 0, fields: { agentName: 'profile' } } }))
    expect(text(SettingsForm(card.form()))).toContain('提交前缀profile')
    card.publish({ revision: 1 })
    const content = text(SettingsForm(card.form()))
    expect(content).toContain('提交前缀来源未知（缺少当前版本的来源记录）')
    expect(content).toContain('覆盖情况未知（宿主未完整上报）')
    expect(content).not.toContain('profile')
    expect(fetch).not.toHaveBeenCalled()
  })

  it('keeps inactive recall settings and the saved policy distinct from unsaved edits', async () => {
    const { value, base } = snapshot()
    const card = mount(snapshot({ value: { ...value, recall: 'always' }, base: { ...base, recall: 'always' } }))
    const form = SettingsForm(card.form())
    expect(text(form)).toContain('当前有效配置：补跑仅检查 · 召回每个合格轮次')
    expect(text(form)).toContain('最短 0 字符 · 不附带规则')
    elements(form, 'select')[1].onChange!({ target: { value: 'off' } })
    const edited = SettingsForm(card.form())
    expect(text(edited)).toContain('当前有效配置：补跑仅检查 · 召回每个合格轮次')
    expect(elements(edited, 'summary').map(item => text(item.children))).toEqual([
      expect.stringContaining('未保存 · 召回已关闭，保留原值'), expect.stringContaining('未保存 · 召回已关闭，保留原值'),
    ])
    expect(elements(edited, 'input')).toMatchObject([{ value: '0' }, { checked: false }, { value: '5' }])
    expect(card.set).not.toHaveBeenCalled()
    await card.form().save()
    expect(card.set).toHaveBeenCalledExactlyOnceWith('recall', 'off', 0)
    expect(card.mutate).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    expect(text(SettingsForm(card.form()))).toContain('当前有效配置：补跑仅检查 · 召回关闭')
  })

  it('labels unsaved edits and discloses invalid host values', () => {
    const { base } = resolveSettingsLayers({}, { env: { UNIFIED_MEMORY_VAULT: '/vault' } })
    const card = mount(snapshot({ base, value: { ...base, recallLimit: 21 }, user: { recallLimit: 21 } }))
    const form = SettingsForm(card.form())
    expect(text(form)).not.toContain('记忆库未连接')
    expect(text(form)).not.toContain('无需配置')
    expect(text(elements(form, 'summary')[1].children)).toContain('请检查输入')
    const budget = { open: false }
    elements(form, 'details')[1].ref?.(budget)
    expect(budget.open).toBe(true)
    card.form().change('recallLimit', '7')
    const edited = SettingsForm(card.form())
    expect(text(edited)).toContain('更改尚未保存')
    expect(text(edited)).not.toContain('无需配置')
    expect(text(elements(edited, 'summary')[1].children)).toContain('未保存 · 最多 7 条')
    expect(elements(edited, 'details')[1].ref).toBeUndefined()
  })

  it('omits missing groups and write actions on a partial read-only host', () => {
    const card = mount(snapshot({ writable: false, value: { recallTimeoutMs: 1500 }, user: { recallTimeoutMs: 1500 } }))
    const form = SettingsForm(card.form())
    expect(elements(form, 'details')).toHaveLength(1)
    expect(text(form)).toContain('1.5 秒')
    expect(text(form)).not.toContain('自动执行')
    expect(elements(form, 'select')).toEqual([])
    expect(elements(form, 'input')).toMatchObject([{ disabled: true, value: '1500' }])
    expect(elements(form, 'button')).toEqual([])
  })

  it('does not offer a host fallback as a verified automatic value after a runtime failure', async () => {
    const card = mount(snapshot({ runtimeStatus: 'unverified' }))
    const form = SettingsForm(card.form())
    expect(text(form)).toContain('运行值与来源未核实')
    expect(text(form)).not.toContain('当前有效配置')
    expect(text(form)).not.toContain('自动值：自动执行')
    expect(elements(form, 'button').find(button => button.children === '恢复自动值')?.disabled).toBe(true)
    card.restore('catchupMode')
    await card.form().save()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.form().invalid?.catchupMode).toContain('未核实')
  })

  it('previews only available automatic values and never offers to reset inherited fields', () => {
    const card = mount(snapshot({ base: { catchupMode: 'write', recallInstructions: true, recallLimit: 5 } }))
    const form = SettingsForm(card.form())
    expect(text(form)).toContain('自动值：自动执行')
    expect(text(form)).toContain('宿主未提供自动值')
    expect(elements(form, 'button').filter(button => button.children === '恢复自动值')).toMatchObject([
      { 'aria-label': '到期补跑：恢复自动值', disabled: false },
      { 'aria-label': '注入使用规则：恢复自动值', disabled: false },
    ])
  })
})

describe('settings card snapshot and validation', () => {
  it('shares all eleven route fields, labels, controls and limits without reading the route', () => {
    const user = { recallLimit: 5, recallInstructions: false, recallMinQueryChars: 0 }
    const { fields } = buildSettingsPayload(user, { env: {}, profile: 'desktop' })
    const value = Object.fromEntries(fields.map((field) => [field.key, field.value]))
    const base = Object.fromEntries(fields.map((field) => [field.key, field.fallback]))
    const plan = planSettings(snapshot({ value, base, user }), { recallLimit: '5' })
    expect(plan.fields).toHaveLength(11)
    expect(plan.fields.map(({ source, ...field }) => field)).toEqual(fields.map(({ source, ...field }) => field))
    expect(plan.fields.filter((field) => field.overridden).map((field) => field.key).sort()).toEqual(Object.keys(user).sort())
    expect(plan.ops).toEqual([])
    expect(planSettings(snapshot({ value, base, user }), { recallLimit: RESTORE }).ops)
      .toEqual([{ op: 'unset', path: ['recallLimit'] }])
  })

  it('binds by namespace, subscribes through loading, and does not mistake inherited keys for overrides', () => {
    const card = mount(snapshot({ status: 'loading' }))
    expect(card.bind).toHaveBeenCalledExactlyOnceWith({ namespace: NS })
    expect(card.view()).toContain('正在读取')
    card.publish({ status: 'ready', user: Object.create({ recallLimit: 5 }) })
    expect(card.form().fields.every((field) => !field.overridden)).toBe(true)
    card.publish({ status: 'unavailable' })
    expect(card.view()).toContain('暂时无法读取有效配置')
    expect(card.view()).not.toContain('不支持')
    card.publish({ status: 'ready' })
    expect(card.form().fields.length).toBeGreaterThan(0)
    card.close()
    expect(card.listeners.size).toBe(0)
  })

  it('distinguishes missing capability from a failed bind without fetching or writing', () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const render = vi.fn()
    connectSettingsCard(undefined, render)
    expect(render).toHaveBeenLastCalledWith(expect.stringContaining('全局设置'))
    connectSettingsCard({ bind() { throw new Error('unavailable') } }, render)
    expect(render).toHaveBeenCalledTimes(2)
    expect(render).toHaveBeenLastCalledWith(expect.stringContaining('暂时无法读取'), expect.any(Function))
    expect(fetch).not.toHaveBeenCalled()
  })

  it('detaches before a read-only retry and ignores stale notifications and retries after close', () => {
    const events: string[] = []
    const listeners: Array<() => void> = []
    const write = vi.fn()
    const render = vi.fn()
    const bind = vi.fn(() => {
      events.push('bind')
      const first = !listeners.length
      return {
        getSnapshot() {
          if (first) throw new Error('temporary')
          return snapshot()
        },
        subscribe(listener: () => void) {
          listeners.push(listener)
          return () => { events.push('unsubscribe') }
        },
        set: write, unset: write, mutate: write,
      }
    })
    const close = connectSettingsCard({ bind }, render)!
    const retry = render.mock.lastCall![1]
    retry()
    expect(events).toEqual(['bind', 'unsubscribe', 'bind'])
    expect(render.mock.lastCall![0]).toMatchObject({ dirty: false, saving: false })
    listeners[0]()
    expect(render).toHaveBeenCalledTimes(2)
    close()
    retry()
    listeners[1]()
    expect(events).toEqual(['bind', 'unsubscribe', 'bind', 'unsubscribe'])
    expect(render).toHaveBeenCalledTimes(2)
    expect(write).not.toHaveBeenCalled()
  })

  it('preserves a draft through an unavailable snapshot and rebind without saving', () => {
    const card = mount()
    const render = vi.fn()
    const close = connectSettingsCard(card, render)!
    render.mock.lastCall![0].change('recallLimit', '10')
    card.publish({ status: 'unavailable' })
    const retry = render.mock.lastCall![1]
    card.publish({ status: 'ready' })
    retry()
    expect(render.mock.lastCall![0]).toMatchObject({ dirty: true, draft: { recallLimit: '10' } })
    expect(card.set).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.mutate).not.toHaveBeenCalled()
    close()
    card.close()
  })

  it.each([{ writable: false }, { revision: undefined }, { mode: 'memory' as const }])('prevents unfenced writes (%o)', async (overrides) => {
    const card = mount(snapshot(overrides))
    expect(card.form().readOnly).toBe(true)
    card.form().change('recallLimit', '10')
    card.restore('catchupMode')
    await card.form().save()
    expect(card.set).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.mutate).not.toHaveBeenCalled()
  })

  it('shows the first invalid field inline and submits nothing, even with other valid changes', async () => {
    const card = mount()
    card.form().change('recallInstructions', true)
    card.form().change('recallLimit', '21')
    expect(card.form().invalid?.recallLimit).toContain('1 到 20')
    const form = SettingsForm(card.form())
    const groups = elements(form, 'details')
    const disclosures = groups.map(group => {
      const node = { open: false }
      group.ref?.(node)
      return node.open
    })
    expect(disclosures).toEqual([false, true])
    expect(text(groups[1].children)).toContain('请输入 1 到 20 之间的整数')
    await card.form().save()
    expect(card.mutate).not.toHaveBeenCalled()
    expect(card.set).not.toHaveBeenCalled()
    card.form().change('recallLimit', '')
    expect(card.form().invalid?.recallLimit).toBeTruthy()
    expect(card.unset).not.toHaveBeenCalled()
    card.form().change('recallLimit', '8')
    expect(card.form().invalid).toEqual({})
    await card.form().save()
    expect(card.mutate).toHaveBeenCalledExactlyOnceWith([
      { op: 'set', path: ['recallLimit'], value: 8 },
      { op: 'set', path: ['recallInstructions'], value: true },
    ], 0)
  })
})

describe('settings card fenced writes', () => {
  it('normalizes set and uses the committed revision for unset', async () => {
    const card = mount()
    card.form().change('recallLimit', '9')
    await card.form().save()
    expect(card.set).toHaveBeenCalledExactlyOnceWith('recallLimit', 9, 0)
    expect(card.form().notice).toBe(SETTINGS_SAVED)
    card.restore('recallLimit')
    expect(card.form().draft.recallLimit).toBe(5)
    await card.form().save()
    expect(card.unset).toHaveBeenCalledExactlyOnceWith('recallLimit', 1)
    expect(card.form().fields.find((field) => field.key === 'recallLimit')?.overridden).toBe(false)
    expect(card.form().dirty).toBe(false)
  })

  it.each(['edit', 'restore'])('requires another inline click before entering write by %s', async (action) => {
    const card = mount()
    if (action === 'edit') card.form().change('catchupMode', 'write')
    else card.restore('catchupMode')
    await card.form().save()
    expect(card.form().notice).toBe(WRITE_CONFIRMATION)
    expect(card.set).not.toHaveBeenCalled()
    expect(card.unset).not.toHaveBeenCalled()
    await card.form().save()
    if (action === 'edit') expect(card.set).toHaveBeenCalledExactlyOnceWith('catchupMode', 'write', 0)
    else expect(card.unset).toHaveBeenCalledExactlyOnceWith('catchupMode', 0)
    expect(card.form().confirmWrite).toBe(false)
  })

  it('invalidates confirmation on edits, resets and new revisions, without replaying the draft', async () => {
    const card = mount()
    card.form().change('catchupMode', 'write')
    await card.form().save()
    card.form().change('recallLimit', '12')
    expect(card.form().confirmWrite).toBe(false)
    await card.form().save()
    card.restore('recallInstructions')
    expect(card.form().confirmWrite).toBe(false)
    await card.form().save()
    card.publish({ revision: 4 })
    expect(card.form().error).toContain('核对')
    expect(card.form().confirmWrite).toBe(false)
    await card.form().save()
    expect(card.mutate).not.toHaveBeenCalled()
    card.form().onRefresh!()
    expect(card.form().notice).toContain('已按当前宿主快照核对')
    expect(card.form().draft.recallLimit).toBe('12')
    await card.form().save()
    expect(card.mutate).not.toHaveBeenCalled()
    await card.form().save()
    expect(card.mutate).toHaveBeenCalledExactlyOnceWith([
      { op: 'set', path: ['catchupMode'], value: 'write' },
      { op: 'set', path: ['recallLimit'], value: 12 },
      { op: 'unset', path: ['recallInstructions'] },
    ], 4)
  })

  it('fails closed when a reset cannot preview the effective lifecycle mode', async () => {
    const card = mount(snapshot({ base: {} }))
    card.restore('catchupMode')
    expect(card.form().invalid?.catchupMode).toContain('自动值')
    await card.form().save()
    expect(card.unset).not.toHaveBeenCalled()
  })

  it('rechecks the draft revision even before the subscription notifies the card', async () => {
    const card = mount()
    card.restore('catchupMode')
    await card.form().save()
    vi.spyOn(card.scope, 'getSnapshot').mockReturnValue(snapshot({ revision: 2 }))
    await card.form().save()
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.form().error).toContain('核对')
    expect(card.form().confirmWrite).toBe(false)
  })

  it('does not ask for confirmation when write was already effective', async () => {
    const card = mount(snapshot({ value: { catchupMode: 'write' }, user: { catchupMode: 'write' } }))
    card.restore('catchupMode')
    await card.form().save()
    expect(card.unset).toHaveBeenCalledExactlyOnceWith('catchupMode', 0)
    expect(card.form().notice).toBe(SETTINGS_SAVED)
  })

  it('does not split mixed changes into partial writes when the host lacks batch support', async () => {
    const card = mount()
    delete card.scope.mutate
    card.form().change('recallLimit', 8)
    card.restore('recallInstructions')
    await card.form().save()
    expect(card.form().error).toContain('一次只修改一项')
    expect(card.unset).not.toHaveBeenCalled()
    expect(card.set).not.toHaveBeenCalled()
  })

  it.each(['rejected', 'recovered'])('checks for conflicts after a %s operation', async (outcome) => {
    const card = mount()
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    card.set.mockImplementationOnce(async () => {
      if (outcome === 'rejected') throw Object.assign(new Error(), { code: 'SETTINGS_CONFLICT' })
      card.publish({ revision: 3 })
    })
    card.form().change('recallLimit', 11)
    await card.form().save()
    expect(card.form().error).toContain('核对')
    expect(card.form().draft.recallLimit).toBe(11)
    await card.form().save()
    expect(card.set).toHaveBeenCalledTimes(1)
    expect(fetch).not.toHaveBeenCalled()
  })

  it.each(['unknown', 'materialised'])('retains the restore draft when the override is %s', async outcome => {
    const card = mount()
    card.unset.mockImplementationOnce(async () => {
      card.publish({ revision: 1, user: outcome === 'unknown' ? undefined : { recallInstructions: true } })
    })
    card.restore('recallInstructions')
    await card.form().save()
    expect(card.form().error).toContain('未确认恢复')
    expect(card.form().notice).toBeNull()
    expect(card.form().reset.recallInstructions).toBe(true)
    expect(card.form().draft.recallInstructions).toBe(true)
    await card.form().save()
    card.form().onRefresh!()
    expect(card.form().draft.recallInstructions).toBe(true)
    expect(card.unset).toHaveBeenCalledTimes(1)
  })

  it('does not acknowledge a batch with a confirmed set but an unconfirmed restore', async () => {
    const card = mount()
    card.mutate.mockImplementationOnce(async () => {
      card.publish({ revision: 1, user: { recallLimit: 8, recallInstructions: true } })
    })
    card.form().change('recallLimit', 8)
    card.restore('recallInstructions')
    await card.form().save()
    expect(card.mutate).toHaveBeenCalledTimes(1)
    expect(card.form().error).toContain('未确认恢复')
    expect(card.form().notice).toBeNull()
    expect(card.form().reset.recallInstructions).toBe(true)
  })

  it('does not claim success without a committed snapshot', async () => {
    const card = mount()
    card.unset.mockResolvedValueOnce(undefined)
    card.restore('recallInstructions')
    await card.form().save()
    expect(card.form().notice).toBeNull()
    expect(card.form().error).toContain('未确认恢复')
  })

  it('blocks repeat clicks while saving and ignores completion after unmount', async () => {
    const card = mount()
    let finish!: () => void
    card.set.mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve }))
    card.form().change('recallLimit', 10)
    const pending = card.form().save()
    const form = SettingsForm({ ...card.form(), onClose: vi.fn() })
    expect(elements(form, 'button').filter(button => ['返回面板', '取消'].includes(String(button.children))))
      .toMatchObject([{ disabled: true }, { disabled: true }])
    await card.form().save()
    expect(card.set).toHaveBeenCalledTimes(1)
    const calls = card.render.mock.calls.length
    card.close()
    finish()
    await pending
    expect(card.render).toHaveBeenCalledTimes(calls)
  })
})
