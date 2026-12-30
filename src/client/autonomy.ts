import { recallMetrics } from '../recall-metrics.ts'
import type { AutonomySnapshot } from './types.ts'

type Fields = Record<string, unknown>

function fields(value: unknown): Fields {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('自治快照格式无效')
  return value as Fields
}

function rows<Item>(value: unknown, project: (row: Fields) => Item): Item[] | null {
  if (value === null) return null
  if (!Array.isArray(value)) throw new Error('自治记录格式无效')
  return value.map(row => project(fields(row)))
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

function measurement(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

function count(value: unknown): number | null {
  return Number.isSafeInteger(value) ? measurement(value) : null
}

function inventoryFields(snapshot: Fields, health: Fields): AutonomySnapshot['health'] {
  const effective = count(health.effective)
  const isolated = count(health.isolated)
  const disputed = count(health.disputed)
  const dormant = count(health.dormant)
  const legacy = { effective, isolated, disputed, dormant, oldestBacklogHours: measurement(health.oldestBacklogHours) }
  if (!('inventory' in health)) return legacy
  const meta = health.inventory as Fields | null
  const sources = snapshot.sources as Fields | null
  const asOf = text(meta?.asOf)
  if (!meta || !asOf || !Number.isFinite(Date.parse(asOf)) || meta.identity !== 'vault-fact-v1'
    || meta.definition !== 'isolated>disputed>dormant>effective' || meta.indexVersion !== sources?.inventoryIndexVersion
    || (typeof snapshot.generatedAt === 'string' && !(Date.parse(asOf) <= Date.parse(snapshot.generatedAt)))
    || typeof meta.scopeId !== 'string' || !/^[a-f0-9]{16}$/.test(meta.scopeId) || meta.scopeId !== sources?.inventoryScope
    || typeof meta.version !== 'string' || !/^[a-f0-9]{64}$/.test(meta.version) || meta.version !== sources?.inventoryVersion) {
    return { effective, isolated: null, disputed: null, dormant: null, oldestBacklogHours: null }
  }
  const indexVersion = text(meta.indexVersion)
  const queues = Array.isArray(meta.queues) && meta.queues.length === 2 && meta.queues[0] === 'retry' && meta.queues[1] === 'digest'
  const oldestBacklogHours = queues && health.backlogState === 'pending' ? measurement(health.oldestBacklogHours) : null
  const effectiveFacts = count(health.effectiveFacts)
  const comparable = health.comparable === true && !!indexVersion && /^[a-f0-9]{64}$/.test(indexVersion)
    && effectiveFacts !== null && effective !== null && effectiveFacts <= effective
    && isolated !== null && disputed !== null && dormant !== null
  return { effective, isolated, disputed, dormant, oldestBacklogHours, comparable, effectiveFacts: comparable ? effectiveFacts : null,
    backlogState: queues && health.backlogState === 'empty' && health.oldestBacklogHours === null ? 'empty'
      : oldestBacklogHours !== null ? 'pending' : 'unknown',
    inventory: { scopeId: meta.scopeId, version: meta.version, asOf, identity: meta.identity, indexVersion,
      definition: meta.definition, queues: queues ? ['retry', 'digest'] : null } }
}

function recallFields(snapshot: Fields, recall: Fields): AutonomySnapshot['recall'] {
  const legacy = { initiated: count(recall.initiated), injected: count(recall.injected), adopted: count(recall.adopted),
    feedbackCoverage: measurement(recall.feedbackCoverage),
    degraded: typeof recall.degraded === 'boolean' ? recall.degraded : count(recall.degraded) }
  if (!('window' in recall)) return legacy
  const window = recall.window as Fields | null
  const sources = snapshot.sources as Fields | null
  const from = text(window?.from), to = text(window?.to), asOf = text(window?.asOf)
  const { initiated } = legacy
  if (!window || !from || !to || !asOf || ![from, to, asOf].every(value => /(?:Z|[+-]\d\d:\d\d)$/.test(value))
    || Date.parse(to) - Date.parse(from) !== 86_400_000 || !(Date.parse(to) <= Date.parse(asOf))
    || !(Date.parse(asOf) <= Date.parse(text(snapshot.generatedAt) ?? ''))
    || typeof window.scopeId !== 'string' || !/^[a-f0-9]{16}$/.test(window.scopeId) || window.scopeId !== sources?.recallScope
    || typeof window.indexVersion !== 'string' || !/^[a-f0-9]{64}$/.test(window.indexVersion) || window.indexVersion !== sources?.recallIndexVersion
    || window.unit !== 'requests' || (window.coverage !== 'partial' && window.coverage !== 'complete')
    || initiated === null || (!initiated && window.coverage !== 'complete')) {
    return { initiated: null, injected: null, degraded: null, adopted: null, feedbackCoverage: null }
  }
  const coverage = window.coverage === 'complete' ? 'complete' : 'partial'
  return { initiated, ...recallMetrics(recall, initiated, coverage === 'complete'),
    degraded: initiated && (recall.degraded === true || (coverage === 'complete' && recall.degraded === false)) ? recall.degraded : null,
    window: { from, to, asOf, scopeId: window.scopeId, indexVersion: window.indexVersion, coverage, unit: 'requests' } }
}

export function parseAutonomy(value: unknown): AutonomySnapshot {
  const snapshot = fields(value)
  if ('ok' in snapshot && snapshot.ok !== true) throw new Error('自治快照暂不可用')
  if (!['system', 'health', 'recall', 'activity', 'anomalies'].some(key => key in snapshot)) {
    throw new Error('自治快照格式无效')
  }
  const system = fields(snapshot.system ?? {})
  const health = fields(snapshot.health ?? {})
  const recall = fields(snapshot.recall ?? {})
  const page = snapshot.activityPage && typeof snapshot.activityPage === 'object' && !Array.isArray(snapshot.activityPage)
    ? fields(snapshot.activityPage) : null
  return {
    ...(snapshot.ok === true ? { ok: true as const } : {}),
    generatedAt: text(snapshot.generatedAt),
    batchId: text(snapshot.batchId),
    activityCoveredSince: text(snapshot.activityCoveredSince),
    lastChangeAt: text(snapshot.lastChangeAt),
    ...('anomalyCheckId' in snapshot ? { anomalyCheckId: text(snapshot.anomalyCheckId) } : {}),
    system: {
      ...('lastCheckId' in system ? { lastCheckId: text(system.lastCheckId) } : {}),
      ...('configuredMode' in system ? { configuredMode: text(system.configuredMode) } : {}),
      ...('taskDueAt' in system ? { taskDueAt: text(system.taskDueAt) } : {}),
      ...('lastDoing' in system ? { lastDoing: text(system.lastDoing) } : {}),
      ...('runtimeSource' in system ? {
        runtimeSource: text(system.runtimeSource), heartbeatAt: text(system.heartbeatAt),
        startedAt: text(system.startedAt), finishedAt: text(system.finishedAt),
      } : {}),
      mode: text(system.mode), state: text(system.state), doing: text(system.doing),
      reason: text(system.reason), lastCheckAt: text(system.lastCheckAt),
      lastCheckResult: text(system.lastCheckResult), nextDueAt: text(system.nextDueAt),
      coverage: text(system.coverage) ?? measurement(system.coverage),
    },
    activity: rows('activity' in snapshot ? snapshot.activity : null, row => ({
      id: typeof row.id === 'number' && Number.isSafeInteger(row.id) && row.id > 0 ? String(row.id) : text(row.id),
      batchId: text(row.batchId), at: text(row.at), kind: text(row.kind), result: text(row.result),
      ...('eventId' in row || 'countScope' in row || 'operationId' in row ? {
        groupId: text(row.groupId), eventId: text(row.eventId), attemptId: text(row.attemptId),
        scopeId: text(row.scopeId), operationId: text(row.operationId), objectId: text(row.objectId),
        count: count(row.count), adjudicationCount: count(row.adjudicationCount),
        countScope: row.countScope === 'group' || row.countScope === 'partial' ? row.countScope : null,
      } : {}),
      reason: text(row.reason), object: text(row.object),
    })),
    ...(page ? { activityPage: {
      complete: typeof page.complete === 'boolean' ? page.complete : null,
      gap: typeof page.gap === 'boolean' ? page.gap : null,
      truncated: typeof page.truncated === 'boolean' ? page.truncated : null,
      nextCursor: text(page.nextCursor),
    } } : {}),
    anomalies: rows('anomalies' in snapshot ? snapshot.anomalies : null, row => ({
      ...('incidentId' in row ? { incidentId: text(row.incidentId), scope: text(row.scope) } : {}),
      code: text(row.code), impact: text(row.impact), since: text(row.since),
      action: text(row.action), verdict: text(row.verdict),
    })),
    health: inventoryFields(snapshot, health),
    recall: recallFields(snapshot, recall),
  }
}
