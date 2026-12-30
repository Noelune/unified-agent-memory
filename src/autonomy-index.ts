import { createHash } from 'node:crypto'
import { existsSync, lstatSync } from 'node:fs'
import { resolve } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { pathToFileURL } from 'node:url'
import { readActivity } from './autonomy-activity.ts'
import { inventoryMetrics, snapshotCount } from './autonomy-metrics.ts'
import { snapshotPaths } from './snapshot-paths.ts'

export function indexRevision(path: string) {
  const parts = [path, `${path}-wal`].map(file => {
    const info = lstatSync(file, { bigint: true, throwIfNoEntry: false })
    if (!info) return '-'
    if (!info.isFile()) throw new Error('Invalid index scope')
    // Windows ctime semantics and dev/ino widths differ across runtimes; align mtime to NTFS 100 ns ticks.
    return `${info.size}:${info.mtimeNs / 100n * 100n}`
  })
  return createHash('sha256').update(parts.join('|')).digest('hex')
}

export function foreignScope(vaultId: string, scope: unknown) {
  return typeof scope === 'string' && /^[a-f0-9]{16}$/i.test(scope) && scope.toLowerCase() !== vaultId
}

export function readInventory(vaultPath: string, raw: unknown, observation: ReturnType<typeof readAutonomyIndex>,
  unknown: Record<string, string> = {}) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const value = raw as Record<string, unknown>
  const meta = value.inventory && typeof value.inventory === 'object' && !Array.isArray(value.inventory)
    ? value.inventory as Record<string, unknown> : value
  const { vaultId } = snapshotPaths(vaultPath)
  if (foreignScope(vaultId, value.scopeId) || foreignScope(vaultId, meta.scopeId)) {
    unknown['health.inventory'] = 'scope_mismatch'
    return null
  }
  const queues = Array.isArray(meta.queues) && meta.queues.length === 2 && meta.queues.includes('retry') && meta.queues.includes('digest')
  const metrics = inventoryMetrics(value, queues, null, unknown)
  const age = observation && typeof meta.asOf === 'string' ? Date.parse(observation.generatedAt) - Date.parse(meta.asOf) : NaN
  const inventory = value.metadataVerified !== false && meta.scopeId === vaultId
    && meta.identity === 'vault-fact-v1' && meta.definition === 'isolated>disputed>dormant>effective'
    && typeof meta.version === 'string' && /^[a-f0-9]{64}$/.test(meta.version) && age >= 0 && age < 86_400_000
    && observation?.indexVersion && meta.indexVersion === observation.indexVersion
    ? { scopeId: vaultId, identity: meta.identity, version: meta.version, asOf: meta.asOf as string,
        indexVersion: observation.indexVersion, definition: meta.definition, queues: queues ? ['retry', 'digest'] : null } : null
  if (!inventory) unknown['health.inventory'] = meta.scopeId !== vaultId ? 'scope_unverified'
    : !observation?.indexVersion || meta.indexVersion !== observation.indexVersion ? 'index_version_unverified'
      : !(age >= 0 && age < 86_400_000) ? 'inventory_time_unverified' : 'inventory_metadata_unverified'
  return { ...metrics, comparable: !!inventory && metrics.comparable, inventory }
}

function readActive(db: DatabaseSync, total: number | null) {
  try {
    const counts = db.prepare(`SELECT (SELECT COUNT(*) FROM memories) AS total,
      (SELECT COUNT(*) FROM memories WHERE status = 'active') AS active`).get()
    if (!counts || (total !== null && counts.total !== total)) return null
    return snapshotCount(counts.active)
  } catch {
    return null
  }
}

