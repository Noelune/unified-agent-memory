import type { SettingsField } from '../settings-fields.ts'
import type { SettingsKey, SettingsValue } from '../settings-validation.ts'

export { NS, settingField } from '../settings-fields.ts'
export type { SettingsField, SettingsKey, SettingsValue }
export const WRITE_CONFIRMATION = '写入模式会执行生命周期写入；再次点击保存确认。'
export const SETTINGS_SAVED = '已保存到宿主插件配置。'

export const SETTINGS_URL = '/api/dsh-unified-agent-memory/settings'

export interface SettingsSnapshot {
  ok: true
  fields: SettingsField[]
}

export interface SettingsFailure {
  ok: false
  error: string
}

export function sameSettingValue(
  field: SettingsField,
  value: SettingsValue | string | undefined,
): boolean {
  if (field.kind !== 'number') return value === field.value
  const number = typeof value === 'number'
    ? value
    : typeof value === 'string' && value.trim() !== ''
      ? Number(value)
      : NaN
  return Number.isFinite(number) && number === field.value
}

export async function loadSettings(signal?: AbortSignal): Promise<SettingsSnapshot | SettingsFailure> {
  try {
    const response = await fetch(SETTINGS_URL, {
      signal,
      cache: 'no-store',
      headers: { accept: 'application/json' },
    })
    const body = await response.json() as SettingsSnapshot | SettingsFailure
    if (!response.ok || body.ok !== true || !Array.isArray(body.fields)) {
      return { ok: false, error: '设置暂不可用' }
    }
    return body
  } catch {
    return { ok: false, error: '设置暂不可用' }
  }
}
