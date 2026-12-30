import { createConfigResolver } from './utils.ts'
import type { ResolveOptions } from './utils.ts'
import { SETTINGS_KEYS, isSettingsKey, validateSetting } from './settings-validation.ts'
import { settingField } from './settings-fields.ts'
import type { SettingsField } from './settings-fields.ts'
import type { SettingsKey, SettingsValidationFailure, SettingsValue } from './settings-validation.ts'

export { SETTINGS_KEYS }
export type { SettingsField }
export type { SettingsKey, SettingsValue }

export const SETTINGS_PATH = '/api/dsh-unified-agent-memory/settings'
export const SETTINGS_MIGRATED = '设置写入已迁移到宿主的插件设置卡，此接口只读，仅支持 GET 和 HEAD。'

export interface SettingsPayload {
  ok: true
  fields: SettingsField[]
}

export interface SettingsPatchBody {
  values?: Record<string, unknown>
  reset?: unknown
  confirmWrite?: boolean
}

export interface SettingsPatchResult {
  ok: true
  config: Record<string, unknown>
}

export type SettingsPatchFailure = SettingsValidationFailure

const PATCH_BODY_KEYS = new Set(['values', 'reset', 'confirmWrite'])

const ENV_KEYS: Partial<Record<SettingsKey, string>> = {
  vaultPath: 'UNIFIED_MEMORY_VAULT',
  pythonPath: 'UNIFIED_MEMORY_PYTHON',
  corePath: 'UNIFIED_MEMORY_COREPATH',
  agentName: 'UNIFIED_MEMORY_AGENT',
  catchupMode: 'UNIFIED_MEMORY_CATCHUP_MODE',
  recall: 'UNIFIED_MEMORY_RECALL',
}

function hasOwn(config: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(config, key)
}

function sourceOf(
  key: SettingsKey,
  config: Record<string, unknown>,
  env: Record<string, string | undefined>,
  profile: string | null,
): SettingsField['source'] {
  if (hasOwn(config, key)) return '宿主配置'
  if (ENV_KEYS[key] && env[ENV_KEYS[key]!] !== undefined) return '环境变量'
  if (key === 'agentName' && profile) return 'profile'
  return '自动值'
}

export function resolveSettingsLayers(raw: Record<string, unknown>, opts: ResolveOptions = {}) {
  // One resolver for both layers: the core config file is read at most once.
  const resolveSnapshotConfig = createConfigResolver(opts)
  const project = (input: Record<string, unknown>) => {
    const resolved = resolveSnapshotConfig(input)
    return Object.fromEntries(SETTINGS_KEYS.map((key) => [key, resolved[key]])) as Record<SettingsKey, SettingsValue>
  }
  const fallback = { ...raw }
  for (const key of SETTINGS_KEYS) delete fallback[key]
  return { value: project(raw), base: project(fallback) }
}

export function buildSettingsPayload(
  raw: Record<string, unknown>,
  opts: ResolveOptions = {},
): SettingsPayload {
  const env = opts.env ?? process.env
  const profile = opts.profile || env.DSH_PROFILE || null
  const { value, base } = resolveSettingsLayers(raw, opts)

  return {
    ok: true,
    fields: SETTINGS_KEYS.map((key) => settingField(
      key, value[key], base[key], hasOwn(raw, key), sourceOf(key, raw, env, profile),
    )),
  }
}

function bad(error: string, field?: string): SettingsPatchFailure {
  return { ok: false, error, ...(field ? { field } : {}) }
}

type CheckedSettingsBody = SettingsPatchBody & { reset?: string[] }

export function parseSettingsBody(raw: string): CheckedSettingsBody | SettingsPatchFailure {
  let value: unknown
  try {
    value = JSON.parse(raw || '{}')
  } catch {
    return bad('设置请求不是有效 JSON')
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return bad('设置请求格式错误')
  return validateSettingsBody(value as Record<string, unknown>)
}

function validateSettingsBody(body: Record<string, unknown> | SettingsPatchBody): CheckedSettingsBody | SettingsPatchFailure {
  for (const key of Object.keys(body)) {
    if (!PATCH_BODY_KEYS.has(key)) return bad('不支持的设置请求字段', key)
  }
  if (body.values !== undefined && (!body.values || typeof body.values !== 'object' || Array.isArray(body.values))) {
    return bad('values 必须是对象')
  }
  if (body.reset !== undefined && (!Array.isArray(body.reset) || body.reset.some((key) => typeof key !== 'string'))) {
    return bad('reset 必须是字段名数组')
  }
  if (body.confirmWrite !== undefined && typeof body.confirmWrite !== 'boolean') {
    return bad('confirmWrite 必须是布尔值')
  }
  return {
    values: body.values as Record<string, unknown> | undefined,
    reset: body.reset,
    confirmWrite: body.confirmWrite === true,
  }
}

export function prepareSettingsPatch(raw: string) {
  const body = parseSettingsBody(raw)
  if ('error' in body) return body
  return {
    confirmWrite: body.confirmWrite,
    applyTo: (current: Record<string, unknown>) => applyCheckedPatch(current, body),
  }
}

export function applySettingsPatch(
  current: Record<string, unknown>,
  body: SettingsPatchBody,
): SettingsPatchResult | SettingsPatchFailure {
  const checked = validateSettingsBody(body)
  if ('error' in checked) return checked
  return applyCheckedPatch(current, checked)
}

function applyCheckedPatch(
  current: Record<string, unknown>,
  body: CheckedSettingsBody,
): SettingsPatchResult | SettingsPatchFailure {
  const next = { ...current }
  for (const rawKey of body.reset ?? []) {
    if (!isSettingsKey(rawKey)) return bad('不支持的设置项', rawKey)
    delete next[rawKey]
  }
  for (const [rawKey, rawValue] of Object.entries(body.values ?? {})) {
    if (!isSettingsKey(rawKey)) return bad('不支持的设置项', rawKey)
    if (rawValue === null || rawValue === '') {
      delete next[rawKey]
      continue
    }
    const checked = validateSetting(rawKey, rawValue)
    if (typeof checked === 'object') return checked
    next[rawKey] = checked
  }
  return { ok: true, config: next }
}
