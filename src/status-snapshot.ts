import { isAbsolute, resolve, sep } from 'node:path'
import { foreignScope, readAutonomyIndex, readInventory } from './autonomy-index.ts'
import { recallMetrics, snapshotCount as count } from './autonomy-metrics.ts'
import { snapshotPaths } from './snapshot-paths.ts'
import type { StatusStats } from './status-payload.ts'
import type { PluginConfig } from './types.ts'
import { runCore } from './utils.ts'

type Unavailable = 'unconfigured' | 'vault_missing' | 'read_failed' | 'invalid_snapshot' | 'scope_changed'

export interface StatusSnapshot {
  source: Unavailable | 'index_unavailable' | 'status'
  stats: StatusStats | null
  index: {
    empty: boolean
    missingFiles: number | null
    staleFiles: number | null
    fts5: boolean | null
    verifiedAt: number | null
  } | null
  observation: ReturnType<typeof readAutonomyIndex>
  reportedActive?: number | null
  inventory?: ReturnType<typeof readInventory>
  recall?: ReturnType<typeof readRecallWindow>
  unknown?: Record<string, string>
}

export function unavailableSnapshot(source: Unavailable): StatusSnapshot {
  return { source, stats: null, index: null, observation: null }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function reasonCode(value: unknown) {
  return typeof value === 'string' && /^[a-z][a-z0-9_]{1,63}$/.test(value) ? value : null
}

function readRecallWindow(vaultPath: string, raw: unknown, observation: StatusSnapshot['observation'], unknown: Record<string, string>) {
  if (!record(raw)) return null
  const meta = record(raw.window) ? raw.window : raw
  const { vaultId } = snapshotPaths(vaultPath)
  if (foreignScope(vaultId, raw.scopeId) || foreignScope(vaultId, meta.scopeId)) {
    unknown.recall = 'scope_mismatch'
    return null
  }
  const instant = (value: unknown) => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
    ? Date.parse(value) : NaN
  const start = instant(meta.from), end = instant(meta.to), asOf = instant(meta.asOf)
  const window = raw.metadataVerified !== false && observation?.indexVersion
    && meta.indexVersion === observation.indexVersion && meta.scopeId === vaultId
    && meta.unit === 'requests' && (meta.coverage === 'complete' || meta.coverage === 'partial')
    && end - start === 86_400_000 && asOf >= end && asOf <= Date.parse(observation.generatedAt)
    ? { from: new Date(start).toISOString(), to: new Date(end).toISOString(), asOf: new Date(asOf).toISOString(),
        scopeId: vaultId, coverage: meta.coverage, unit: meta.unit, indexVersion: observation.indexVersion } : null
  if (!window) unknown['recall.window'] = meta.scopeId !== vaultId ? 'scope_unverified'
    : !observation?.indexVersion || meta.indexVersion !== observation.indexVersion ? 'index_version_unverified'
      : 'recall_metadata_unverified'

  return { ...recallMetrics(raw, meta.coverage, !!window, { reasons: unknown, keepValidSource: true }), window }
}

function parseSnapshot(vaultPath: string, raw: string, recordRecall: boolean, checkMode: boolean): StatusSnapshot {
  const envelope: unknown = JSON.parse(raw)
  if (!record(envelope) || envelope.ok !== true || envelope.command !== 'status' || !record(envelope.data)) {
    return unavailableSnapshot('invalid_snapshot')
  }
  const data = envelope.data
  if (data.vault !== undefined && (typeof data.vault !== 'string' || resolve(data.vault) !== resolve(vaultPath))) {
    return unavailableSnapshot('scope_changed')
  }
  if (data.structure !== undefined && data.structure !== 'ok') return unavailableSnapshot('vault_missing')

  const { vaultId, index: expectedPath } = snapshotPaths(vaultPath)
  const index = record(data.index) ? data.index : null
  const foreignIndex = typeof index?.path === 'string' && isAbsolute(index.path) && resolve(index.path) !== expectedPath
    && !resolve(index.path).startsWith(resolve(vaultPath) + sep)
  if (foreignIndex || foreignScope(vaultId, data.scopeId) || foreignScope(vaultId, index?.scopeId)) return unavailableSnapshot('scope_changed')
  const memories = record(data.memories) ? count(data.memories.count) : null
  const vectors = record(data.memories) ? count(data.memories.vectors) : null
  const pending = count(data.inboxPending)
  const pendingReason = data.inboxPending === undefined ? 'not_reported' : 'invalid_count'
  const fts5 = typeof index?.fts5 === 'boolean' ? index.fts5 : null
  const stats: StatusStats | null = memories !== null && vectors !== null && fts5 !== null
    ? { memories, vectors, pending, indexOk: fts5, ...(pending === null ? { pendingReason } : {}) }
    : null
  const observation = readAutonomyIndex(vaultPath, index?.path ?? (index && data.vault ? expectedPath : null), memories)
  const health = data.inventory ?? data.health
  const recall = index?.recallWindow ?? data.recallWindow ?? data.recall ?? index?.recall
  const unknown: Record<string, string> = {}
  const inventory = readInventory(vaultPath, health, observation, unknown)
  const reportedActive = inventory && health === data.health && record(health) ? count(health.effective) : null
  const reportedRecall = readRecallWindow(vaultPath, recall, observation, unknown)
  const reportedReasons = record(data.unknown) ? data.unknown : null
  for (const [prefix, group, keys] of [
    ['health', health, ['effective', 'isolated', 'disputed', 'dormant', 'effectiveFacts', 'oldestBacklogHours', 'backlogState']],
    ['recall', recall, ['initiated', 'injected', 'adopted', 'feedbackRequests', 'feedbackCoverage', 'bySource', 'degraded']],
  ] as const) {
    const groupPath = prefix === 'health' ? 'health.inventory' : 'recall'
    if (unknown[groupPath] === 'scope_mismatch') continue
    const groupReason = reasonCode(reportedReasons?.[groupPath])
    if (!record(group) && groupReason) unknown[groupPath] = groupReason
    const local = record(group) && record(group.unknown) ? group.unknown : null
    for (const key of keys) {
      const path = `${prefix}.${key}`
      const reason = reasonCode(local?.[key]) ?? reasonCode(reportedReasons?.[path])
      if (reason) unknown[path] ??= reason
    }
  }
  if (!recordRecall && !reportedRecall) unknown.recall ??= checkMode
    ? 'recall_recording_check_mode' : 'recall_recording_disabled'
  return {
    source: index ? 'status' : 'index_unavailable',
    stats,
    index: index && {
      empty: index.files === 0 && index.indexedFiles === 0 && memories === 0,
      missingFiles: count(index.missingFiles),
      staleFiles: count(index.staleFiles),
      verifiedAt: count(index.verifiedAt),
      fts5,
    },
    observation,
    inventory, reportedActive, recall: reportedRecall, unknown,
  }
}

export async function readStatusSnapshot(cfg: PluginConfig, observedSince = ''): Promise<StatusSnapshot> {
  if (!cfg.vaultPath) return unavailableSnapshot('unconfigured')
  try {
    const enabled = cfg.catchupMode === 'write' && cfg.recall !== 'off'
    const result = await runCore(cfg, ['status', '--json', '--snapshot'], {
      env: { PYTHONDONTWRITEBYTECODE: '1', UNIFIED_MEMORY_RECALL_SINCE: enabled ? observedSince : '' },
    })
    if (!result.ok) return unavailableSnapshot('read_failed')
    return parseSnapshot(cfg.vaultPath, result.output, enabled, cfg.catchupMode === 'check')
  } catch (error) {
    return unavailableSnapshot(error instanceof SyntaxError ? 'invalid_snapshot' : 'read_failed')
  }
}
