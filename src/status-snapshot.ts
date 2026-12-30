import { resolve } from 'node:path'
import { readAutonomyIndex, readInventory } from './autonomy-index.ts'
import { recallMetrics } from './recall-metrics.ts'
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
  inventory?: ReturnType<typeof readInventory>
  recall?: ReturnType<typeof readRecallWindow>
}

export function unavailableSnapshot(source: Unavailable): StatusSnapshot {
  return { source, stats: null, index: null, observation: null }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
}

function readRecallWindow(vaultPath: string, raw: unknown, observation: StatusSnapshot['observation']) {
  if (!record(raw) || !observation?.indexVersion || raw.indexVersion !== observation.indexVersion
    || raw.scopeId !== snapshotPaths(vaultPath).vaultId || raw.unit !== 'requests'
    || (raw.coverage !== 'complete' && raw.coverage !== 'partial')) return null
  const instant = (value: unknown) => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
    ? Date.parse(value) : NaN
  const start = instant(raw.from), end = instant(raw.to), asOf = instant(raw.asOf)
  if (end - start !== 86_400_000 || !(asOf >= end && asOf <= Date.parse(observation.generatedAt))) return null
  const initiated = count(raw.initiated)
  if (initiated === null || (initiated === 0 && raw.coverage !== 'complete')) return null
  const degraded = initiated && (raw.degraded === true || (raw.degraded === false && raw.coverage === 'complete'))
    ? raw.degraded : null
  return { initiated, ...recallMetrics(raw, initiated, raw.coverage === 'complete'), degraded,
    window: { from: new Date(start).toISOString(), to: new Date(end).toISOString(), asOf: new Date(asOf).toISOString(),
      scopeId: raw.scopeId, coverage: raw.coverage, unit: raw.unit, indexVersion: raw.indexVersion } }
}

function parseSnapshot(vaultPath: string, raw: string, recordRecall: boolean): StatusSnapshot {
  const envelope: unknown = JSON.parse(raw)
  if (!record(envelope) || envelope.ok !== true || envelope.command !== 'status' || !record(envelope.data)) {
    return unavailableSnapshot('invalid_snapshot')
  }
  const data = envelope.data
  if (data.vault !== undefined && (typeof data.vault !== 'string' || resolve(data.vault) !== resolve(vaultPath))) {
    return unavailableSnapshot('scope_changed')
  }
  if (data.structure !== undefined && data.structure !== 'ok') return unavailableSnapshot('vault_missing')

  const memories = record(data.memories) ? count(data.memories.count) : null
  const vectors = record(data.memories) ? count(data.memories.vectors) : null
  const pending = count(data.inboxPending)
  const pendingReason = data.inboxPending === undefined ? 'not_reported' : 'invalid_count'
  const index = record(data.index) ? data.index : null
  const fts5 = typeof index?.fts5 === 'boolean' ? index.fts5 : null
  const stats: StatusStats | null = memories !== null && vectors !== null && fts5 !== null
    ? { memories, vectors, pending, indexOk: fts5, ...(pending === null ? { pendingReason } : {}) }
    : null
  const observation = readAutonomyIndex(vaultPath, index?.path, memories)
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
    inventory: readInventory(vaultPath, data.inventory, observation),
    recall: recordRecall ? readRecallWindow(vaultPath, index?.recallWindow, observation) : null,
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
    return parseSnapshot(cfg.vaultPath, result.output, enabled)
  } catch (error) {
    return unavailableSnapshot(error instanceof SyntaxError ? 'invalid_snapshot' : 'read_failed')
  }
}
