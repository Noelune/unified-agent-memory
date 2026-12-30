import { clientService } from './agent-bridge.ts'
import { NS } from './settings.ts'
import type { SettingsScopeBinderLike } from './settings-scope.ts'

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

export function settingsScopeOf(ctx?: unknown): SettingsScopeBinderLike | undefined {
  const scope = clientService<SettingsScopeBinderLike>('settingsScope', ctx)
  return typeof scope?.bind === 'function' ? scope : undefined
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
