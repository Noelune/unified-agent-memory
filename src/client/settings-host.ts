import { SETTING_SOURCES, type SettingSource } from '../settings-fields.ts'
import { isSettingsKey, validateSetting } from '../settings-validation.ts'
import { clientService } from './agent-bridge.ts'
import { readJson, ReadTimeout } from './read.ts'
import { NS } from './settings.ts'
import type { SettingsKey, SettingsValue } from './settings.ts'
import type { ScopeSnapshot, SettingsOp, SettingsScopeBinderLike, SettingsScopeLike } from './settings-scope.ts'

export const SETTINGS_SLOT = 'settings.plugin.item'
export const SETTINGS_SECTION = 'settings.section'
export const SETTINGS_SECTION_ID = `${NS}-settings`

interface PluginNavigation {
  openItem(id: string): void | boolean | Promise<void | boolean>
}

interface SettingsNavigation {
  open(target: { section: string }): void | boolean | Promise<void | boolean>
}

interface SlotLedger {
  entries(name: string): readonly { options: { key?: string; id?: string } }[]
}

interface ConfigFormLike {
  getSnapshot(): {
    status: 'loading' | 'ready' | 'unavailable'
    value?: unknown
    base?: unknown
    user?: unknown
    revision?: number
    writable: boolean
  }
  subscribe(listener: () => void): () => void
  mutate(ops: readonly SettingsOp[], expectedRevision?: number): Promise<boolean>
}

interface ConfigFormsLike {
  get(entryId: string): ConfigFormLike
}

type ValueMap = Partial<Record<SettingsKey, SettingsValue>>
const configScopeBinders = new WeakMap<object, SettingsScopeBinderLike>()
interface RuntimeLayer {
  values: ValueMap
  fallbacks: ValueMap
  sources: Partial<Record<SettingsKey, SettingSource>>
}
interface RuntimeEntry {
  revision: number
  layer?: RuntimeLayer
  request?: AbortController
  timedOut?: boolean
}
const runtimeLayers = new WeakMap<ConfigFormLike, RuntimeEntry>()
const runtimeListeners = new WeakMap<ConfigFormLike, Set<() => void>>()

/** Fetch the plugin's own resolved config so the card shows effective values. */
function invalidateRuntime(form: ConfigFormLike): void {
  runtimeLayers.get(form)?.request?.abort()
  runtimeLayers.delete(form)
}

async function loadRuntimeLayer(form: ConfigFormLike): Promise<void> {
  if (typeof fetch !== 'function') return
  let entry: RuntimeEntry | undefined
  try {
    const { status, revision, value } = form.getSnapshot()
    if (status !== 'ready' || typeof revision !== 'number') return invalidateRuntime(form)
    const previous = runtimeLayers.get(form)
    if (previous?.revision === revision && !previous.timedOut) return
    invalidateRuntime(form)
    const request = new AbortController()
    entry = { revision, request }
    runtimeLayers.set(form, entry)
    const body = await readJson('/api/dsh-unified-agent-memory/settings', request.signal) as { ok?: boolean; fields?: Array<{
      key?: string; value?: SettingsValue; fallback?: SettingsValue; source?: SettingSource }> } | null
    if (!body || body.ok !== true || !Array.isArray(body.fields) || !body.fields.length) return
    const layer: RuntimeLayer = { values: {}, fallbacks: {}, sources: {} }
    for (const field of body.fields) {
      const { key, source } = field
      if (!key || !isSettingsKey(key)) continue
      if (!source || !SETTING_SOURCES.includes(source)) return
      for (const candidate of [field.value, field.fallback]) {
        if (candidate === '' && (key === 'vaultPath' || key === 'corePath')) continue
        if (validateSetting(key, candidate) !== candidate) return
      }
      layer.values[key] = field.value
      layer.fallbacks[key] = field.fallback
      layer.sources[key] = source
    }
    if (Object.keys(valueMap(value) ?? {}).some(key => isSettingsKey(key) && !Object.hasOwn(layer.values, key))) return
    if (runtimeLayers.get(form) !== entry || form.getSnapshot().revision !== revision) return
    entry.layer = layer
  } catch (failure) {
    if (entry && failure instanceof ReadTimeout) entry.timedOut = true
  } finally {
    if (entry && runtimeLayers.get(form) === entry) {
      entry.request = undefined
      if (!entry.layer && !entry.timedOut) runtimeLayers.delete(form)
      runtimeListeners.get(form)?.forEach(listener => listener())
    }
  }
}

function valueMap(raw: unknown): ValueMap | undefined {
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as ValueMap : undefined
}

