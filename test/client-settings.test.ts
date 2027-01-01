import { afterEach, describe, expect, it, vi } from 'vitest'
import { READ_TIMEOUT_MS } from '../src/client/read.ts'
import { clearBridgeContext, setBridgeContext } from '../src/client/agent-bridge.ts'
import { apply } from '../src/client/index.ts'
import { connectSettingsCard, SettingsCard } from '../src/client/SettingsCard.tsx'
import type { SettingsFormProps } from '../src/client/SettingsForm.tsx'
import { NS, sameSettingValue } from '../src/client/settings.ts'
import { openPluginSettings, settingsScopeOf } from '../src/client/settings-host.ts'
import { commitSettings, planSettings, type ScopeSnapshot, type SettingsScopeLike } from '../src/client/settings-scope.ts'
import type { SettingsField } from '../src/route-settings.ts'

afterEach(() => {
  clearBridgeContext()
  vi.unstubAllGlobals()
})

describe('S19 settings source evidence', () => {
  const current: ScopeSnapshot = {
    status: 'ready', writable: false, revision: 7,
    value: { vaultPath: '/vault', agentName: 'desk', recallLimit: 5, recallInstructions: false },
    user: { recallLimit: 5, recallInstructions: false },
  }

  function sources(snapshot: ScopeSnapshot) {
    return Object.fromEntries(planSettings(snapshot, {}).fields.map(field => [field.key, field.source]))
  }

  it('uses only explicitly reported host, environment and profile sources from this revision', () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const fields = { vaultPath: '环境变量', agentName: 'profile', recallLimit: '宿主配置' } as const
    expect(sources({ ...current, sources: { revision: 7, fields } })).toEqual({
      ...fields, recallInstructions: '已覆盖',
    })
    expect(fetch).not.toHaveBeenCalled()
  })

  it('does not infer a source from the base, current value, or presence of a user layer', () => {
    const result = sources({ ...current, base: current.value })
    expect(result).toEqual({ vaultPath: '来源未知', agentName: '来源未知', recallLimit: '已覆盖', recallInstructions: '已覆盖' })
    for (const user of [undefined, {}]) {
      const plan = planSettings({ ...current, user }, {})
      expect(plan.fields.every(field => field.source === '来源未知')).toBe(true)
      expect(plan.fields.every(field => field.overridden === (user ? false : null))).toBe(true)
      expect(plan.fields.every(field => field.fallback === undefined)).toBe(true)
    }
  })

  it('discards stale, unversioned, inherited and unrecognized source labels without another channel', () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const fields = { vaultPath: '环境变量', recallLimit: '宿主配置' } as const
    const expected = sources(current)
    expect(sources({ ...current, sources: { revision: 6, fields } })).toEqual(expected)
    expect(sources({ ...current, revision: undefined, sources: { revision: 7, fields } })).toEqual(expected)
    expect(sources({ ...current, sources: { revision: 7, fields: Object.create(fields) } })).toEqual(expected)
    expect(sources({ ...current, sources: { revision: 7, fields: { vaultPath: 'other' as never } } })).toEqual(expected)
    expect(fetch).not.toHaveBeenCalled()
  })
})

describe('client settings transport', () => {
  it('does not mark a numeric field dirty when the input string equals its number', () => {
    const field = {
      key: 'recallLimit', label: '每次召回条数', group: 'recall', kind: 'number',
      value: 9, fallback: 5, source: '宿主配置', overridden: true, min: 1, max: 20,
    } as SettingsField

    expect(sameSettingValue(field, '9')).toBe(true)
    expect(sameSettingValue(field, 9)).toBe(true)
    expect(sameSettingValue(field, '10')).toBe(false)
  })

})

