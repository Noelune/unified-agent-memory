import { clientService } from './agent-bridge.ts'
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
  sources: Partial<Record<SettingsKey, string>>
}
interface RuntimeEntry {
  revision: number
  layer?: RuntimeLayer
}
const runtimeLayers = new WeakMap<ConfigFormLike, RuntimeEntry>()
const runtimeListeners = new WeakMap<ConfigFormLike, Set<() => void>>()

/** Fetch the plugin's own resolved config so the card shows effective values. */
async function loadRuntimeLayer(form: ConfigFormLike): Promise<void> {
  if (typeof fetch !== 'function') return
  let entry: RuntimeEntry | undefined
  try {
    const { status, revision } = form.getSnapshot()
    if (status !== 'ready' || typeof revision !== 'number' || runtimeLayers.get(form)?.revision === revision) return
    entry = { revision }
    runtimeLayers.set(form, entry)
    const response = await fetch('/api/dsh-unified-agent-memory/settings', { cache: 'no-store' })
    if (!response.ok) return
    const body = await response.json() as { ok?: boolean; fields?: Array<{
      key?: string; value?: unknown; fallback?: unknown; source?: string }> } | null
    if (!body || body.ok !== true || !Array.isArray(body.fields)) return
    const layer: RuntimeLayer = { values: {}, fallbacks: {}, sources: {} }
    for (const field of body.fields) {
      if (typeof field.key !== 'string' || !field.key) continue
      const key = field.key as SettingsKey
      if (field.value !== undefined) layer.values[key] = field.value as SettingsValue
      if (field.fallback !== undefined) layer.fallbacks[key] = field.fallback as SettingsValue
      if (typeof field.source === 'string' && field.source) layer.sources[key] = field.source
    }
    if (runtimeLayers.get(form) !== entry || form.getSnapshot().revision !== revision) return
    entry.layer = layer
    runtimeListeners.get(form)?.forEach(listener => listener())
  } catch {
    // The host route is a read-only convenience; configForms still works.
  } finally {
    if (entry && !entry.layer && runtimeLayers.get(form) === entry) runtimeLayers.delete(form)
  }
}

function valueMap(raw: unknown): ValueMap | undefined {
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as ValueMap : undefined
}

function fromConfigForm(form: ConfigFormLike): SettingsScopeLike {
  async function write(ops: readonly SettingsOp[], revision: number): Promise<void> {
    if (!await form.mutate(ops, revision)) throw new Error('settings write refused')
    runtimeLayers.delete(form)
    void loadRuntimeLayer(form)
  }
  return {
    getSnapshot() {
      const snapshot = form.getSnapshot()
      const value = valueMap(snapshot.value)
      const base = valueMap(snapshot.base)
      const user = valueMap(snapshot.user)
      const entry = runtimeLayers.get(form)
      const runtime = entry && entry.revision === snapshot.revision ? entry.layer : undefined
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
              : runtime?.sources[key as SettingsKey] ?? '自动值' as const,
          ])),
        }
      : undefined
      return {
        status: snapshot.status,
        value: runtimeValue,
        formValue: value,
        base: runtimeBase,
        user,
        revision: snapshot.revision,
        writable: snapshot.writable,
        ...(sources ? { sources } : {}),
      }
    },
    subscribe(listener) {
      if (!runtimeListeners.has(form)) runtimeListeners.set(form, new Set())
      runtimeListeners.get(form)!.add(listener)
      const unsubscribe = form.subscribe(() => {
        void loadRuntimeLayer(form)
        listener()
      })
      void loadRuntimeLayer(form)
      return () => {
        runtimeListeners.get(form)?.delete(listener)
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

async function openPluginItem(): Promise<boolean> {
  try {
    const navigation = clientService<PluginNavigation>('pluginNavigation')
    if (typeof navigation?.openItem !== 'function' || !settingsScopeOf()) return false
    return await navigation.openItem(NS) !== false
  } catch {
    return false
  }
}

export async function openPluginSettings(): Promise<boolean> {
  const keyed = hasPluginItem()
  if (keyed && await openPluginItem()) return true
  try {
    const navigation = clientService<SettingsNavigation>('settingsNavigation')
    if (typeof navigation?.open !== 'function') return false
    const slots = clientService<SlotLedger>('slots')
    const section = keyed ? 'plugins' : SETTINGS_SECTION_ID
    if (!slots?.entries(SETTINGS_SECTION).some(entry => entry.options.id === section)) return false
    return await navigation.open({ section }) !== false
  } catch {
    return false
  }
}
