import { clientService } from './agent-bridge.ts'
import { NS } from './settings.ts'
import type { SettingsScopeBinderLike } from './settings-scope.ts'

export const SETTINGS_SLOT = 'settings.plugin.item'

interface PluginNavigation {
  openItem(id: string): void | boolean | Promise<void | boolean>
}

interface SlotLedger {
  entries(name: string): readonly { options: { key?: string } }[]
}

export function settingsScopeOf(ctx?: unknown): SettingsScopeBinderLike | undefined {
  const scope = clientService<SettingsScopeBinderLike>('settingsScope', ctx)
  return typeof scope?.bind === 'function' ? scope : undefined
}

export async function openPluginSettings(): Promise<boolean> {
  try {
    const navigation = clientService<PluginNavigation>('pluginNavigation')
    if (typeof navigation?.openItem !== 'function' || !settingsScopeOf()) return false
    const slots = clientService<SlotLedger>('slots')
    if (!slots?.entries?.(SETTINGS_SLOT).some((entry) => entry.options.key === NS)) return false
    return await navigation.openItem(NS) !== false
  } catch {
    return false
  }
}