describe('settings card registration', () => {
  it.each([
    { keyed: true, expected: { name: 'settings.plugin.item', key: NS, locale: NS } },
    { keyed: false, expected: { name: 'settings.section', id: 'dsh-unified-agent-memory-settings', label: '记忆系统', order: 35 } },
  ])('registers one card when the keyed slot is declared: $keyed', ({ keyed, expected }) => {
    const register = vi.fn()
    const slots = {
      spec: (name: string) => name === 'settings.plugin.item' ? (keyed ? { kind: 'keyed' } : undefined) : { kind: 'list' },
      entries: () => [],
      inject: (name: string, callback: () => void) => slots.spec(name) && callback(),
      register,
    }
    const ctx = { slots, settingsScope: { bind: vi.fn() } }
    apply(ctx as unknown as Parameters<typeof apply>[0])
    expect(register).toHaveBeenCalledTimes(3)
    expect(register).toHaveBeenLastCalledWith({ ...expected, inject: expect.any(Function) }, SettingsCard)
    expect(register.mock.calls[2][0].inject().settingsScope).toBe(ctx.settingsScope)
  })
})

describe('plugin settings navigation', () => {
  it.each([
    { receipt: true, expected: 'arrived' },
    { receipt: undefined, expected: 'requested' },
  ])('requires an explicit item receipt and never double-opens: $expected', async ({ receipt, expected }) => {
    const open = vi.fn()
    const openItem = vi.fn(async () => receipt)
    const entries = (name: string) => name === 'settings.section' ? [{ options: { id: 'plugins' } }] : slots.entries(name)
    setBridgeContext({ slots: { entries }, settingsScope, pluginNavigation: { openItem }, settingsNavigation: { open } })
    expect(await openPluginSettings()).toBe(expected)
    expect(openItem).toHaveBeenCalledExactlyOnceWith(NS)
    expect(open).not.toHaveBeenCalled()
  })

  const settingsScope = { bind: vi.fn() }
  const slots = { entries: (name: string) => name === 'settings.plugin.item' ? [{ options: { key: NS } }] : [] }

  it('targets the registered namespace through the live host and stops after disposal', async () => {
    const openItem = vi.fn()
    const open = vi.fn()
    const services = { slots, settingsScope, pluginNavigation: { openItem }, settingsNavigation: { open } }
    setBridgeContext({ get: (name: keyof typeof services) => services[name] })
    expect(settingsScopeOf()).toBe(settingsScope)
    expect(await openPluginSettings()).toBe('requested')
    clearBridgeContext()
    expect(settingsScopeOf()).toBeUndefined()
    expect(await openPluginSettings()).toBe('failed')
    expect(openItem).toHaveBeenCalledExactlyOnceWith(NS)
    expect(open).not.toHaveBeenCalled()
  })

  it('keeps the panel scope when navigation or the matching card is absent', async () => {
    const openItem = vi.fn()
    setBridgeContext({ slots, settingsScope })
    expect(await openPluginSettings()).toBe('failed')
    setBridgeContext({ settingsScope, pluginNavigation: { openItem }, slots: { entries: () => [{ options: { key: 'other' } }] } })
    expect(await openPluginSettings()).toBe('failed')
    expect(settingsScopeOf()).toBe(settingsScope)
    expect(openItem).not.toHaveBeenCalled()
  })

  it('stays in the panel if the host cannot supply a usable scope', async () => {
    const openItem = vi.fn()
    setBridgeContext({ slots, pluginNavigation: { openItem } })
    expect(await openPluginSettings()).toBe('failed')
    expect(openItem).not.toHaveBeenCalled()
    setBridgeContext({ get() { throw new Error('unsupported') } })
    expect(settingsScopeOf()).toBeUndefined()
    expect(await openPluginSettings()).toBe('failed')
  })

  it.each([
    () => false,
    () => { throw new Error('missing item') },
    async () => { throw new Error('unavailable') },
  ])('opens the owning Plugins section when item navigation fails', async (openItem) => {
    const open = vi.fn()
    const entries = (name: string) => name === 'settings.section' ? [{ options: { id: 'plugins' } }] : slots.entries(name)
    setBridgeContext({ slots: { entries }, settingsScope, pluginNavigation: { openItem }, settingsNavigation: { open } })
    expect(await openPluginSettings()).toBe('requested')
    expect(open).toHaveBeenCalledExactlyOnceWith({ section: 'plugins' })
    expect(settingsScopeOf()).toBe(settingsScope)
  })

  it('does not open an unrelated Plugins section when neither card is registered', async () => {
    const open = vi.fn()
    const entries = (name: string) => name === 'settings.section' ? [{ options: { id: 'plugins' } }] : []
    setBridgeContext({ slots: { entries }, settingsNavigation: { open } })
    expect(await openPluginSettings()).toBe('failed')
    expect(open).not.toHaveBeenCalled()
  })

  it.each([
    () => false,
    () => { throw new Error('missing section') },
    async () => { throw new Error('unavailable') },
  ])('reports a failed global settings fallback', async (open) => {
    const entries = (name: string) => name === 'settings.section' ? [{ options: { id: `${NS}-settings` } }] : []
    setBridgeContext({ slots: { entries }, settingsNavigation: { open } })
    expect(await openPluginSettings()).toBe('failed')
  })
})

