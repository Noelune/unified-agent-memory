import { describe, expect, it, vi } from 'vitest'
import * as fs from 'node:fs'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  applySettingsPatch, buildSettingsPayload, parseSettingsBody,
} from '../src/route-settings.ts'

vi.mock('node:fs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('node:fs')>()
  return { ...actual, readFileSync: vi.fn(actual.readFileSync) }
})

const env = {
  UNIFIED_MEMORY_VAULT: 'C:/automatic-vault',
  UNIFIED_MEMORY_PYTHON: 'python3',
  UNIFIED_MEMORY_COREPATH: 'C:/automatic-core',
  UNIFIED_MEMORY_AGENT: undefined,
  UNIFIED_MEMORY_CATCHUP_MODE: 'check',
  UNIFIED_MEMORY_RECALL: 'always',
} as Record<string, string | undefined>

describe('settings route model', () => {
  it('attributes equal values to the winning branch, independently of override presence', () => {
    const home = mkdtempSync(join(tmpdir(), 'settings-source-'))
    const file = join(home, 'chosen.yaml')
    try {
      writeFileSync(file, 'vault: /same')
      const options = { env: { UNIFIED_MEMORY_CONFIG: file, UNIFIED_MEMORY_VAULT: '' } }
      const payload = buildSettingsPayload({ vaultPath: '', recall: 'bad', recallLimit: 5 }, options)
      const field = (key: string) => payload.fields.find(item => item.key === key)
      expect(field('vaultPath')).toMatchObject({ value: '/same', source: '核心配置文件', overridden: true })
      expect(field('recall')).toMatchObject({ value: 'auto', source: '内置默认', overridden: true })
      expect(field('recallLimit')).toMatchObject({ value: 5, source: '宿主配置' })
      expect(field('recallInstructions')).toMatchObject({ value: true, source: '内置默认' })
      expect(JSON.stringify(payload)).not.toContain(file)
      options.env.UNIFIED_MEMORY_VAULT = '/same'
      expect(buildSettingsPayload({}, options).fields.find(item => item.key === 'vaultPath')?.source).toBe('环境变量')
      expect(buildSettingsPayload({ vaultPath: '/same' }, options).fields.find(item => item.key === 'vaultPath')?.source).toBe('宿主配置')
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })

  it('distinguishes an absent vault from an unreadable default file without exposing its location', () => {
    const home = mkdtempSync(join(tmpdir(), 'settings-default-'))
    const file = join(home, '.unified-memory.yaml')
    const vault = () => buildSettingsPayload({}, { env: { HOME: home, USERPROFILE: home } }).fields.find(item => item.key === 'vaultPath')
    try {
      expect(vault()).toMatchObject({ value: '', source: '未命中', overridden: false })
      writeFileSync(file, 'other: value')
      expect(vault()?.source).toBe('未命中')
      writeFileSync(file, 'not a mapping')
      expect(vault()?.source).toBe('不可判别')
      writeFileSync(file, Buffer.from([0xff]))
      expect(vault()).toMatchObject({ value: '', source: '不可判别' })
      expect(JSON.stringify(vault())).not.toContain(home)
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })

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
    expect(applySettingsPatch({ recall: 'auto' }, { reset: ['remoteEnabled'] })).toMatchObject({ ok: false, field: 'remoteEnabled' })
  })

  it('rejects invalid enum values and every numeric limit edge', () => {
    expect(applySettingsPatch({}, { values: { catchupMode: 'invalid' } })).toMatchObject({ ok: false, field: 'catchupMode' })
    expect(applySettingsPatch({}, { values: { recall: 'sometimes' } })).toMatchObject({ ok: false, field: 'recall' })

    const limits = [
      ['recallLimit', 1, 20, 0, 21],
      ['recallMaxChars', 200, 20_000, 199, 20_001],
      ['recallMinQueryChars', 0, 200, -1, 201],
      ['recallTimeoutMs', 1_000, 60_000, 999, 60_001],
    ] as const
    for (const [key, min, max, below, above] of limits) {
      expect(applySettingsPatch({}, { values: { [key]: min } })).toEqual({ ok: true, config: { [key]: min } })
      expect(applySettingsPatch({}, { values: { [key]: max } })).toEqual({ ok: true, config: { [key]: max } })
      expect(applySettingsPatch({}, { values: { [key]: below } })).toMatchObject({ ok: false, field: key })
      expect(applySettingsPatch({}, { values: { [key]: above } })).toMatchObject({ ok: false, field: key })
    }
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
    expect(payload.fields.map((field) => field.key)).toEqual([
      'vaultPath', 'pythonPath', 'corePath', 'agentName', 'catchupMode',
      'recall', 'recallLimit', 'recallMaxChars', 'recallMinQueryChars',
      'recallTimeoutMs', 'recallInstructions',
    ])
    const fields = Object.fromEntries(payload.fields.map((field) => [field.key, field]))
    for (const [key, value] of Object.entries(values)) {
      expect(fields[key as keyof typeof fields]?.value).toBe(value)
      expect(fields[key as keyof typeof fields]?.source).toBe('宿主配置')
      expect(fields[key as keyof typeof fields]?.overridden).toBe(true)
    }
  })

  it('parses and applies all three settings inputs together', () => {
    const input = { values: { recallLimit: 8 }, reset: ['recall'], confirmWrite: true }
    const body = parseSettingsBody(JSON.stringify(input))
    expect(body).toEqual(input)
    if ('error' in body) throw new Error(body.error)
    expect(applySettingsPatch({ recall: 'off' }, body)).toEqual({ ok: true, config: input.values })
  })

  it.each([
    [{ values: [] }, 'values 必须是对象'],
    [{ reset: [1] }, 'reset 必须是字段名数组'],
    [{ confirmWrite: 'true' }, 'confirmWrite 必须是布尔值'],
  ] as const)('returns the same structural error at both entry points (#%#)', (input, error) => {
    const failure = { ok: false, error }
    expect(parseSettingsBody(JSON.stringify(input))).toStrictEqual(failure)
    expect(applySettingsPatch({}, input as never)).toStrictEqual(failure)
  })

  it('rejects malformed request bodies before applying a patch', () => {
    expect(parseSettingsBody('{')).toMatchObject({ ok: false })
    expect(parseSettingsBody('{"unexpected":true}')).toMatchObject({ ok: false, field: 'unexpected' })
    expect(applySettingsPatch({}, { unexpected: true } as never)).toMatchObject({ ok: false, field: 'unexpected' })
    expect(parseSettingsBody('{"values":{"recall":"off"}}')).toEqual({
      values: { recall: 'off' }, reset: undefined, confirmWrite: false,
    })
  })
})

