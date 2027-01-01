import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { _resetCatchupForTesting, catchupObservation, catchupState, catchupSummary, refreshCatchupScope, startMemoryCatchup, stopMemoryCatchup } from '../src/catchup-boot.ts'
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
    recall: 'auto',
    recallLimit: 5,
    recallMaxChars: 1600,
    recallMinQueryChars: 6,
    recallTimeoutMs: 8000,
    recallInstructions: true,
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
  it('N02 waits for actual spawn and does not turn a one-shot report into a plugin check', async () => {
    const config = cfg()
    let finish!: (value: { ok: boolean; output: string }) => void
    vi.mocked(runCore).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await withRunnerEnv({}, async () => {
      startMemoryCatchup(config)
      await nextTick()
      expect(catchupObservation(config)).toMatchObject({ doing: null, startedAt: null })
      vi.mocked(runCore).mock.calls.at(-1)?.[2]?.onSpawn?.()
      expect(catchupObservation(config)).toMatchObject({ doing: 'catchup', startedAt: expect.any(String) })
      finish({ ok: true, output: JSON.stringify({ source: 'lifecycle_once', effectiveMode: 'check',
        check: { scope: 'due', runId: 'once', result: 'complete', finishedAt: new Date().toISOString() } }) })
      await nextTick()
      expect(catchupObservation(config)).toMatchObject({ doing: null, check: null, mode: null })
    })
  })

  it('N03 keeps a failed terminal check on nonzero exit but rejects an older completion time', async () => {
    const config = cfg()
    for (const old of [true, false]) {
      const runner = async () => ({ ok: false, output: JSON.stringify({ effectiveMode: 'write', check: {
        scope: 'patrol', runId: 'failed-run', result: 'failed', finishedAt: old ? '2000-01-01T00:00:00Z' : new Date().toISOString(),
      } }) })
      startMemoryCatchup(config, runner)
      await nextTick()
      expect(catchupObservation(config)?.check?.result ?? null).toBe(old ? null : 'failed')
      stopMemoryCatchup(config)
    }
  })

  it('N01/N02/N04 publishes only a running child and its own receipt, with an actual cross-day timer', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-12-29T23:30:00Z'))
      const config = cfg()
      let finish!: (value: { ok: boolean; output: string }) => void
      const runner = () => new Promise<{ ok: boolean; output: string }>(resolve => { finish = resolve })
      expect(catchupObservation(config)).toBeNull()
      startMemoryCatchup(config, runner)
      expect(catchupObservation(config)).toMatchObject({ state: null, mode: null, doing: null, check: null })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)).toMatchObject({ state: 'running', doing: 'catchup', mode: null,
        nextDueAt: '2026-12-30T00:30:00.000Z', startedAt: '2026-12-29T23:30:00.000Z' })
      await vi.advanceTimersByTimeAsync(2000)
      const check = { runId: 'one', scope: 'due', finishedAt: new Date().toISOString(), result: 'partial' }
      finish({ ok: true, output: JSON.stringify({ effectiveMode: 'check', check, taskDueAt: '2026-12-30T01:15:00Z' }) })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)).toMatchObject({ state: 'idle', mode: 'check', doing: null, check,
        taskDueAt: '2026-12-30T01:15:00Z', nextDueAt: '2026-12-30T00:30:00.000Z', finishedAt: check.finishedAt })
      vi.setSystemTime(new Date('2026-12-30T00:31:00Z'))
      expect(catchupObservation(config)).toMatchObject({ state: 'stale', doing: null, nextDueAt: null, check })
      stopMemoryCatchup(config)
      expect(catchupObservation(config)).toBeNull()
      startMemoryCatchup(config, runner)
      expect(catchupObservation(config)).toMatchObject({ mode: null, check: null, nextDueAt: '2026-12-30T01:31:00.000Z' })
    } finally {
      stopMemoryCatchup()
      vi.useRealTimers()
    }
  })

  it('wakes again after an unresponsive pass and ignores its late completion', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-11-01T01:30:00-04:00'))
      const config = cfg()
      let release!: (value: { ok: boolean; output: string }) => void
      const stalled = new Promise<{ ok: boolean; output: string }>(resolve => { release = resolve })
      const runner = vi.fn().mockReturnValueOnce(stalled).mockResolvedValue({ ok: true, output: '{"promote":true}' })
      startMemoryCatchup(config, runner)
      await vi.advanceTimersByTimeAsync(600_001)
      expect(catchupObservation(config)?.state).toBe('timeout')
      await vi.advanceTimersByTimeAsync(2_999_998)
      expect(runner).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(1)
      expect(runner).toHaveBeenCalledTimes(2)
      expect(catchupObservation(config)?.state).toBe('idle')
      release({ ok: false, output: '' })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)?.state).toBe('idle')
      await vi.advanceTimersByTimeAsync(3_600_000)
      expect(runner).toHaveBeenCalledTimes(3)
    } finally {
      stopMemoryCatchup()
      vi.useRealTimers()
    }
  })

  it('N02 clears timeout and crash activity and rejects completions after timeout or a scope change', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-12-29T23:30:00Z'))
      const config = cfg()
      let finish!: (value: { ok: boolean; output: string }) => void
      let calls = 0
      const runner = () => new Promise<{ ok: boolean; output: string }>(resolve => { calls += 1; finish = resolve })
      startMemoryCatchup(config, runner)
      await vi.advanceTimersByTimeAsync(600_001)
      expect(catchupObservation(config)).toMatchObject({ state: 'timeout', doing: null, check: null })
      finish({ ok: true, output: '{}' })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)?.state).toBe('timeout')
      await vi.advanceTimersByTimeAsync(3_000_000)
      expect(calls).toBe(2)
      config.vaultPath = '/other-vault'
      expect(catchupObservation(config)).toMatchObject({ state: null, doing: null, check: null })
      finish({ ok: true, output: '{"effectiveMode":"write"}' })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)?.mode).toBeNull()
      stopMemoryCatchup()
      startMemoryCatchup(config, async () => { throw new Error('crash') })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)).toMatchObject({ state: 'failed', doing: null, check: null })
    } finally {
      stopMemoryCatchup()
      vi.useRealTimers()
    }
  })

  it('fires the runner once immediately and records the report line', async () => {
    const runner = vi.fn().mockResolvedValue({ ok: true, output: 'promote: ran\nforget: skipped\n{"promote": true}' })
    startMemoryCatchup(cfg(), runner)
    await nextTick()
    expect(runner).toHaveBeenCalledTimes(1)
    expect(catchupSummary()).toBe('{"promote": true}')
  })

  it('arms an earlier task deadline and recomputes the next wake after the pass', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-12-29T23:30:00Z'))
      const config = cfg()
      const report = (runId: string, taskDueAt: string) => JSON.stringify({
        effectiveMode: 'check',
        check: { runId, scope: 'due', finishedAt: new Date().toISOString(), result: 'complete' },
        taskDueAt,
      })
      const runner = vi.fn()
        .mockResolvedValueOnce({ ok: true, output: report('first', '2026-12-29T23:40:00Z') })
        .mockResolvedValueOnce({ ok: true, output: report('second', '2026-12-30T00:10:00Z') })
      startMemoryCatchup(config, runner)
      await vi.advanceTimersByTimeAsync(0)
      expect(runner).toHaveBeenCalledTimes(1)
      expect(catchupObservation(config)?.nextDueAt).toBe('2026-12-29T23:40:00.000Z')
      await vi.advanceTimersByTimeAsync(9 * 60 * 1000)
      expect(runner).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(60 * 1000)
      expect(runner).toHaveBeenCalledTimes(2)
      expect(catchupObservation(config)?.nextDueAt).toBe('2026-12-30T00:10:00.000Z')
    } finally {
      stopMemoryCatchup()
      vi.useRealTimers()
    }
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

  it('rechecks live vault and mode before each scheduled pass after settings changes', async () => {
    vi.useFakeTimers()
    try {
      const live = cfg({ catchupMode: 'check' })
      const runner = vi.fn().mockResolvedValue({ ok: true, output: '{}' })
      expect(startMemoryCatchup(live, runner)).toBe('started')
      live.catchupMode = 'invalid'
      await vi.advanceTimersByTimeAsync(0)
      expect(runner).not.toHaveBeenCalled()
      expect(catchupState().failed).toBe(true)
      live.catchupMode = 'check'
      live.vaultPath = ''
      await vi.advanceTimersToNextTimerAsync()
      expect(runner).not.toHaveBeenCalled()
      live.vaultPath = '/other-vault'
      await vi.advanceTimersToNextTimerAsync()
      expect(runner).toHaveBeenCalledExactlyOnceWith(live)
    } finally {
      vi.useRealTimers()
    }
  })

  it('reports why it did not start', () => {
    expect(startMemoryCatchup(cfg({ vaultPath: '' }), vi.fn())).toBe('no-vault')
    expect(startMemoryCatchup(cfg(), vi.fn())).toBe('started')
  })

  it('starts on a later call after no-vault and invalid-mode are fixed', async () => {
    const runner = vi.fn().mockResolvedValue({ ok: true, output: '{}' })
    expect(startMemoryCatchup(cfg({ vaultPath: '' }), runner)).toBe('no-vault')
    expect(startMemoryCatchup(cfg({ catchupMode: 'invalid' }), runner)).toBe('invalid-mode')
    expect(startMemoryCatchup(cfg(), runner)).toBe('started')
    await nextTick()
    expect(runner).toHaveBeenCalledTimes(1)
  })

  it('reports a scheduled hourly pass as running, not stale, while the child is in flight', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-12-31T07:00:00Z'))
      let calls = 0
      let finishSecond!: (value: { ok: boolean; output: string }) => void
      const runner = () => {
        calls += 1
        if (calls === 1) return Promise.resolve({ ok: true, output: JSON.stringify({ promote: false }) })
        return new Promise<{ ok: boolean; output: string }>(resolve => { finishSecond = resolve })
      }
      const config = cfg()
      startMemoryCatchup(config, runner)
      await vi.advanceTimersByTimeAsync(0)
      expect(calls).toBe(1)
      await vi.advanceTimersByTimeAsync(60 * 60 * 1000)
      expect(calls).toBe(2)
      expect(catchupObservation(config)).toMatchObject({ state: 'running', doing: 'catchup', reason: null })
      expect(catchupObservation(config)?.nextDueAt).not.toBeNull()
      finishSecond({ ok: true, output: '{}' })
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)).toMatchObject({ state: 'idle', doing: null, reason: null })
    } finally {
      vi.useRealTimers()
    }
  })

  it('clears a previous check when a pass fails without a fresh receipt', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-12-31T07:00:00Z'))
      let calls = 0
      const runner = async () => {
        calls += 1
        if (calls === 1) return { ok: true, output: JSON.stringify({ effectiveMode: 'write', check: {
          scope: 'patrol', runId: 'goodrun', result: 'complete', finishedAt: new Date().toISOString() } }) }
        return { ok: false, output: JSON.stringify({ effectiveMode: 'write', jobs: { doctor: { status: 'failed' } } }) }
      }
      const config = cfg()
      startMemoryCatchup(config, runner)
      await vi.advanceTimersByTimeAsync(0)
      expect(catchupObservation(config)?.check?.result).toBe('complete')
      await vi.advanceTimersByTimeAsync(60 * 60 * 1000)
      expect(catchupObservation(config)).toMatchObject({ state: 'failed', reason: 'catchup_failed', check: null })
    } finally {
      vi.useRealTimers()
    }
  })

  it('coalesces scope changes during a pass and runs only the latest scope after it exits', async () => {
    const config = cfg()
    let finish!: () => void
    const scopes: string[] = []
    const runner = async (current: PluginConfig) => {
      scopes.push(current.vaultPath)
      if (scopes.length === 1) await new Promise<void>(resolve => { finish = resolve })
      return { ok: true, output: current.vaultPath }
    }
    startMemoryCatchup(config, runner)
    await nextTick()
    for (const vault of ['/middle', '/latest']) {
      config.vaultPath = vault
      refreshCatchupScope(config, true)
      await nextTick()
      expect(scopes).toEqual(['/tmp/vault'])
    }
    finish()
    await nextTick()
    await nextTick()
    expect(scopes).toEqual(['/tmp/vault', '/latest'])
    expect(catchupState(config).detail).toBe('/latest')
  })

  it('kicks an immediate pass when settings change the catchup scope', async () => {
    vi.useFakeTimers()
    try {
      const config = cfg()
      const runner = vi.fn().mockResolvedValue({ ok: true, output: '{}' })
      startMemoryCatchup(config, runner)
      await vi.advanceTimersByTimeAsync(0)
      expect(runner).toHaveBeenCalledTimes(1)
      config.catchupMode = 'check'
      refreshCatchupScope(config, true)
      await vi.advanceTimersByTimeAsync(0)
      expect(runner).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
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