describe('DSH 0.4.1 configForms adapter', () => {
  it('binds the entry form by namespace and fences writes with the caller revision', async () => {
    const snapshot = {
      status: 'ready' as const, writable: true, revision: 4,
      value: { recallLimit: 6 }, base: { recallLimit: 5 }, user: { recallLimit: 6 },
    }
    const mutate = vi.fn().mockResolvedValue(true)
    const subscribe = vi.fn(() => () => {})
    const configForms = {
      get: vi.fn(() => ({ getSnapshot: () => snapshot, subscribe, mutate })),
    }
    setBridgeContext({ configForms })
    expect(settingsScopeOf()).toBeDefined()
    const scope = settingsScopeOf()!.bind({ namespace: NS })
    expect(configForms.get).toHaveBeenCalledWith(NS)
    expect(scope.getSnapshot()).toMatchObject(snapshot)
    expect(scope.getSnapshot().sources).toEqual({ revision: 4, fields: { recallLimit: '宿主配置' } })
    await scope.set('recallLimit', 7, 4)
    expect(mutate).toHaveBeenLastCalledWith([{ op: 'set', path: ['recallLimit'], value: 7 }], 4)
    await scope.unset('recallLimit', 4)
    expect(mutate).toHaveBeenLastCalledWith([{ op: 'unset', path: ['recallLimit'] }], 4)
    await scope.mutate?.([{ op: 'unset', path: ['recallInstructions'] }], 4)
    mutate.mockResolvedValueOnce(false)
    await expect(scope.set('recallLimit', 8, 4)).rejects.toThrow('settings write refused')
  })
})

