import { constants } from 'node:fs'
import { lstat, open } from 'node:fs/promises'
import { resolve } from 'node:path'
import { snapshotPaths, vaultTag } from './snapshot-paths.ts'
import type { PluginConfig } from './types.ts'

export const DOCTOR_PATH = '/api/dsh-unified-agent-memory/doctor'

export type DoctorSeverity = 'error' | 'warn' | 'info'

export interface DoctorIssue {
  severity: DoctorSeverity
  code: string
  message: string
  hint: string
}

export interface DoctorCounts {
  memories: number
  vectors: number
  conflicts: number
  inbox: number
  duplicates: number
  orphans: number
}

type Failure = 'unconfigured' | 'missing_snapshot' | 'invalid_snapshot' | 'read_failed' | 'scope_changed'
  | 'publication_incomplete' | 'expired_snapshot' | 'incomplete_snapshot'

interface Incident {
  code: string
  scope: string
  since: string | null
  incidentId: string | null
  action: string | null
  verdict: string | null
}

export interface DoctorPayload {
  ok: boolean
  status: 'ok' | 'unavailable'
  issues: DoctorIssue[]
  counts: DoctorCounts | null
  generatedAt: string | null
  stale: boolean | null
  reason: Failure | null
  patrol?: {
    runId: string
    finishedAt: string
    result: 'complete' | 'partial' | 'failed'
    scope: 'patrol'
    reason: string | null
    incidents: Incident[]
    modelCalls?: { drift: number | null }
  }
}

