import { createHash } from 'node:crypto'
import { realpathSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'

export function vaultTag(vault: string) {
  return createHash('sha256').update(vault).digest('hex').slice(0, 16)
}

export function snapshotPaths(vaultPath: string) {
  const base = process.env.UNIFIED_MEMORY_INDEX_DB || join(homedir(), '.unified-memory', 'index.db')
  const vault = realpathSync.native(vaultPath)
  const vaultId = vaultTag(vault)
  return {
    vault,
    vaultId,
    index: resolve(dirname(base), `index-${vaultId}.db`),
    doctor: resolve(dirname(base), `doctor-${vaultId}.json`),
    doctorPending: resolve(dirname(base), `doctor-${vaultId}.pending`),
  }
}