describe('configForms runtime overlay (DSH 0.4.1)', () => {
  function resolved(limit: number, fallback = limit) {
    return Response.json({ ok: true, fields: [
      { key: 'recallLimit', value: limit, fallback, source: '环境变量' },
    ] })
  }

  function runtimeForm() {
    const snapshot = {
      status: 'ready' as const, writable: true, revision: 1,
      value: { recallLimit: 5 }, base: { recallLimit: 5 }, user: {},
    }
    let publish!: () => void
    const form = {
      getSnapshot: () => snapshot,
      subscribe(listener: () => void) { publish = listener; return () => {} },
      mutate: vi.fn(),
    }
    setBridgeContext({ configForms: { get: () => form } })
    return { snapshot, mutate: form.mutate, publish: () => publish() }
  }

  it.each(['http', 'malformed', 'missing fallback', 'invalid fallback', 'network'])('keeps host values unverified after %s and retries only the read', async failure => {
    const { mutate } = runtimeForm()
    const fetchRuntime = vi.fn(async () => resolved(7)).mockImplementationOnce(async () => {
      if (failure === 'network') throw new Error('offline')
      if (failure === 'http') return new Response(null, { status: 503 })
      if (failure === 'malformed') return Response.json({ ok: true, fields: [] })
      if (failure === 'invalid fallback') return resolved(7, 99)
      return Response.json({ ok: true, fields: [{ key: 'recallLimit', value: 7, source: '环境变量' }] })
    })
    vi.stubGlobal('fetch', fetchRuntime)
    let view!: SettingsFormProps
    const close = connectSettingsCard(settingsScopeOf(), next => { if (typeof next !== 'string') view = next })!
    expect(view.runtimeStatus).toBe('loading')
    await vi.waitFor(() => expect(view.runtimeStatus).toBe('unverified'))
    expect(view.fields[0]).toMatchObject({ value: 5, source: '来源未知', fallback: undefined })
    expect(fetchRuntime).toHaveBeenCalledTimes(1)
    view.onRetryRuntime!()
    expect(view.runtimeStatus).toBe('loading')
    await vi.waitFor(() => expect(view.runtimeStatus).toBeUndefined())
    expect(view.fields[0]).toMatchObject({ value: 7, source: '环境变量', fallback: 7 })
    expect(fetchRuntime).toHaveBeenCalledTimes(2)
    expect(mutate).not.toHaveBeenCalled()
    close()
  })

  it('allows same-revision reads after a timeout without replaying writes', async () => {
    vi.useFakeTimers()
    try {
      const { mutate } = runtimeForm()
      const pending = Promise.withResolvers<Response>()
      const request = vi.fn<typeof fetch>().mockReturnValueOnce(pending.promise).mockResolvedValueOnce(resolved(7))
      vi.stubGlobal('fetch', request)
      const scope = settingsScopeOf()!.bind({ namespace: NS })
      const listener = vi.fn()
      const close = scope.subscribe(listener)
      await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS)
      expect(scope.getSnapshot().runtimeStatus).toBe('timeout')
      expect(listener).toHaveBeenCalled()
      expect(request).toHaveBeenCalledOnce()
      expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true)
      scope.retryRuntime!()
      await vi.advanceTimersByTimeAsync(0)
      pending.resolve(resolved(8))
      await vi.advanceTimersByTimeAsync(0)
      expect(scope.getSnapshot().value?.recallLimit).toBe(7)
      expect(request).toHaveBeenCalledTimes(2)
      expect(mutate).not.toHaveBeenCalled()
      close()
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels a pending runtime read only after its last listener leaves', async () => {
    const { mutate } = runtimeForm()
    const request = vi.fn<typeof fetch>(() => new Promise(() => {}))
    vi.stubGlobal('fetch', request)
    const scope = settingsScopeOf()!.bind({ namespace: NS })
    const first = scope.subscribe(vi.fn())
    const last = scope.subscribe(vi.fn())
    first()
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(false)
    last()
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true)
    expect(scope.getSnapshot().runtimeStatus).toBe('unverified')
    expect(request).toHaveBeenCalledOnce()
    expect(mutate).not.toHaveBeenCalled()
  })

  it('ignores a late runtime response after a newer revision has loaded', async () => {
    const { snapshot, publish } = runtimeForm()
    let finish!: (response: Response) => void
    const fetchRuntime = vi.fn().mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve }))
      .mockResolvedValueOnce(resolved(8))
    vi.stubGlobal('fetch', fetchRuntime)
    const scope = settingsScopeOf()!.bind({ namespace: NS })
    const notify = vi.fn()
    const unsubscribe = scope.subscribe(notify)
    snapshot.revision++
    snapshot.value = { recallLimit: 6 }
    publish()
    await vi.waitFor(() => expect(scope.getSnapshot().value?.recallLimit).toBe(8))
    notify.mockClear()
    finish(resolved(7))
    await new Promise<void>(resolve => setImmediate(resolve))
    expect(notify).not.toHaveBeenCalled()
    expect(scope.getSnapshot()).toMatchObject({
      revision: 2, value: { recallLimit: 8 }, base: { recallLimit: 8 },
      sources: { revision: 2, fields: { recallLimit: '环境变量' } },
    })
    unsubscribe()
  })

  it('invalidates the overlay on write and reloads it without hiding the saved override', async () => {
    const { snapshot, mutate } = runtimeForm()
    mutate.mockImplementation(async () => {
      snapshot.revision++
      snapshot.user = snapshot.value = { recallLimit: 9 }
      return true
    })
    let finish!: (response: Response) => void
    const fetchRuntime = vi.fn().mockResolvedValueOnce(resolved(7))
      .mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve }))
    vi.stubGlobal('fetch', fetchRuntime)
    const scope = settingsScopeOf()!.bind({ namespace: NS })
    await vi.waitFor(() => expect(scope.getSnapshot().value?.recallLimit).toBe(7))
    await scope.set('recallLimit', 9, 1)
    expect(scope.getSnapshot()).toMatchObject({ revision: 2, value: { recallLimit: 9 }, base: { recallLimit: 5 } })
    expect(fetchRuntime).toHaveBeenCalledTimes(2)
    finish(resolved(8))
    await vi.waitFor(() => expect(scope.getSnapshot().base?.recallLimit).toBe(8))
    expect(scope.getSnapshot().value?.recallLimit).toBe(9)
  })

  it('keeps an edit equal to the runtime value across a conflicting form update', async () => {
    const { snapshot, publish } = runtimeForm()
    vi.stubGlobal('fetch', vi.fn(async () => resolved(7)))
    let view!: SettingsFormProps
    const close = connectSettingsCard(settingsScopeOf(), next => { if (typeof next !== 'string') view = next })!
    await vi.waitFor(() => expect(view.fields[0].source).toBe('环境变量'))
    view.change('recallLimit', '7')
    expect(view.dirty).toBe(true)
    snapshot.revision++
    snapshot.value = { recallLimit: 6 }
    publish()
    expect(view.fields[0].value).toBe(6)
    await vi.waitFor(() => expect(view.fields[0].source).toBe('环境变量'))
    expect(view.onRefresh).toBeDefined()
    view.onRefresh!()
    expect(view.draft.recallLimit).toBe('7')
    expect(view.dirty).toBe(true)
    close()
  })

  it('merges the plugin resolved config into host values and source labels', async () => {
    const snapshot = {
      status: 'ready' as const, writable: true, revision: 3,
      value: { recall: 'auto', recallLimit: 5 },
      base: { recall: 'auto', recallLimit: 5 },
      user: {},
    }
    const mutate = vi.fn().mockResolvedValue(true)
    const subscribe = vi.fn(() => () => {})
    const configForms = { get: vi.fn(() => ({ getSnapshot: () => snapshot, subscribe, mutate })) }
    setBridgeContext({ configForms })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ ok: true, fields: [
      { key: 'recall', value: 'off', fallback: 'auto', source: '环境变量' },
      { key: 'recallLimit', value: 7, fallback: 5, source: '自动值' },
    ] })))
    const scope = settingsScopeOf()!.bind({ namespace: NS })
    await vi.waitFor(() => expect(scope.getSnapshot().value).toMatchObject({ recall: 'off', recallLimit: 7 }))
    expect(scope.getSnapshot().sources).toEqual({
      revision: 3,
      fields: { recall: '环境变量', recallLimit: '自动值' },
    })
    expect(scope.getSnapshot().base).toMatchObject({ recall: 'auto', recallLimit: 5 })
  })
})

