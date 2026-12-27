import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { _resetCatchupForTesting, catchupState, catchupSummary, startMemoryCatchup } from '../src/catchup-boot.ts'
import { isTestProcess } from '../src/test-env.ts'
import { runCore } from '../src/utils.ts'
import type { PluginConfig } from '../src/types.ts'

vi.mock('../src/utils.ts', () => ({ runCore: vi.fn() }))

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'src')

const nextTick = (): Promise<void> => new Promise((resolve) => setImmediate(resolve))

function cfg(overrides: Partial<PluginConfig> = {}): PluginConfig {
  return {
    vaultPath: '/tmp/vault',
    pythonPath: 'python',
    corePath: '/tmp/core',
    catchupMode: 'write',
    agentName: 'dsh-desktop',
    agentNameSource: 'profile',
    ...overrides,
  }
}

beforeEach(() => {
  _resetCatchupForTesting()
})

afterEach(() => {
  _resetCatchupForTesting()
  vi.restoreAllMocks()
})

describe('startMemoryCatchup', () => {
  it('fires the runner once immediately and records the report line', async () => {
    const runner = vi.fn().mockResolvedValue({ ok: true, output: 'promote: ran\nforget: skipped\n{"promote": true}' })
    startMemoryCatchup(cfg(), runner)
    await nextTick()
    expect(runner).toHaveBeenCalledTimes(1)
    expect(catchupSummary()).toBe('{"promote": true}')
  })

  it('keeps a catch-up child on the vault resolved before its config changes', async () => {
    const home = mkdtempSync(join(tmpdir(), 'um-catchup-pinned-'))
    try {
      const configPath = join(home, 'config.yaml')
      const vaultA = join(home, 'vault-a')
      const vaultB = join(home, 'vault-b')
      writeFileSync(configPath, `vault: ${vaultA}\n`)
      writeFileSync(join(home, 'vault_probe.py'), [
        'from unified_memory.infra.config import resolve_vault',
        'print(resolve_vault())',
      ].join('\n'))
      const core = await vi.importActual<typeof import('../src/utils.ts')>('../src/utils.ts')
      const env = {
        HOME: home,
        USERPROFILE: home,
        UNIFIED_MEMORY_CONFIG: configPath,
        UNIFIED_MEMORY_VAULT: '',
      }
      const selected = core.resolveConfig({
        pythonPath: process.platform === 'win32' ? 'python' : 'python3',
      }, { env })
      expect(selected.vaultPath).toBe(vaultA)
      writeFileSync(configPath, `vault: ${vaultB}\n`)

      let finish!: (value: Awaited<ReturnType<typeof core.runCore>>) => void
      const completed = new Promise<Awaited<ReturnType<typeof core.runCore>>>((resolve) => {
        finish = resolve
      })
      const runner = vi.fn(async (fixedCfg) => {
        const result = await core.runCore(fixedCfg, [], {
          module: 'vault_probe',
          env: { ...env, PYTHONPATH: home },
        })
        finish(result)
        return result
      })
      startMemoryCatchup(selected, runner)
      await nextTick()
      const result = await completed

      expect(runner).toHaveBeenCalledTimes(1)
      expect(result.ok, result.error).toBe(true)
      expect(result.output.trim()).toBe(vaultA)
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })

  it('parses real --json when a held conflict counts as a completed daily run', async () => {
    const home = mkdtempSync(join(tmpdir(), 'um-catchup-'))
    try {
      const vaultPath = join(home, 'vault')
      const context = join(vaultPath, '50-Agent-Context')
      const inbox = join(context, 'Agent提交区')
      const source = 'tester-20261028-01.md'
      writeFileSync(join(home, 'config.yaml'), 'digest.enabled: false\n')
      mkdirSync(inbox, { recursive: true })
      writeFileSync(join(context, '常用路径与环境.md'), '- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old.md）\n')
      writeFileSync(join(inbox, source), '- 同步端口为 9443\n')
      const config = cfg({
        vaultPath,
        corePath: join(SRC, '..', 'core'),
        pythonPath: process.platform === 'win32' ? 'python' : 'python3',
      })
      const core = await vi.importActual<typeof import('../src/utils.ts')>('../src/utils.ts')
      const result = await core.runCore(config, ['--json'], {
        module: 'unified_memory.catchup',
        env: {
          HOME: home, USERPROFILE: home, PYTHONDONTWRITEBYTECODE: '1', PYTHONUTF8: '1',
          UNIFIED_MEMORY_CONFIG: join(home, 'config.yaml'), UNIFIED_MEMORY_CATCHUP_MODE: 'write',
          UNIFIED_MEMORY_INDEX_DB: join(home, 'index.db'), UNIFIED_MEMORY_JOURNAL_DIR: join(home, 'journal'),
          UNIFIED_MEMORY_STATE_DIR: join(home, 'state'), UNIFIED_MEMORY_HOOK_STATE: join(home, 'hooks'),
        },
      })
      expect(result.ok, result.error).toBe(true)
      startMemoryCatchup(config, async () => result)
      await nextTick()
      expect(catchupState().failed).toBe(false)
      expect(catchupSummary()).toContain('promote partial · forget ran')
      expect(JSON.parse(result.output).jobs.promote).toMatchObject({
        status: 'partial', stamped: true, promoted: 0, conflicts: 1, held_conflict: [source],
      })
      expect(result.output).not.toContain('同步端口')
    } finally {
      rmSync(home, { recursive: true, force: true })
    }
  })

  it('keeps a structured report and retry status after a non-zero catch-up exit', async () => {
    vi.mocked(runCore).mockResolvedValue({
      ok: false,
      output: JSON.stringify({
        jobs: {
          promote: { status: 'partial', stamped: false, archive_failed: ['source.md'] },
          forget: { status: 'ran' },
        },
      }),
      error: 'memory core failed (1): promote needs retry',
    })
    await withRunnerEnv({}, async () => {
      startMemoryCatchup(cfg())
      await nextTick()
    })
    expect(runCore).toHaveBeenCalledWith(
      cfg(),
      ['--json'],
      expect.objectContaining({ module: 'unified_memory.catchup', keepOutputOnFailure: true }),
    )
    expect(catchupSummary()).toBe('promote partial · forget ran · retry yes')
    expect(catchupState()).toMatchObject({ ran: true, failed: true })
  })

  it('never fires without a configured vault', async () => {
    const runner = vi.fn()
    startMemoryCatchup(cfg({ vaultPath: '' }), runner)
    await nextTick()
    expect(runner).not.toHaveBeenCalled()
    expect(catchupSummary()).toBeNull()
  })

  it('starts only once per process', async () => {
    const runner = vi.fn().mockResolvedValue({ ok: true, output: '{"promote": false}' })
    startMemoryCatchup(cfg(), runner)
    startMemoryCatchup(cfg(), runner)
    await nextTick()
    expect(runner).toHaveBeenCalledTimes(1)
  })

  it('records a failure instead of throwing it away', async () => {
    const runner = vi.fn().mockRejectedValue(new Error('python gone'))
    startMemoryCatchup(cfg(), runner)
    await nextTick()
    expect(catchupSummary()).toContain('python gone')
  })

  it('hands the default runner exactly [--json] — --run is not a declared flag', async () => {
    // The regression: defaultRunner passed ['--run', '--json'], but
    // catchup.py's argparse declares only --vault / --check / --json. argparse
    // exits 2 on the undeclared flag, runCore's err branch carries an empty
    // output, and every boot/hourly pass logged one bare "catch-up failed"
    // line — the missed 03:00 promotion and Monday 04:00 forgetting never
    // replayed. The injected-runner tests above cannot see the argv, so this
    // one pins the real runCore call.
    // The default runner is also guarded by isTestProcess(); that guard reads
    // the env at call time, so clearing it here exercises the production path.
    vi.mocked(runCore).mockClear()
    vi.mocked(runCore).mockResolvedValue({ ok: true, output: '{"promote": false}' })
    let decision = ''
    await withRunnerEnv({}, async () => {
      decision = startMemoryCatchup(cfg())
      await nextTick()
    })
    expect(decision).toBe('started')
    expect(runCore).toHaveBeenCalledTimes(1)
    expect(runCore).toHaveBeenLastCalledWith(cfg(), ['--json'], expect.objectContaining({ module: 'unified_memory.catchup' }))
    expect(JSON.stringify(vi.mocked(runCore).mock.calls[0][1])).not.toContain('--run')
  })

  it('keeps the default runner off under node --test, which sets only NODE_TEST_CONTEXT', async () => {
    // The regression: `npm run test:node` applied the plugin with no vaultPath,
    // resolveConfig fell back to the developer's real ~/.unified-memory.yaml,
    // and this guard — checking only VITEST and NODE_ENV — let a write-mode
    // catch-up run against that vault. runCore is mocked here, so a broken
    // guard is recorded instead of spawned.
    vi.mocked(runCore).mockClear()
    const vault = mkdtempSync(join(tmpdir(), 'uam-catchup-vault-'))
    try {
      let decision = ''
      await withRunnerEnv({ NODE_TEST_CONTEXT: 'child-v8' }, async () => {
        decision = startMemoryCatchup(cfg({ vaultPath: vault }))
        await nextTick()
      })
      expect(decision).toBe('skipped-test-process')
      expect(runCore).not.toHaveBeenCalled()
      expect(catchupSummary()).toBeNull()
      expect(readdirSync(vault)).toEqual([])
    } finally {
      rmSync(vault, { recursive: true, force: true })
    }
  })

  it.each([
    ['VITEST', { VITEST: 'true' }],
    ['NODE_ENV=test', { NODE_ENV: 'test' }],
    ['NODE_TEST_CONTEXT', { NODE_TEST_CONTEXT: 'child-v8' }],
  ])('skips the default runner when only %s marks a test runner', async (_label, extra) => {
    vi.mocked(runCore).mockClear()
    let decision = ''
    await withRunnerEnv(extra, async () => {
      decision = startMemoryCatchup(cfg())
      await nextTick()
    })
    expect(decision).toBe('skipped-test-process')
    expect(runCore).not.toHaveBeenCalled()
  })

  it('forces the default runner into read-only mode when configured', async () => {
    vi.mocked(runCore).mockClear()
    vi.mocked(runCore).mockResolvedValue({ ok: true, output: '{"promote": true, "mode": "read_only"}' })
    await withRunnerEnv({}, async () => {
      startMemoryCatchup(cfg({ catchupMode: 'check' }))
      await nextTick()
    })
    expect(runCore).toHaveBeenLastCalledWith(
      expect.objectContaining({ catchupMode: 'check' }),
      ['--check', '--json'],
      expect.objectContaining({ env: { UNIFIED_MEMORY_CATCHUP_MODE: 'check' } }),
    )
  })

  it('does not start any child for an invalid write policy', async () => {
    const runner = vi.fn()
    expect(startMemoryCatchup(cfg({ catchupMode: 'invalid' }), runner)).toBe('invalid-mode')
    await nextTick()
    expect(runner).not.toHaveBeenCalled()
    expect(catchupSummary()).toContain('catchupMode')
  })

  it('reports why it did not start', () => {
    expect(startMemoryCatchup(cfg({ vaultPath: '' }), vi.fn())).toBe('no-vault')
    expect(startMemoryCatchup(cfg(), vi.fn())).toBe('already-started')
  })
})

describe('isTestProcess', () => {
  it('recognises each runner signal and nothing else', () => {
    expect(isTestProcess({})).toBe(false)
    expect(isTestProcess({ NODE_ENV: 'production' })).toBe(false)
    expect(isTestProcess({ VITEST: 'true' })).toBe(true)
    expect(isTestProcess({ NODE_ENV: 'test' })).toBe(true)
    expect(isTestProcess({ NODE_TEST_CONTEXT: 'child-v8' })).toBe(true)
  })

  it('is the single guard both boot passes use', () => {
    // Two private copies drifted once (only one learned NODE_TEST_CONTEXT);
    // the catch-up copy's gap is what reached a live vault.
    for (const file of ['catchup-boot.ts', 'upgrade-boot.ts']) {
      const source = readFileSync(join(SRC, file), 'utf8')
      expect(source, file).toContain("import { isTestProcess } from './test-env.ts'")
      expect(source, file).not.toMatch(/function isTestProcess/)
    }
  })
})

/** Run `body` with every test-runner signal cleared, then `extra` applied. */
async function withRunnerEnv(extra: Record<string, string>, body: () => Promise<void>): Promise<void> {
  const keys = ['VITEST', 'NODE_ENV', 'NODE_TEST_CONTEXT']
  const saved = keys.map((key) => [key, process.env[key]] as const)
  for (const key of keys) delete process.env[key]
  Object.assign(process.env, extra)
  try {
    await body()
  } finally {
    for (const [key, value] of saved) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  }
}
