import { numberLimits, selectOptions } from './settings-validation.ts'
import type { SettingsKey, SettingsValue } from './settings-validation.ts'

export const NS = 'dsh-unified-agent-memory'
export const SETTING_SOURCES = ['宿主配置', '环境变量', 'profile', '自动值', '核心配置文件', '内置默认', '未命中', '不可判别'] as const
export type SettingSource = typeof SETTING_SOURCES[number]

export interface SettingsField {
  key: SettingsKey
  label: string
  group: 'connection' | 'lifecycle' | 'recall'
  kind: 'text' | 'select' | 'number' | 'checkbox'
  value: SettingsValue
  fallback: SettingsValue | undefined
  source: SettingSource | '已覆盖' | '来源未知'
  overridden: boolean | null
  options?: readonly string[]
  min?: number
  max?: number
}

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

export function settingField(
  key: SettingsKey, value: SettingsValue, fallback: SettingsValue | undefined, overridden: boolean | null,
  source: SettingsField['source'] = overridden ? '已覆盖' : '来源未知',
): SettingsField {
  const limits = numberLimits(key)
  const options = selectOptions(key)
  return {
    key, label: LABELS[key], group: GROUPS[key],
    kind: limits ? 'number' : options ? 'select' : key === 'recallInstructions' ? 'checkbox' : 'text',
    value, fallback, source, overridden,
    ...(options ? { options } : {}),
    ...(limits ? { min: limits.min, max: limits.max } : {}),
  }
}