describe('host-normalised restore (DSH 0.4.1)', () => {
  it.each([
    [2, { recallLimit: 5 }, 'unconfirmed'],
    [2, undefined, 'unconfirmed'],
    [2, { recallLimit: undefined }, 'unconfirmed'],
    [1, {}, 'unconfirmed'],
    [NaN, {}, 'unconfirmed'],
    [1.5, {}, 'unconfirmed'],
    [Number.MAX_SAFE_INTEGER + 1, {}, 'unconfirmed'],
    [2, {}, 'saved'],
  ] as const)('requires a removed override and a valid advanced revision (%#)', async (revision, user, result) => {
    const base = { recallLimit: 5 }
    const before: ScopeSnapshot = {
      status: 'ready', writable: true, revision: 1,
      value: { recallLimit: 7 }, base, user: { recallLimit: 7 },
    }
    const after: ScopeSnapshot = {
      ...before, revision, value: { recallLimit: 5 }, user,
    }
    const scope: SettingsScopeLike = {
      getSnapshot: vi.fn().mockReturnValueOnce(before).mockReturnValue(after),
      subscribe: () => () => {},
      set: vi.fn(async () => {}),
      unset: vi.fn(async () => {}),
    }
    await expect(commitSettings(scope, [{ op: 'unset', path: ['recallLimit'] }], 1)).resolves.toBe(result)
  })
})
