import { createHash } from 'node:crypto'
import { existsSync, lstatSync } from 'node:fs'
import { resolve } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { pathToFileURL } from 'node:url'
import { readActivity } from './autonomy-activity.ts'
import { snapshotPaths } from './snapshot-paths.ts'

function indexRevision(path: string) {
  const parts = [path, `${path}-wal`].map(file => {
    const info = lstatSync(file, { bigint: true, throwIfNoEntry: false })
    if (!info) return '-'
    if (!info.isFile()) throw new Error('Invalid index scope')
    return `${info.dev}:${info.ino}:${info.size}:${info.mtimeNs}:${info.ctimeNs}`
  })
  return createHash('sha256').update(parts.join('|')).digest('hex')
}

export function readInventory(vaultPath: string, raw: unknown, observation: ReturnType<typeof readAutonomyIndex>) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const value = raw as Record<string, unknown>
  const { vaultId, index } = snapshotPaths(vaultPath)
  const asOf = typeof value.asOf === 'string' ? Date.parse(value.asOf) : NaN
  const age = (observation ? Date.parse(observation.generatedAt) : Date.now()) - asOf
  if (value.scopeId !== vaultId || value.identity !== 'vault-fact-v1' || typeof value.version !== 'string'
    || !/^[a-f0-9]{64}$/.test(value.version) || !(age >= 0 && age < 86_400_000)
    || value.definition !== 'isolated>disputed>dormant>effective'
    || (observation ? !observation.indexVersion || observation.indexVersion !== value.indexVersion
      : value.indexVersion !== null || existsSync(index))) return null
  const count = (input: unknown) => typeof input === 'number' && Number.isSafeInteger(input) && input >= 0 ? input : null
  const isolated = count(value.isolated)
  const disputed = count(value.disputed)
  const dormant = count(value.dormant)
  const effectiveFacts = count(value.effectiveFacts)
  const comparable = value.comparable === true && [isolated, disputed, dormant, effectiveFacts].every(item => item !== null)
  const queues = Array.isArray(value.queues) && value.queues.length === 2 && value.queues[0] === 'retry' && value.queues[1] === 'digest'
  const hours = value.oldestBacklogHours
  const oldestBacklogHours = queues && value.backlogState === 'pending' && typeof hours === 'number'
    && Number.isFinite(hours) && hours >= 0 ? hours : null
  const backlogState = queues && value.backlogState === 'empty' && hours === null ? 'empty'
    : oldestBacklogHours !== null ? 'pending' : 'unknown'
  if (isolated === null && disputed === null && dormant === null && !comparable && backlogState === 'unknown') return null
  return { isolated, disputed, dormant, effectiveFacts, comparable, oldestBacklogHours, backlogState,
    inventory: { scopeId: vaultId, identity: value.identity, version: value.version, asOf: value.asOf as string,
      indexVersion: observation?.indexVersion ?? null, definition: value.definition, queues: queues ? ['retry', 'digest'] : null } }
}

function readActive(db: DatabaseSync, total: number | null) {
  try {
    const counts = db.prepare(`SELECT (SELECT COUNT(*) FROM memories) AS total,
      (SELECT COUNT(*) FROM memories WHERE status = 'active') AS active`).get()
    if (!counts || counts.total !== total || typeof counts.active !== 'number') return null
    return counts.active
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
