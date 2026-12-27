/**
 * The vitest half of the test-isolation layer (test/support/isolation.mjs):
 * every worker must run with a temp home, a scrubbed environment and the
 * fail-closed guard, whether or not a test remembers to pass temp paths.
 */

import { readFileSync } from 'node:fs'
import { homedir, userInfo } from 'node:os'
import { basename, join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { resolveConfig } from '../src/utils.ts'

interface IsolationState {
  guarded: boolean
  info: { root: string; home: string; protected: string[] }
  violations: unknown[]
  blockedFetches: number
}

const isolation = (globalThis as { __uamTestIsolation?: IsolationState }).__uamTestIsolation

describe('vitest test isolation', () => {
  it('is installed in this worker with a temp home', () => {
    expect(isolation?.guarded).toBe(true)
    expect(homedir().startsWith(isolation!.info.home)).toBe(true)
    expect(process.env.USERPROFILE).toBe(isolation!.info.home)
    expect(isolation!.info.protected.length).toBeGreaterThan(0)
  })

  it('resolves no vault and a fake default interpreter', () => {
    const cfg = resolveConfig({})
    expect(cfg.vaultPath).toBe('')
    expect(cfg.pythonPath.startsWith(isolation!.info.root)).toBe(true)
    expect(process.env.UNIFIED_MEMORY_VAULT).toBeUndefined()
  })

  it('refuses the real core config and records the attempt', () => {
    let realConfig: string
    try {
      realConfig = join(userInfo().homedir, '.unified-memory.yaml')
    } catch (error) {
      const inherited = isolation!.info.protected.find((file) => basename(file) === '.unified-memory.yaml')
      if (!inherited || (error as { info?: { code?: string } }).info?.code !== 'ENOENT') throw error
      realConfig = inherited
    }
    expect(() => readFileSync(realConfig)).toThrow(/production path blocked/)
    // Consumed here so the per-test hook does not fail this (deliberate) case.
    expect(isolation!.violations.splice(0)).toHaveLength(1)
  })

  it('blocks network access', async () => {
    const before = isolation!.blockedFetches
    await expect(fetch('https://registry.npmjs.org')).rejects.toThrow(/network is disabled/)
    expect(isolation!.blockedFetches).toBe(before + 1)
  })
})
