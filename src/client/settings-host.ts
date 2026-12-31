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

function valueMap(raw: unknown): ValueMap | undefined {
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as ValueMap : undefined
}

function fromConfigForm(form: ConfigFormLike): SettingsScopeLike {
  async function write(ops: readonly SettingsOp[], revision: number): Promise<void> {
    if (!await form.mutate(ops, revision)) throw new Error('settings write refused')
  }
  return {
    getSnapshot() {
      const snapshot = form.getSnapshot()
      const value = valueMap(snapshot.value)
      const base = valueMap(snapshot.base)
      const user = valueMap(snapshot.user)
      const sources: ScopeSnapshot['sources'] = value && typeof snapshot.revision === 'number'
        ? {
          revision: snapshot.revision,
          fields: Object.fromEntries(Object.keys(value).map((key) => [
            key as SettingsKey,
            user && Object.hasOwn(user, key) ? '宿主配置' as const : '自动值' as const,
          ])),
        }
        : undefined
      return {
        status: snapshot.status,
        value,
        base,
        user,
        revision: snapshot.revision,
        writable: snapshot.writable,
        ...(sources ? { sources } : {}),
      }
    },
    subscribe: (listener) => form.subscribe(listener),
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
      return fromConfigForm(forms.get(NS))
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