function unavailable(reason: Failure): DoctorPayload {
  return { ok: false, status: 'unavailable', issues: [], counts: null, generatedAt: null, stale: null, reason }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function measurements(data: Record<string, unknown>): DoctorCounts | null {
  const { index, conflicts, inbox, canonical, orphanIndexes } = data
  if (!record(index) || !count(index.memories) || !count(index.vectors)
    || !record(conflicts) || !count(conflicts.count) || !record(inbox) || !count(inbox.count)
    || !record(canonical) || (!Array.isArray(canonical.duplicateLines) && !count(canonical.duplicateCount))
    || !record(orphanIndexes) || !count(orphanIndexes.count)) return null
  return {
    memories: index.memories, vectors: index.vectors, conflicts: conflicts.count,
    inbox: inbox.count, duplicates: Array.isArray(canonical.duplicateLines) ? canonical.duplicateLines.length : canonical.duplicateCount as number,
    orphans: orphanIndexes.count,
  }
}

const actions = new Map([
  ['refresh-index', '刷新索引'], ['vacuum', '整理索引'], ['embed', '补齐向量'], ['deduplicate', '去重'],
  ['promote', '晋升'], ['adjudicate', '裁决'], ['verify-drift', '核验漂移'],
  ['review-classification', '复核分类'], ['review-scope', '复核范围'], ['review-retention', '复核保留策略'],
])
const controls = new Map([['blocked', '受限，未执行'], ['frozen', '已冻结'], ['claimed', '已认领，未记录处置']])
const repairRoutes = new Map([
  ['index-stale', 'refresh-index'], ['index-bloat', 'vacuum'], ['embedding-coverage', 'embed'],
  ['duplicate-facts', 'deduplicate'], ['inbox-stale', 'promote'], ['conflicts-pending', 'adjudicate'],
  ['conflicts-stale', 'adjudicate'], ['fact-drift', 'verify-drift'], ['drift', 'verify-drift'],
])
const verdicts = new Map([
  ['manual', '保留原状'], ['restricted', '受限'], ['reviewed', '已复核'], ['pending', '待核'],
  ['failed', '处置失败'], ['not-reproduced', '未复现'], ['blocked', '受限'], ['frozen', '已冻结'],
])

function instant(value: unknown): value is string {
  return typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value.slice(0, 10)
}

function incident(row: unknown, end: number): Incident | null {
  if (!record(row) || typeof row.code !== 'string' || !/^[a-z][a-z0-9-]{0,63}$/.test(row.code)) return null
  const incidentId = typeof row.incidentId === 'string' && /^[a-f0-9]{32}$/.test(row.incidentId) ? row.incidentId : null
  const linked = incidentId && typeof row.receiptId === 'string' && /^[a-f0-9]{64}$/.test(row.receiptId)
  const action = typeof row.action === 'string' ? row.action : ''
  const label = linked && actions.get(action)
  const performed = row.outcome === 'ran' || row.outcome === 'reviewed' || row.outcome === 'classified'
  const prefix = performed ? '已执行' : row.outcome === 'failed' ? '执行失败：' : row.outcome === 'partial' ? '部分执行：' : '已检查：'
  const status = typeof row.verdict === 'string' ? row.verdict : ''
  const checked = linked && row.receiptId === row.recheckId
  const repaired = checked && row.outcome === 'ran' && repairRoutes.get(row.code) === action
  const verdict = status === 'verified' ? repaired ? '已修复，复查通过' : null
    : checked || ['not-reproduced', 'blocked', 'frozen', 'pending'].includes(status) ? verdicts.get(status) ?? null : null
  return {
    code: row.code, incidentId, scope: typeof row.scope === 'string' && /^[a-z-]{1,32}$/.test(row.scope) ? row.scope : 'unknown',
    since: incidentId && instant(row.since) && Date.parse(row.since) <= end ? row.since : null,
    action: label ? prefix + label : controls.get(action) ?? null, verdict,
  }
}

export function shapeDoctorResult(raw: string, vault?: string, agentName?: string): DoctorPayload {
  let report: unknown
  try {
    report = JSON.parse(raw)
  } catch {
    return unavailable('invalid_snapshot')
  }
  if (!record(report) || report.ok !== true || report.command !== 'doctor' || !record(report.data)) {
    return unavailable('invalid_snapshot')
  }
  const { data, generatedAt } = report
  const projected = 'vaultId' in data
  if (vault && ((projected ? data.vaultId !== vaultTag(vault) : typeof data.vault !== 'string' || resolve(data.vault) !== vault)
    || (report.agentName !== undefined && report.agentName !== agentName))) return unavailable('invalid_snapshot')
  if (generatedAt != null && (typeof generatedAt !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$/.test(generatedAt)
    || !Number.isFinite(Date.parse(generatedAt)))) return unavailable('invalid_snapshot')
  if (!Array.isArray(data.issues)) return unavailable('invalid_snapshot')
  const issues: DoctorIssue[] = []
  for (const item of data.issues) {
    if (!record(item) || typeof item.code !== 'string' || !/^[a-z][a-z0-9-]{0,63}$/.test(item.code)) {
      return unavailable('invalid_snapshot')
    }
    const severity = item.severity === 'error' || item.severity === 'info' ? item.severity : 'warn'
    issues.push({ code: item.code, severity, message: '', hint: '' })
  }
  const counts = measurements(data)
  if (projected) {
    const { runId, result } = data
    if (typeof runId !== 'string' || !/^[a-f0-9]{32}$/.test(runId) || !instant(generatedAt) || !instant(report.expiresAt)
      || !Array.isArray(data.incidents) || (result !== 'complete' && result !== 'partial' && result !== 'failed')) {
      return unavailable('invalid_snapshot')
    }
    const end = Date.parse(generatedAt)
    const expiry = Date.parse(report.expiresAt)
    if (end > Date.now() || expiry <= end || expiry - end > 3600_000) return unavailable('invalid_snapshot')
    if (Date.now() >= expiry) return { ...unavailable('expired_snapshot'), generatedAt, issues, stale: true }
    const incidents: Incident[] = []
    for (const item of data.incidents) {
      const entry = incident(item, end)
      if (!entry) return unavailable('invalid_snapshot')
      incidents.push(entry)
    }
    for (const issue of issues) {
      if (!incidents.some(entry => entry.code === issue.code)) {
        incidents.push({ code: issue.code, scope: issue.code === 'embedding-unavailable' ? 'embeddings' : 'unknown',
          incidentId: null, since: null, action: null, verdict: null })
      }
    }
    if (!incidents.length && (data.ok !== true || result !== 'complete' || !counts)) return unavailable('incomplete_snapshot')
    const calls = record(data.modelCalls) && (count(data.modelCalls.drift) || data.modelCalls.drift === null)
      ? { drift: data.modelCalls.drift as number | null } : undefined
    return { ok: true, status: 'ok', counts, issues, generatedAt, stale: false, reason: null,
      patrol: { runId, result, scope: 'patrol', finishedAt: generatedAt, incidents,
        ...(calls ? { modelCalls: calls } : {}),
        reason: data.reason === 'catchup' ? '补跑巡检' : null } }
  }
  if (!issues.length && (data.ok === false || !counts)) return unavailable('invalid_snapshot')
  return { ok: true, status: 'ok', issues, counts, generatedAt: generatedAt ?? null, stale: null, reason: null }
}

async function publishing(marker: string) {
  try {
    await lstat(marker)
    return true
  } catch (error) {
    if (record(error) && error.code === 'ENOENT') return false
    throw error
  }
}

export async function handleDoctor(cfg: PluginConfig): Promise<DoctorPayload> {
  if (!cfg.vaultPath) return unavailable('unconfigured')
  try {
    const { vault, doctor, doctorPending } = snapshotPaths(cfg.vaultPath)
    if (await publishing(doctorPending)) return unavailable('publication_incomplete')
    const file = await lstat(doctor)
    if (!file.isFile() || file.size > 1024 * 1024) return unavailable('invalid_snapshot')
    const handle = await open(doctor, constants.O_RDONLY | constants.O_NOFOLLOW)
    try {
      const raw = await handle.readFile('utf8')
      if (await publishing(doctorPending)) return unavailable('publication_incomplete')
      return shapeDoctorResult(raw, vault, cfg.agentName)
    } finally {
      await handle.close()
    }
  } catch (error) {
    return unavailable(record(error) && error.code === 'ENOENT' ? 'missing_snapshot' : 'read_failed')
  }
}

export function createDoctorReader(cfg: PluginConfig, scope: () => string) {
  let previous: { scope: string; generatedAt: string; issues: DoctorIssue[] } | undefined
  let sequence = 0
  return async (): Promise<DoctorPayload> => {
    const current = scope()
    const request = ++sequence
    const result = await handleDoctor({ ...cfg })
    if (scope() !== current) return unavailable('scope_changed')
    if (result.ok) {
      if (request === sequence) previous = result.generatedAt
        ? { scope: current, generatedAt: result.generatedAt, issues: result.issues } : undefined
    } else if (!result.stale && previous?.scope === current && previous.issues.length) {
      return { ...result, stale: true, generatedAt: previous.generatedAt, issues: previous.issues }
    }
    return result
  }
}
