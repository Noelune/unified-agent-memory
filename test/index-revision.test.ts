import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { chmodSync, mkdtempSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, it } from 'vitest'
import { indexRevision } from '../src/autonomy-index.ts'

const python = process.env.UAM_TEST_PYTHON ?? (process.platform === 'win32' ? 'python' : 'python3')

function core(vault: string, request: 'path' | 'revision' | bigint) {
  return execFileSync(python, ['-B', '-c', `
import os, sys
from pathlib import Path
from unified_memory.infra.store.readonly import index_revision
from unified_memory.infra.store.schema import index_db_for
vault = Path(sys.argv[1])
index = index_db_for(vault)
if sys.argv[2] == 'path':
    print(index.name)
else:
    if sys.argv[2] != 'revision':
        os.utime(index, ns=(index.stat().st_atime_ns, int(sys.argv[2])))
    print(index_revision(vault))
`, vault, String(request)], {
    cwd: join(process.cwd(), 'core'), encoding: 'utf8', stdio: 'pipe',
    env: { ...process.env, UNIFIED_MEMORY_INDEX_DB: join(vault, 'index.db') },
  }).trim()
}

it('matches Python index revisions across ctime changes and 100 ns mtime boundaries', () => {
  const vault = mkdtempSync(join(tmpdir(), 'index-revision-'))
  try {
    const index = join(vault, core(vault, 'path'))
    const stat = () => statSync(index, { bigint: true })
    const revision = (mtimeNs?: bigint) => {
      const expected = core(vault, mtimeNs ?? 'revision')
      const actual = indexRevision(index)
      expect(actual).toBe(expected)
      return actual
    }
    writeFileSync(index, 'index')
    utimesSync(index, 1_600_000_000, 1_600_000_000)
    const before = stat()
    expect(before.ctimeNs).toBeGreaterThan(before.mtimeNs)
    const initial = revision()
    expect(initial).toBe(createHash('sha256').update(`${before.size}:${before.mtimeNs}|-`).digest('hex'))

    chmodSync(index, 0o444)
    chmodSync(index, 0o600)
    expect(stat()).toMatchObject({ size: before.size, mtimeNs: before.mtimeNs })
    expect(revision()).toBe(initial)

    for (const offset of [50n, 100n]) {
      const current = revision(before.mtimeNs + offset)
      if (stat().mtimeNs - before.mtimeNs < 100n) expect(current).toBe(initial)
      else expect(current).not.toBe(initial)
    }
    if (stat().mtimeNs === before.mtimeNs) expect(revision(before.mtimeNs + 2_000_000_000n)).not.toBe(initial)
  } finally {
    rmSync(vault, { recursive: true, force: true })
  }
})
