import { createConfigResolver } from './utils.ts'
import type { PluginConfig } from './types.ts'

export const SETTINGS_PATH = '/api/dsh-unified-agent-memory/settings'

export const SETTINGS_KEYS = [
  'vaultPath', 'pythonPath', 'corePath', 'agentName', 'catchupMode',
  'recall', 'recallLimit', 'recallMaxChars', 'recallMinQueryChars',
  'recallTimeoutMs', 'recallInstructions',
] as const

export type SettingsKey = (typeof SETTINGS_KEYS)[number]
export type SettingsValue = string | number | boolean

export interface SettingsField {
  key: SettingsKey
  label: string
  group: 'connection' | 'lifecycle' | 'recall'
  kind: 'text' | 'select' | 'number' | 'checkbox'
  value: SettingsValue
  fallback: SettingsValue
  source: '宿主配置' | '环境变量' | 'profile' | '自动值'
  overridden: boolean
  options?: readonly string[]
  min?: number
  max?: number
}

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

export interface SettingsPatchFailure {
  ok: false
  error: string
  field?: string
}

const PATCH_BODY_KEYS = new Set(['values', 'reset', 'confirmWrite'])

const LABELS: Record<SettingsKey, string> = {
  vaultPath: '记忆库路径',
  pythonPath: 'Python 可执行文件',
  corePath: 'Core 路径',
  agentName: '提交前缀',
  catchupMode: '生命周期模式',
  recall: '自动召回模式',
  recallLimit: '每次召回条数',
  recallMaxChars: '召回字符上限',
  recallMinQueryChars: '最短查询长度',
  recallTimeoutMs: '召回超时（毫秒）',
  recallInstructions: '注入使用规则',
}

const GROUPS: Record<SettingsKey, SettingsField['group']> = {
  vaultPath: 'connection', pythonPath: 'connection', corePath: 'connection',
  agentName: 'lifecycle', catchupMode: 'lifecycle',
  recall: 'recall', recallLimit: 'recall', recallMaxChars: 'recall',
  recallMinQueryChars: 'recall', recallTimeoutMs: 'recall', recallInstructions: 'recall',
}

const ENV_KEYS: Partial<Record<SettingsKey, string>> = {
  vaultPath: 'UNIFIED_MEMORY_VAULT',
  pythonPath: 'UNIFIED_MEMORY_PYTHON',
  corePath: 'UNIFIED_MEMORY_COREPATH',
  agentName: 'UNIFIED_MEMORY_AGENT',
  catchupMode: 'UNIFIED_MEMORY_CATCHUP_MODE',
  recall: 'UNIFIED_MEMORY_RECALL',
}

const SELECT_OPTIONS: Partial<Record<SettingsKey, readonly string[]>> = {
  catchupMode: ['write', 'check'],
  recall: ['auto', 'always', 'off'],
}

const NUMBER_LIMITS: Partial<Record<SettingsKey, { min: number; max: number }>> = {
  recallLimit: { min: 1, max: 20 },
  recallMaxChars: { min: 200, max: 20_000 },
  recallMinQueryChars: { min: 0, max: 200 },
  recallTimeoutMs: { min: 1_000, max: 60_000 },
}

const TEXT_KEYS = new Set<SettingsKey>(['vaultPath', 'pythonPath', 'corePath', 'agentName'])
const BOOLEAN_KEYS = new Set<SettingsKey>(['recallInstructions'])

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

function fieldKind(key: SettingsKey): SettingsField['kind'] {
  if (BOOLEAN_KEYS.has(key)) return 'checkbox'
  if (NUMBER_LIMITS[key]) return 'number'
  if (SELECT_OPTIONS[key]) return 'select'
  return 'text'
}

function fieldValue(cfg: PluginConfig, key: SettingsKey): SettingsValue {
  return cfg[key] as SettingsValue
}

export function buildSettingsPayload(
  raw: Record<string, unknown>,
  opts: { profile?: string | null; env?: Record<string, string | undefined> } = {},
): SettingsPayload {
  const env = opts.env ?? process.env
  const profile = opts.profile ?? null
  const resolveSnapshotConfig = createConfigResolver({ profile, env })
  const effective = resolveSnapshotConfig(raw)
  const fallbackRaw = { ...raw }
  for (const key of SETTINGS_KEYS) delete fallbackRaw[key]
  const fallback = resolveSnapshotConfig(fallbackRaw)

  return {
    ok: true,
    fields: SETTINGS_KEYS.map(function (key) {
      const limits = NUMBER_LIMITS[key]
      return {
        key,
        label: LABELS[key],
        group: GROUPS[key],
        kind: fieldKind(key),
        value: fieldValue(effective, key),
        fallback: fieldValue(fallback, key),
        source: sourceOf(key, raw, env, profile),
        overridden: hasOwn(raw, key),
        ...(SELECT_OPTIONS[key] ? { options: SELECT_OPTIONS[key] } : {}),
        ...(limits ? { min: limits.min, max: limits.max } : {}),
      }
    }),
  }
}

function bad(error: string, field?: string): SettingsPatchFailure {
  return { ok: false, error, ...(field ? { field } : {}) }
}

function isAbsolutePath(value: string): boolean {
  return value.startsWith('/') || value.startsWith('\\') || /^[A-Za-z]:[\\/]/.test(value)
}

function validateValue(key: SettingsKey, value: unknown): SettingsValue | null | SettingsPatchFailure {
  if (value === null || value === '') return null
  if (TEXT_KEYS.has(key)) {
    if (typeof value !== 'string' || value.length > 4096) return bad('请输入有效文本', key)
    if ((key === 'vaultPath' || key === 'corePath') && !isAbsolutePath(value)) {
      return bad('路径必须是绝对路径', key)
    }
    if (key === 'agentName' && !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(value)) {
      return bad('提交前缀只能包含字母、数字、点、下划线和连字符', key)
    }
    return value
  }
  if (BOOLEAN_KEYS.has(key)) return typeof value === 'boolean' ? value : bad('请输入布尔值', key)
  if (SELECT_OPTIONS[key]) {
    return typeof value === 'string' && SELECT_OPTIONS[key]!.includes(value)
      ? value
      : bad('请选择有效选项', key)
  }
  const limits = NUMBER_LIMITS[key]
  if (limits) {
    const number = typeof value === 'number' ? value : typeof value === 'string' && value.trim() !== '' ? Number(value) : NaN
    if (!Number.isInteger(number) || number < limits.min || number > limits.max) {
      return bad(`请输入 ${limits.min} 到 ${limits.max} 之间的整数`, key)
    }
    return number
  }
  return bad('不支持的设置项', key)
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
    if (!(SETTINGS_KEYS as readonly string[]).includes(rawKey)) return bad('不支持的设置项', rawKey)
    delete next[rawKey]
  }
  for (const [rawKey, rawValue] of Object.entries(body.values ?? {})) {
    if (!(SETTINGS_KEYS as readonly string[]).includes(rawKey)) return bad('不支持的设置项', rawKey)
    const key = rawKey as SettingsKey
    const checked = validateValue(key, rawValue)
    if (typeof checked === 'object' && checked !== null && 'ok' in checked && checked.ok === false) return checked
    if (checked === null) delete next[key]
    else next[key] = checked
  }
  return { ok: true, config: next }
}