describe('settings snapshot config reads', () => {
  function readCount(home: string, env: Record<string, string | undefined>) {
    const readFile = vi.mocked(fs.readFileSync)
    readFile.mockClear()
    try {
      const payload = buildSettingsPayload(
        { recallLimit: 8 },
        { env: { HOME: home, USERPROFILE: home, ...env }, profile: 'desktop' },
      )
      const reads = readFile.mock.calls.filter(([path]) => String(path).startsWith(home)).length
      return { payload, reads }
    } finally {
      readFile.mockClear()
    }
  }

  function field(payload: ReturnType<typeof buildSettingsPayload>, key: string) {
    return payload.fields.find((item) => item.key === key)!
  }

  it('counts reads and preserves environment override fallback', () => {
    const home = mkdtempSync(join(tmpdir(), 'uam-settings-env-'))
    try {
      const result = readCount(home, { UNIFIED_MEMORY_VAULT: '/env/path' })
      expect(result.reads).toBe(1)
      expect(field(result.payload, 'vaultPath')).toMatchObject({
        value: '/env/path', fallback: '/env/path',
      })
      expect(field(result.payload, 'recallLimit')).toMatchObject({ value: 8, fallback: 5 })
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })

  it('counts reads and preserves explicit config fallback', () => {
    const home = mkdtempSync(join(tmpdir(), 'uam-settings-file-'))
    try {
      const configPath = join(home, 'config.yaml')
      writeFileSync(configPath, 'vault: "/file/path"\n')
      const result = readCount(home, { UNIFIED_MEMORY_CONFIG: configPath })
      expect(result.reads).toBe(1)
      expect(field(result.payload, 'vaultPath')).toMatchObject({
        value: '/file/path', fallback: '/file/path',
      })
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })

  it('counts reads and preserves damaged default config fallback', () => {
    const home = mkdtempSync(join(tmpdir(), 'uam-settings-damaged-'))
    try {
      writeFileSync(join(home, '.unified-memory.yaml'), 'not valid: config: content\n')
      const result = readCount(home, {})
      expect(result.reads).toBe(1)
      expect(field(result.payload, 'vaultPath')).toMatchObject({ value: '', fallback: '' })
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })
})