function readActivityRange(db: DatabaseSync, scope: string, generatedAt: string) {
  try {
    const row = db.prepare(`SELECT covered_since, last_change_at FROM activity_observation
      WHERE scope_id=? AND observed_at <= strftime('%Y-%m-%dT%H:%M:%f+00:00', ?)`).get(scope, generatedAt)
    if (row && typeof row.covered_since === 'string') {
      return {
        activityCoveredSince: row.covered_since,
        lastChangeAt: typeof row.last_change_at === 'string' ? row.last_change_at : null,
      }
    }
  } catch {
    return null
  }
  return null
}

function readCoverage(db: DatabaseSync, scope: string, generatedAt: string) {
  try {
    const row = db.prepare("SELECT value FROM index_meta WHERE key='capture_coverage_v1'").get()
    if (typeof row?.value !== 'string') return null
    const data = JSON.parse(row.value)
    if (data?.producer !== 'capture-reconcile' || data.version !== 1 || data.scopeId !== scope
      || typeof data.complete !== 'boolean' || !Array.isArray(data.unresolved)) return null
    const instant = (value: unknown) => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
      ? Date.parse(value) : NaN
    const observed = instant(data.observedAt)
    const age = Date.parse(generatedAt) - observed
    if (!(age >= 0 && age < 86_400_000)) return null
    const reasons = new Set(['manifest_unavailable', 'partial_scope', 'interval_gap', 'queue_gap', 'source_changed',
      'source_unavailable', 'queue_pending', 'unverified_link', 'handoff_pending', 'digest_incomplete',
      'budget', 'in_progress', 'disabled', 'digest_not_enabled'])
    if (!data.unresolved.every((reason: unknown) => typeof reason === 'string' && reasons.has(reason))) return null
    const interval = instant(data.from) < instant(data.to) && instant(data.to) <= observed
    const counts = Number.isSafeInteger(data.expected) && Number.isSafeInteger(data.closed)
      && data.closed >= 0 && data.closed <= data.expected
    if (data.complete && (!interval || !counts || data.expected !== data.closed || data.unresolved.length)) return null
    return { complete: data.complete as boolean, observedAt: data.observedAt as string,
      from: interval ? data.from as string : null, to: interval ? data.to as string : null,
      expected: interval && counts ? data.expected as number : null, closed: interval && counts ? data.closed as number : null,
      unresolved: data.unresolved as string[] }
  } catch {
    return null
  }
}

function indexUri(vaultPath: string, reportedPath: string) {
  const { index: expected, vaultId } = snapshotPaths(vaultPath)
  if (resolve(reportedPath) !== expected || !lstatSync(expected).isFile()) return null
  const wal = existsSync(`${expected}-wal`)
  if (wal && !existsSync(`${expected}-shm`)) return null
  const uri = pathToFileURL(expected)
  uri.search = wal ? 'mode=ro' : 'mode=ro&immutable=1'
  return { href: uri.href, vaultId, path: expected }
}

export function readAutonomyIndex(vaultPath: string, reportedPath: unknown, total: number | null) {
  if (typeof reportedPath !== 'string') return null
  try {
    const uri = indexUri(vaultPath, reportedPath)
    if (!uri) return null
    const revision = indexRevision(uri.path)
    const db = new DatabaseSync(uri.href, { readOnly: true, timeout: 100 })
    try {
      db.exec('BEGIN')
      const stamp = db.prepare(`SELECT lower(hex(randomblob(16))) AS batchId,
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now') AS generatedAt FROM sqlite_schema LIMIT 1`).get()
      if (typeof stamp?.batchId !== 'string' || typeof stamp.generatedAt !== 'string') return null
      return {
        batchId: stamp.batchId,
        generatedAt: stamp.generatedAt,
        ...readActivityRange(db, uri.vaultId, stamp.generatedAt),
        coverage: readCoverage(db, uri.vaultId, stamp.generatedAt),
        activity: readActivity(db, uri.vaultId),
        active: readActive(db, total),
        indexVersion: indexRevision(uri.path) === revision ? revision : null,
      }
    } finally {
      db.close()
    }
  } catch {
    return null
  }
}
