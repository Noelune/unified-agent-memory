import { closeSync, existsSync, fsyncSync, openSync, linkSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { planCleanup, runCleanup, summarizeCleanup } from '../src/upgrade-cleanup.ts'
import type { CleanupDeps, RetiredArtifact } from '../src/upgrade-cleanup.ts'

let home: string
let vault: string

beforeEach(() => {
  home = mkdtempSync(join(tmpdir(), 'uam-clean-'))
  vault = join(home, 'Vault')
  mkdirSync(join(vault, '50-Agent-Context', 'Agent提交区'), { recursive: true })
})

afterEach(() => {
  rmSync(home, { recursive: true, force: true })
})

function deps(overrides: Partial<CleanupDeps> = {}): CleanupDeps {
  return {
    home,
    vaultPath: vault,
    instructionFiles: [join(home, '.dsh', 'AGENTS.md')],
    ...overrides,
  }
}

/** Touch a file with an explicit age so `olderThanMs` rules are testable. */
function plant(path: string, ageDays = 0, content = 'x'): void {
  mkdirSync(join(path, '..'), { recursive: true })
  writeFileSync(path, content)
  const t = new Date(Date.now() - ageDays * 24 * 60 * 60 * 1000)
  utimesSync(path, t, t)
  const descriptor = openSync(path, 'r+')
  try { fsyncSync(descriptor) } finally { closeSync(descriptor) }
}

function bakName(base: string, stamp: string): string {
  return `${base}.bak-${stamp}`
}

describe('planCleanup / runCleanup', () => {
  it('never plans or removes any instruction backup, even for interleaved sources and tied timestamps', () => {
    const dsh = join(home, '.dsh')
    const instructionFiles = ['AGENTS.md', 'CLAUDE.md'].map(name => join(dsh, name))
    const backups = new Map<string, Buffer>()
    const same = new Date(2020, 0, 1)
    for (const file of instructionFiles) {
      plant(file)
      for (const suffix of ['', '-01', '-02', '-03', '-04']) {
        const path = bakName(file, `20260101-000000-000${suffix}`)
        const bytes = Buffer.from(`${file}\0${suffix}\r\n恢复材料`)
        backups.set(path, bytes)
        writeFileSync(path, bytes)
        utimesSync(path, same, same)
      }
    }
    const temp = join(dsh, 'AGENTS.md.tmp-deploy')
    plant(temp, 3)
    const input = deps({ instructionFiles })
    expect(planCleanup(input).map(item => item.path)).toEqual([temp])
    expect(runCleanup(input).removed.map(item => item.path)).toEqual([temp])
    expect(runCleanup(input).removed).toEqual([])
    for (const [path, bytes] of backups) expect(readFileSync(path)).toEqual(bytes)
  })

  it('rejects recovery material even if a retirement or a broad garbage rule names it', () => {
    const directory = join(home, '.dsh')
    const paths = ['AGENTS.md.bak-20260101-000000-000', 'history.snapshot', 'recovery.json', 'notes.md.tmp-deploy']
      .map(name => join(directory, name))
    for (const path of paths) plant(path, 60, 'preserve')
    const retired = [{ key: 'flat-core-shims', reason: 'unexpected target', paths: () => paths }]
    const rules = [{ key: 'deploy-temp', dirs: () => [directory], match: /./ }]
    expect(planCleanup(deps(), retired, rules)).toEqual([])
    const result = runCleanup(deps(), retired, rules)
    expect(result.removed).toEqual([])
    expect(result.freedBytes).toBe(0)
    expect(result.skipped.map(item => item.path)).toEqual(expect.arrayContaining(paths))
    for (const path of paths) {
      expect(readFileSync(path, 'utf8')).toBe('preserve')
    }
  })

  it('never touches files that do not match the generated shape', () => {
    const dsh = join(home, '.dsh')
    plant(join(dsh, 'AGENTS.md'), 3, '# 用户自己的内容')
    plant(join(dsh, 'AGENTS.md.bak-old'), 3)
    plant(join(dsh, 'notes.md'), 3)
    const result = runCleanup(deps())
    expect(result.removed).toHaveLength(0)
    expect(existsSync(join(dsh, 'AGENTS.md'))).toBe(true)
    expect(existsSync(join(dsh, 'AGENTS.md.bak-old'))).toBe(true)
    expect(existsSync(join(dsh, 'notes.md'))).toBe(true)
  })

  it('removes stale deploy temps but leaves a fresh one alone', () => {
    const dsh = join(home, '.dsh')
    plant(join(dsh, 'AGENTS.md'))
    plant(join(dsh, 'CLAUDE.md'))
    plant(join(dsh, 'AGENTS.md.tmp-deploy'), 2)
    plant(join(dsh, 'CLAUDE.md.tmp-deploy'), 0)
    const result = runCleanup(deps({ instructionFiles: [join(dsh, 'AGENTS.md'), join(dsh, 'CLAUDE.md')] }))
    expect(result.removed).toHaveLength(1)
    expect(existsSync(join(dsh, 'AGENTS.md.tmp-deploy'))).toBe(false)
    expect(existsSync(join(dsh, 'CLAUDE.md.tmp-deploy'))).toBe(true)
  })

  it('removes stale upgrade temps under ~/.unified-memory', () => {
    plant(join(home, '.unified-memory', 'bin', 'memory.cmd.tmp-upgrade'), 2)
    const result = runCleanup(deps())
    expect(result.removed.map((r) => r.rule)).toContain('upgrade-temp')
    expect(existsSync(join(home, '.unified-memory', 'bin', 'memory.cmd.tmp-upgrade'))).toBe(false)
  })

  it('reports but never deletes a legacy index based on age and a possible successor', () => {
    const um = join(home, '.unified-memory')
    const legacy = join(um, 'index.db')
    plant(legacy, 60, 'previous records')
    expect(planCleanup(deps())).toEqual([])
    plant(join(um, 'index-0123456789abcdef.db'), 1)
    const result = runCleanup(deps())
    expect(result.removed).toEqual([])
    expect(result.skipped).toContainEqual({ path: legacy, rule: 'legacy-index-db', reason: 'unverified' })
    expect(readFileSync(legacy, 'utf8')).toBe('previous records')
  })

  it('treats vault dotfiles as potentially unrecoverable edits, not disposable generated content', () => {
    const ctx = join(vault, '50-Agent-Context')
    plant(join(ctx, '.prefs.0123abcd.tmp'), 2)
    plant(join(ctx, '我的偏好摘要.md'), 2, '- 用户偏好')
    plant(join(ctx, 'note（冲突副本）.md'), 2)
    plant(join(ctx, 'Agent提交区', '.pending.deadbeef.tmp'), 2)
    expect(planCleanup(deps())).toEqual([])
    const result = runCleanup(deps())
    expect(result.removed).toEqual([])
    expect(result.skipped.map(item => item.rule)).toEqual(['core-vault-temp', 'core-vault-temp'])
    expect(existsSync(join(ctx, '我的偏好摘要.md'))).toBe(true)
    expect(existsSync(join(ctx, 'note（冲突副本）.md'))).toBe(true)
    expect(existsSync(join(ctx, '.prefs.0123abcd.tmp'))).toBe(true)
    expect(existsSync(join(ctx, 'Agent提交区', '.pending.deadbeef.tmp'))).toBe(true)
  })

  it('is idempotent: a second sweep removes nothing', () => {
    plant(join(home, '.dsh', 'AGENTS.md.bak-20260101-000000-000'), 1)
    runCleanup(deps())
    const second = runCleanup(deps())
    expect(second.removed).toHaveLength(0)
    expect(summarizeCleanup(second)).toBe('无可清理。')
  })

  it('does not grant removal authority to arbitrary retirement declarations', () => {
    const legacy = join(home, '.unified-memory', 'bin', 'memory.old')
    plant(legacy, 10)
    const retired: RetiredArtifact[] = [
      { key: 'old-shim', reason: 'renamed in 0.9', paths: (d) => [join(d.home, '.unified-memory', 'bin', 'memory.old')] },
    ]
    const planned = planCleanup(deps(), retired, [])
    expect(planned).toEqual([])
    const result = runCleanup(deps(), retired, [])
    expect(result.removed).toEqual([])
    expect(result.skipped).toContainEqual({ path: legacy, rule: 'old-shim', reason: 'unverified' })
    expect(existsSync(legacy)).toBe(true)
  })

  it('does not follow linked parents, enter linked vault areas or remove linked files', () => {
    const outside = join(home, 'unrelated')
    const original = join(outside, 'recovery')
    plant(original, 4, 'must survive')
    plant(join(outside, 'memory.tmp-upgrade'), 4)
    plant(join(outside, '.only-copy.12345678.tmp'), 4)
    const dsh = join(home, '.dsh')
    plant(join(dsh, 'AGENTS.md'))
    plant(join(dsh, 'CLAUDE.md'))
    const linked = join(dsh, 'AGENTS.md.tmp-deploy')
    const alias = join(dsh, 'CLAUDE.md.tmp-deploy')
    symlinkSync(original, linked, 'file')
    linkSync(original, alias)
    mkdirSync(join(home, '.unified-memory'))
    symlinkSync(outside, join(home, '.unified-memory', 'bin'), 'junction')
    symlinkSync(outside, join(vault, '50-Agent-Context', 'linked'), 'junction')
    const input = deps({ instructionFiles: [join(dsh, 'AGENTS.md'), join(dsh, 'CLAUDE.md')] })
    expect(planCleanup(input)).toEqual([])
    const result = runCleanup(input)
    expect(result.removed).toEqual([])
    expect(result.skipped.map(item => item.path)).toEqual(expect.arrayContaining([linked, alias]))
    expect(result.skipped.some(item => item.path.includes('.only-copy'))).toBe(false)
    for (const path of [linked, alias, original]) expect(readFileSync(path, 'utf8')).toBe('must survive')
    expect(existsSync(join(outside, 'memory.tmp-upgrade'))).toBe(true)
  })

  it.each(['file', 'directory', 'scope', 'source'] as const)('rechecks the %s before unlinking a planned target', change => {
    const directory = join(home, '.dsh')
    const base = join(directory, 'AGENTS.md')
    const target = `${base}.tmp-deploy`
    const outside = join(home, 'other')
    const other = join(outside, 'AGENTS.md.tmp-deploy')
    plant(base)
    plant(target, 4, 'original')
    plant(other, 4, 'replaced')
    const same = new Date(2020, 0, 1)
    for (const path of [target, other]) utimesSync(path, same, same)
    const input = deps()
    let calls = 0
    input.now = () => {
      if (++calls === 2) {
        if (change === 'file') renameSync(other, target)
        if (change === 'source') renameSync(other, base)
        if (change === 'directory') {
          renameSync(directory, join(home, 'held'))
          symlinkSync(outside, directory, 'junction')
        }
        if (change === 'scope') input.instructionFiles = []
      }
      return new Date()
    }
    const result = runCleanup(input)
    expect(result.removed).toEqual([])
    expect(result.skipped).toEqual([{ path: target, rule: 'deploy-temp', reason: 'changed' }])
    expect(readFileSync(target, 'utf8')).toBe(change === 'scope' || change === 'source' ? 'original' : 'replaced')
  })

  it('reports unknown upgrade temps, even when old, without treating them as regenerated shims', () => {
    const unknown = join(home, '.unified-memory', 'bin', 'memory.bak-20260101-000000-000.tmp-upgrade')
    plant(unknown, 40)
    const result = runCleanup(deps())
    expect(result.removed).toEqual([])
    expect(result.skipped).toContainEqual({ path: unknown, rule: 'upgrade-temp', reason: 'unverified' })
    expect(summarizeCleanup(result)).toContain('待核实')
    expect(readFileSync(unknown, 'utf8')).toBe('x')
  })

  it('retains the only remaining copy when the instruction source is missing', () => {
    const path = join(home, '.dsh', 'AGENTS.md.tmp-deploy')
    plant(path, 10, 'last copy')
    expect(planCleanup(deps())).toEqual([])
    expect(runCleanup(deps()).skipped).toContainEqual({ path, rule: 'deploy-temp', reason: 'unsafe' })
    expect(readFileSync(path, 'utf8')).toBe('last copy')
  })

  it('only reports pending state and registry writes even when they are stale', () => {
    const paths = [
      join(home, '.unified-memory', 'upgrade.json.tmp-upgrade'),
      join(vault, '50-Agent-Context', 'Agent提交区', '前缀登记.md.tmp-upgrade'),
    ]
    for (const path of paths) plant(path, 60, 'uncommitted edit')
    expect(planCleanup(deps())).toEqual([])
    const result = runCleanup(deps())
    expect(result.skipped.map(item => item.path).sort()).toEqual([...paths].sort())
    for (const path of paths) expect(readFileSync(path, 'utf8')).toBe('uncommitted edit')
  })
})

describe('RETIRED_PATHS — the 0.10.0 flat shims', () => {
  it('retires the five B5 shims as data, wherever installPath names them', () => {
    // The overlay-copy upgrade path (backup + tarball over) leaves stale
    // shims behind. The sweep is what removes them — one data row each, the
    // migration the breaking release promised.
    const install = join(home, 'install-root')
    const retired = ['conflict', 'preview', 'stats', 'inbox', 'maintenance',
                     'schema', 'config', 'embed', 'drift', 'health', 'digest', 'index', 'common']
    for (const name of retired) {
      plant(join(install, 'core', 'unified_memory', `${name}.py`), 50)
    }
    plant(join(install, 'core', 'unified_memory', 'memory.py'), 50) // a live shim — untouched
    const planned = planCleanup(deps({ installPath: install }))
    const shimTargets = planned.filter((t) => t.rule === 'flat-core-shims')
    expect(shimTargets).toHaveLength(retired.length)
    expect(planned.some((t) => t.path.includes('memory.py'))).toBe(false)
    const result = runCleanup(deps({ installPath: install }))
    expect(result.removed).toHaveLength(retired.length)
    for (const name of retired) {
      expect(existsSync(join(install, 'core', 'unified_memory', `${name}.py`))).toBe(false)
    }
    expect(existsSync(join(install, 'core', 'unified_memory', 'memory.py'))).toBe(true)
    // Idempotent: the second sweep plans nothing.
    expect(planCleanup(deps({ installPath: install }))).toEqual([])
  })

  it('without an installPath the retirement is simply inert', () => {
    plant(join(home, 'install-root', 'core', 'unified_memory', 'conflict.py'), 50)
    expect(planCleanup(deps({}))).toEqual([])
  })

  it('an already-deleted shim satisfies the retirement silently', () => {
    // A clean npm install never had the shims: the retirement must not fail
    // or log noise for the happy path.
    expect(planCleanup(deps({ installPath: join(home, 'never-existed') }))).toEqual([])
  })
})
