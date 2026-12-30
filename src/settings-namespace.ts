import Schema from '@deepseek-ai/schemastery'
import type { Context } from '@deepseek-ai/cordis'
import { isDeepStrictEqual } from 'node:util'
import {
  ABSOLUTE_OR_EMPTY_PATH, AGENT_NAME, NUMBER_LIMITS, SELECT_OPTIONS, TEXT_LIMIT,
  isSettingsKey, validateSetting,
} from './settings-validation.ts'
import type { NumberLimits, SettingsKey, SettingsValidationFailure, SettingsValue } from './settings-validation.ts'
import { DEFAULT_CORE_PATH } from './utils.ts'

export { NS } from './settings-fields.ts'

function integer({ min, max, fallback }: NumberLimits) {
  return Schema.number().min(min).max(max).step(1).default(fallback)
}

export const Config = Schema.object({
  vaultPath: Schema.string().max(TEXT_LIMIT).pattern(ABSOLUTE_OR_EMPTY_PATH).default(''),
  pythonPath: Schema.string().min(1).max(TEXT_LIMIT).default('python'),
  corePath: Schema.string().min(1).max(TEXT_LIMIT).pattern(ABSOLUTE_OR_EMPTY_PATH).default(DEFAULT_CORE_PATH),
  agentName: Schema.string().pattern(AGENT_NAME).default('dsh'),
  catchupMode: Schema.union(SELECT_OPTIONS.catchupMode).default('write'),
  recall: Schema.union(SELECT_OPTIONS.recall).default('auto'),
  recallLimit: integer(NUMBER_LIMITS.recallLimit),
  recallMaxChars: integer(NUMBER_LIMITS.recallMaxChars),
  recallMinQueryChars: integer(NUMBER_LIMITS.recallMinQueryChars),
  recallTimeoutMs: integer(NUMBER_LIMITS.recallTimeoutMs),
  recallInstructions: Schema.boolean().default(true),
} satisfies Record<SettingsKey, unknown>)

type RawConfig = Record<string, unknown>
type SettingsValues = Record<SettingsKey, SettingsValue>

export interface SettingsSectionOptionsLike {
  validate(input: unknown):
    | { ok: true; values: Partial<Record<SettingsKey, SettingsValue>> }
    | SettingsValidationFailure
  setSource(source: (() => RawConfig) | RawConfig): { value: SettingsValues; base: SettingsValues }
  onChange(next?: RawConfig): void
}

type SectionInstaller<Hooks = SettingsSectionOptionsLike> = (
  ctx: Context, namespace: string, schema: typeof Config, config: RawConfig, hooks: Hooks,
) => void

interface SettingsServiceLike {
  installSettingsSection?: SectionInstaller
  installSection?: SectionInstaller<{
    validate(value: RawConfig): void
    setSource(current: () => RawConfig): void
    onChange(): void
  }>
  describe?(): Array<{ ns: string; user?: RawConfig }>
}

export const installSettingsSection: SectionInstaller = (ctx, namespace, schema, config, hooks) => {
  try {
    const settings: SettingsServiceLike | undefined = ctx.get?.('settings')
    if (typeof settings?.installSettingsSection === 'function') {
      return settings.installSettingsSection(ctx, namespace, schema, config, hooks)
    }
    if (typeof settings?.installSection === 'function') {
      const describe = settings.describe?.bind(settings)
      return settings.installSection(ctx, namespace, schema, config, {
        validate(value) {
          const candidate = { ...value }
          if (candidate.vaultPath === '') delete candidate.vaultPath
          for (const key of Object.keys(config)) {
            if (!isSettingsKey(key) && isDeepStrictEqual(candidate[key], config[key])) delete candidate[key]
          }
          const result = hooks.validate(candidate)
          if (!result.ok) throw new TypeError(result.error)
        },
        setSource(source) {
          hooks.setSource(() => {
            const current = source()
            if (current === config || !describe) return current
            const section = describe().find((item) => item.ns === namespace)
            return { ...config, ...section?.user }
          })
        },
        onChange: hooks.onChange,
      })
    }
    const install: SectionInstaller | undefined = ctx.get?.('installSettingsSection')
    if (typeof install === 'function') return install(ctx, namespace, schema, config, hooks)
  } catch {
    ctx.logger?.warn?.(`[${namespace}] 设置卡注册失败，/settings 仅支持只读查询`)
    return
  }
  ctx.logger?.warn?.(`[${namespace}] 宿主未提供设置卡注册能力，/settings 仅支持只读查询`)
}

export const validate: SettingsSectionOptionsLike['validate'] = function (input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return { ok: false, error: '设置必须是对象' }
  }
  const values: Partial<Record<SettingsKey, SettingsValue>> = {}
  for (const [key, value] of Object.entries(input)) {
    if (!isSettingsKey(key)) return { ok: false, error: '不支持的设置项', field: key }
    const checked = validateSetting(key, value)
    if (typeof checked === 'object') return checked
    values[key] = checked
  }
  return { ok: true, values }
}
