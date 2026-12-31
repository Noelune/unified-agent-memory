import type { SettingsField } from '../settings-fields.ts'
import type { SettingsKey, SettingsValue } from '../settings-validation.ts'

export { NS, settingField } from '../settings-fields.ts'
export type { SettingsField, SettingsKey, SettingsValue }
export const WRITE_CONFIRMATION = '写入模式会执行生命周期写入；再次点击保存确认。'
export const SETTINGS_SAVED = '已保存到宿主插件配置。'

export function sameSettingValue(
  field: SettingsField,
  value: SettingsValue | string | undefined,
  current = field.value,
): boolean {
  if (field.kind !== 'number') return value === current
  const number = typeof value === 'number'
    ? value
    : typeof value === 'string' && value.trim() !== ''
      ? Number(value)
      : NaN
  return Number.isFinite(number) && number === current
}
