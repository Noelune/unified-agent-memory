import type { SettingsField, SettingsKey, SettingsValue } from '../route-settings.ts'

export const SETTINGS_URL = '/api/dsh-unified-agent-memory/settings'

export interface SettingsSnapshot {
  ok: true
  fields: SettingsField[]
}

export interface SettingsFailure {
  ok: false
  error: string
  field?: string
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

export async function saveSettings(
  values: Partial<Record<SettingsKey, SettingsValue | string>>,
  reset: SettingsKey[],
  confirmWrite: boolean,
): Promise<SettingsSnapshot | SettingsFailure> {
  try {
    const response = await fetch(SETTINGS_URL, {
      method: 'PUT',
      cache: 'no-store',
      headers: { accept: 'application/json', 'content-type': 'application/json' },
      body: JSON.stringify({ values, reset, confirmWrite }),
    })
    const body = await response.json() as SettingsSnapshot | SettingsFailure
    if (!response.ok || body.ok !== true || !Array.isArray(body.fields)) {
      return {
        ok: false,
        error: body.ok === false && typeof body.error === 'string' ? body.error : '设置保存失败',
        field: body.ok === false && typeof body.field === 'string' ? body.field : undefined,
      }
    }
    return body
  } catch {
    return { ok: false, error: '设置保存失败' }
  }
}
