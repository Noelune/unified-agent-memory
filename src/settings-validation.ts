export const SETTINGS_KEYS = [
  'vaultPath', 'pythonPath', 'corePath', 'agentName', 'catchupMode',
  'recall', 'recallLimit', 'recallMaxChars', 'recallMinQueryChars',
  'recallTimeoutMs', 'recallInstructions',
] as const

export type SettingsKey = (typeof SETTINGS_KEYS)[number]
export type SettingsValue = string | number | boolean

export interface SettingsValidationFailure {
  ok: false
  error: string
  field?: string
}

export const TEXT_LIMIT = 4096
export const ABSOLUTE_OR_EMPTY_PATH = /^(?:$|[\\/]|[A-Za-z]:[\\/])/
export const AGENT_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/

export const SELECT_OPTIONS = {
  catchupMode: ['write', 'check'],
  recall: ['auto', 'always', 'off'],
} as const

export const NUMBER_LIMITS = {
  recallLimit: { min: 1, max: 20, fallback: 5 },
  recallMaxChars: { min: 200, max: 20_000, fallback: 1600 },
  recallMinQueryChars: { min: 0, max: 200, fallback: 6 },
  recallTimeoutMs: { min: 1_000, max: 60_000, fallback: 8000 },
} as const

export type NumberLimits = (typeof NUMBER_LIMITS)[keyof typeof NUMBER_LIMITS]

export function isSettingsKey(key: string): key is SettingsKey {
  return (SETTINGS_KEYS as readonly string[]).includes(key)
}

export function numberLimits(key: SettingsKey) {
  return key in NUMBER_LIMITS ? NUMBER_LIMITS[key as keyof typeof NUMBER_LIMITS] : undefined
}

export function selectOptions(key: SettingsKey): readonly string[] | undefined {
  return key in SELECT_OPTIONS ? SELECT_OPTIONS[key as keyof typeof SELECT_OPTIONS] : undefined
}

export function validateSetting(key: SettingsKey, value: unknown): SettingsValue | SettingsValidationFailure {
  function bad(error: string): SettingsValidationFailure {
    return { ok: false, error, field: key }
  }

  if (key === 'vaultPath' || key === 'corePath' || key === 'pythonPath' || key === 'agentName') {
    if (typeof value !== 'string' || !value || value.length > TEXT_LIMIT) return bad('请输入有效文本')
    if ((key === 'vaultPath' || key === 'corePath') && !ABSOLUTE_OR_EMPTY_PATH.test(value)) {
      return bad('路径必须是绝对路径')
    }
    if (key === 'agentName' && !AGENT_NAME.test(value)) {
      return bad('提交前缀只能包含字母、数字、点、下划线和连字符')
    }
    return value
  }
  if (key === 'recallInstructions') return typeof value === 'boolean' ? value : bad('请输入布尔值')
  const options = selectOptions(key)
  if (options) return typeof value === 'string' && options.includes(value) ? value : bad('请选择有效选项')
  const limits = numberLimits(key)
  if (limits) {
    const number = typeof value === 'number' ? value : typeof value === 'string' && value.trim() !== '' ? Number(value) : NaN
    if (!Number.isInteger(number) || number < limits.min || number > limits.max) {
      return bad(`请输入 ${limits.min} 到 ${limits.max} 之间的整数`)
    }
    return number
  }
  return bad('不支持的设置项')
}