function fromConfigForm(form: ConfigFormLike): SettingsScopeLike {
  async function write(ops: readonly SettingsOp[], revision: number): Promise<void> {
    if (!await form.mutate(ops, revision)) throw new Error('settings write refused')
    invalidateRuntime(form)
    void loadRuntimeLayer(form)
  }
  return {
    getSnapshot() {
      const snapshot = form.getSnapshot()
      const value = valueMap(snapshot.value)
      const base = valueMap(snapshot.base)
      const user = valueMap(snapshot.user)
      const entry = runtimeLayers.get(form)
      const current = entry && entry.revision === snapshot.revision ? entry : undefined
      const runtime = current?.layer
      const runtimeValue = value && runtime
        ? Object.fromEntries(Object.entries(value).map(([key, current]) => [key,
          !(user && Object.hasOwn(user, key)) && Object.hasOwn(runtime.values, key)
            ? runtime.values[key as SettingsKey] : current])) as ValueMap
        : value
      const runtimeBase = base && runtime
        ? Object.fromEntries(Object.entries(base).map(([key, current]) => [key,
          Object.hasOwn(runtime.fallbacks, key) ? runtime.fallbacks[key as SettingsKey] : current])) as ValueMap
        : base
      const sources: ScopeSnapshot['sources'] = value && typeof snapshot.revision === 'number'
        ? {
          revision: snapshot.revision,
          fields: Object.fromEntries(Object.keys(value).map((key) => [
            key as SettingsKey,
            user && Object.hasOwn(user, key) ? '宿主配置' as const
              : runtime?.sources[key as SettingsKey],
          ])),
        }
      : undefined
      return {
        status: snapshot.status,
        runtimeStatus: runtime ? undefined : current?.timedOut ? 'timeout' : current ? 'loading' : 'unverified',
        value: runtimeValue,
        formValue: value,
        base: runtimeBase,
        user,
        revision: snapshot.revision,
        writable: snapshot.writable,
        ...(sources ? { sources } : {}),
      }
    },
    retryRuntime() {
      void loadRuntimeLayer(form)
      runtimeListeners.get(form)?.forEach(listener => listener())
    },
    subscribe(listener) {
      if (!runtimeListeners.has(form)) runtimeListeners.set(form, new Set())
      const unsubscribe = form.subscribe(() => {
        void loadRuntimeLayer(form)
        listener()
      })
      runtimeListeners.get(form)!.add(listener)
      void loadRuntimeLayer(form)
      return () => {
        runtimeListeners.get(form)?.delete(listener)
        if (!runtimeListeners.get(form)?.size && runtimeLayers.get(form)?.request) invalidateRuntime(form)
        unsubscribe()
      }
    },
    set: (key, value, revision) => write([{ op: 'set', path: [key], value }], revision),
    unset: (key, revision) => write([{ op: 'unset', path: [key] }], revision),
    mutate: (ops, revision) => write(ops, revision),
  }
}

export function settingsScopeOf(ctx?: unknown): SettingsScopeBinderLike | undefined {
  const scope = clientService<SettingsScopeBinderLike>('settingsScope', ctx)
  if (typeof scope?.bind === 'function') return scope
  // DSH 0.4.1+: settings scopes are served through the shared configForms
  // service, keyed by the plugin's profile entry id. Keep the legacy
  // settingsScope adapter above for older 0.4.0 hosts.
  const forms = clientService<ConfigFormsLike>('configForms', ctx)
  if (typeof forms?.get !== 'function') return undefined
  let binder = configScopeBinders.get(forms)
  if (binder) return binder
  binder = {
    bind() {
      const form = forms.get(NS)
      void loadRuntimeLayer(form)
      return fromConfigForm(form)
    },
  }
  configScopeBinders.set(forms, binder)
  return binder
}

function hasPluginItem(): boolean {
  try {
    const slots = clientService<SlotLedger>('slots')
    return slots?.entries(SETTINGS_SLOT).some(entry => entry.options.key === NS) ?? false
  } catch {
    return false
  }
}

type NavigationResult = 'arrived' | 'requested' | 'failed'

function navigationResult(receipt: void | boolean): NavigationResult {
  return receipt === true ? 'arrived' : receipt === false ? 'failed' : 'requested'
}

async function openPluginItem(): Promise<NavigationResult> {
  try {
    const navigation = clientService<PluginNavigation>('pluginNavigation')
    if (typeof navigation?.openItem !== 'function' || !settingsScopeOf()) return 'failed'
    return navigationResult(await navigation.openItem(NS))
  } catch {
    return 'failed'
  }
}

export async function openPluginSettings(): Promise<NavigationResult> {
  const keyed = hasPluginItem()
  if (keyed) {
    const item = await openPluginItem()
    if (item !== 'failed') return item
  }
  try {
    const navigation = clientService<SettingsNavigation>('settingsNavigation')
    if (typeof navigation?.open !== 'function') return 'failed'
    const slots = clientService<SlotLedger>('slots')
    const section = keyed ? 'plugins' : SETTINGS_SECTION_ID
    if (!slots?.entries(SETTINGS_SECTION).some(entry => entry.options.id === section)) return 'failed'
    return navigationResult(await navigation.open({ section }))
  } catch {
    return 'failed'
  }
}
