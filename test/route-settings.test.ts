import { describe, expect, it } from 'vitest'
import {
  applySettingsPatch, buildSettingsPayload, parseSettingsBody,
} from '../src/route-settings.ts'

const env = {
  UNIFIED_MEMORY_VAULT: 'C:/automatic-vault',
  UNIFIED_MEMORY_PYTHON: 'python3',
  UNIFIED_MEMORY_COREPATH: 'C:/automatic-core',
  UNIFIED_MEMORY_AGENT: undefined,
  UNIFIED_MEMORY_CATCHUP_MODE: 'check',
  UNIFIED_MEMORY_RECALL: 'always',
} as Record<string, string | undefined>

describe('settings route model', () => {
  it('returns effective values with source and fallback metadata', () => {
    const payload = buildSettingsPayload(
      { vaultPath: 'C:/configured-vault', recallLimit: 8 },
      { env, profile: 'web' },
    )
    const vault = payload.fields.find((field) => field.key === 'vaultPath')!
    const agent = payload.fields.find((field) => field.key === 'agentName')!
    const recall = payload.fields.find((field) => field.key === 'recall')!
    expect(vault.value).toBe('C:/configured-vault')
    expect(vault.source).toBe('宿主配置')
    expect(vault.fallback).toBe('C:/automatic-vault')
    expect(agent.source).toBe('profile')
    expect(recall.value).toBe('always')
    expect(recall.source).toBe('环境变量')
  })

  it('validates values and removes overrides for restore', () => {
    const result = applySettingsPatch(
      { vaultPath: 'C:/old', recallLimit: 5, unrelated: true },
      { values: { recallLimit: '8' }, reset: ['vaultPath'] },
    )
    expect(result).toEqual({ ok: true, config: { recallLimit: 8, unrelated: true } })
    expect(applySettingsPatch({}, { values: { vaultPath: 'relative' } })).toMatchObject({ ok: false, field: 'vaultPath' })
    expect(applySettingsPatch({}, { values: { recallLimit: 99 } })).toMatchObject({ ok: false, field: 'recallLimit' })
    expect(applySettingsPatch({}, { values: { remoteEnabled: true } })).toMatchObject({ ok: false, field: 'remoteEnabled' })
  })

  it('carries every supported override through to its effective value', () => {
    const values = {
      vaultPath: 'C:/changed-vault',
      pythonPath: 'python-changed',
      corePath: 'C:/changed-core',
      agentName: 'changed-agent',
      catchupMode: 'write',
      recall: 'off',
      recallLimit: 9,
      recallMaxChars: 2400,
      recallMinQueryChars: 3,
      recallTimeoutMs: 12_000,
      recallInstructions: false,
    } as const
    const patched = applySettingsPatch({}, { values })

    expect(patched).toEqual({ ok: true, config: values })
    if (!patched.ok) return

    const payload = buildSettingsPayload(patched.config, { env: {}, profile: 'desktop' })
    const fields = Object.fromEntries(payload.fields.map((field) => [field.key, field]))
    for (const [key, value] of Object.entries(values)) {
      expect(fields[key as keyof typeof fields]?.value).toBe(value)
      expect(fields[key as keyof typeof fields]?.source).toBe('宿主配置')
      expect(fields[key as keyof typeof fields]?.overridden).toBe(true)
    }
  })

  it('rejects malformed request bodies before applying a patch', () => {
    expect(parseSettingsBody('{')).toMatchObject({ ok: false })
    expect(parseSettingsBody('{"values":[]}')).toMatchObject({ ok: false })
    expect(parseSettingsBody('{"reset":[1]}')).toMatchObject({ ok: false })
    expect(parseSettingsBody('{"values":{"recall":"off"}}')).toEqual({
      values: { recall: 'off' }, reset: undefined, confirmWrite: false,
    })
  })
})
