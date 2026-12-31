import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { applySettingsPatch, SETTINGS_KEYS } from '../src/route-settings.ts'
import { Config, NS, validate } from '../src/settings-namespace.ts'
import { resolveConfig } from '../src/utils.ts'

/** Schema-resolved plain values; volatile fields carry getters on 0.4.1+. */
function resolved(schemaResult: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(schemaResult).map(([key, value]) => [
    key, value && typeof value === 'object' && typeof (value as { get?: unknown }).get === 'function'
      ? (value as { get: () => unknown }).get() : value,
  ]))
}

describe('memory settings namespace', () => {
  it('declares exactly the existing eleven fields with their unconfigured defaults', () => {
    expect(NS).toBe('dsh-unified-agent-memory')
    expect(Object.keys(Config.dict!)).toEqual(SETTINGS_KEYS)
    expect(resolved(Config({}))).toEqual({
      vaultPath: '', pythonPath: 'python', corePath: fileURLToPath(new URL('../core', import.meta.url)),
      agentName: 'dsh', catchupMode: 'write', recall: 'auto', recallLimit: 5,
      recallMaxChars: 1600, recallMinQueryChars: 6, recallTimeoutMs: 8000, recallInstructions: true,
    })
  })

  it('does not turn defaults into overrides that mask the environment or host profile', () => {
    expect(validate({})).toEqual({ ok: true, values: {} })
    const result = validate({ recallLimit: '8', recallInstructions: false })
    expect(result).toEqual({ ok: true, values: { recallLimit: 8, recallInstructions: false } })
    if (!result.ok) throw new Error(result.error)
    const env = { UNIFIED_MEMORY_VAULT: '/vault', UNIFIED_MEMORY_CATCHUP_MODE: 'check', UNIFIED_MEMORY_RECALL: 'off' }
    expect(resolveConfig(result.values, { env, profile: 'desktop' })).toMatchObject({
      vaultPath: '/vault', agentName: 'dsh-desktop', catchupMode: 'check', recall: 'off',
      recallLimit: 8, recallInstructions: false,
    })
  })

  it('accepts a complete set of overrides and normalizes numbers just like the route', () => {
    const input = {
      vaultPath: '/vault', pythonPath: 'bin/python3', corePath: 'D:\\core',
      agentName: '1.a-b_' + 'x'.repeat(58), catchupMode: 'check', recall: 'always',
      recallLimit: '9', recallMaxChars: '2400', recallMinQueryChars: '0', recallTimeoutMs: '12000',
      recallInstructions: false,
    } as const
    const values = { ...input, recallLimit: 9, recallMaxChars: 2400, recallMinQueryChars: 0, recallTimeoutMs: 12000 }
    expect(validate(input)).toEqual({ ok: true, values })
    expect(applySettingsPatch({}, { values: input })).toEqual({ ok: true, config: values })
    expect(resolved(Config(values))).toEqual(values)
    expect(input.recallLimit).toBe('9')
  })

  it.each([
    ['recallLimit', 1, 20],
    ['recallMaxChars', 200, 20_000],
    ['recallMinQueryChars', 0, 200],
    ['recallTimeoutMs', 1000, 60_000],
  ] as const)('enforces inclusive integer bounds for %s', (key, min, max) => {
    for (const value of [min, max]) {
      expect(resolved(Config({ [key]: value }))[key]).toBe(value)
      expect(validate({ [key]: String(value) })).toEqual({ ok: true, values: { [key]: value } })
    }
    for (const value of [min - 1, max + 1, min + 0.5, NaN, Infinity, ' ', false]) {
      expect(() => Config({ [key]: value })).toThrow()
      expect(validate({ [key]: value })).toMatchObject({ ok: false, field: key })
    }
  })

  it('accepts supported path forms, text lengths, and both modes of lifecycle operation', () => {
    for (const vaultPath of ['/vault', '\\vault', 'C:/vault', 'C:\\vault']) {
      const values = { vaultPath, pythonPath: 'p'.repeat(4096), catchupMode: 'write', recall: 'off' } as const
      expect(resolved(Config(values))).toMatchObject(values)
      expect(validate(values)).toEqual({ ok: true, values })
    }
  })

  it.each([
    ['vaultPath', 'relative/vault'], ['corePath', 'C:relative'], ['pythonPath', 42],
    ['pythonPath', 'p'.repeat(4097)], ['vaultPath', '/' + 'x'.repeat(4096)],
    ['agentName', '-first'], ['agentName', 'a'.repeat(65)], ['agentName', '不合法'],
    ['catchupMode', 'invalid'], ['catchupMode', 'WRITE'], ['recall', ' auto '],
    ['recallInstructions', 'false'], ['recallInstructions', 0],
  ] as const)('rejects invalid %s without applying the rest of a patch', (key, value) => {
    const input = { recallLimit: 3, [key]: value }
    expect(() => Config(input)).toThrow()
    const result = validate(input)
    expect(result).toMatchObject({ ok: false, field: key })
    expect(result).toEqual(applySettingsPatch({}, { values: input }))
  })

  it('rejects malformed inputs and keys outside the namespace', () => {
    for (const input of [null, undefined, [], 1, 'auto', true]) expect(validate(input).ok).toBe(false)
    for (const key of ['unknown', 'constructor', '__proto__', 'confirmWrite']) {
      expect(validate({ [key]: true })).toMatchObject({ ok: false, field: key })
    }
  })

  it('keeps implicit deletion exclusive to the old route; the namespace uses unset', () => {
    for (const key of SETTINGS_KEYS) {
      for (const value of [null, '']) {
        const values = { [key]: value }
        expect(validate(values)).toMatchObject({ ok: false, field: key })
        expect(applySettingsPatch({ [key]: 1, other: true }, { values })).toEqual({ ok: true, config: { other: true } })
      }
    }
  })
})
