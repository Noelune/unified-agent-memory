import { inventoryMetrics, measurement, recallMetrics, snapshotCount as count } from '../autonomy-metrics.ts'
import { createAutonomyMock, type AutonomySnapshot } from './types.ts'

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

function unknownReasons(value: unknown) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  return Object.fromEntries(Object.entries(value).filter(([path, reason]) =>
    /^[a-z][a-zA-Z]*(?:\[\])?(?:\.[a-z][a-zA-Z]*)?$/.test(path)
    && typeof reason === 'string' && /^[a-z][a-z0-9_]{1,63}$/.test(reason)))
}

function checkedScope(value: unknown, source: unknown): string | false | null {
  const valid = (id: unknown): id is string => typeof id === 'string' && /^[a-f0-9]{16}$/.test(id)
  if (!valid(value) || !valid(source)) return null
  return value === source ? value : false
}

function verifiedVersion(value: unknown, source: unknown): value is string {
  return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) && value === source
}

function inventoryFields(snapshot: Fields, health: Fields): AutonomySnapshot['health'] {
  const meta = health.inventory as Fields | null
  const sources = snapshot.sources as Fields | null
  const scopeId = checkedScope(meta?.scopeId, sources?.inventoryScope)
  if (scopeId === false) return createAutonomyMock().health

  const effective = count(health.effective)
  const queues = Array.isArray(meta?.queues) && meta.queues.length === 2 && meta.queues[0] === 'retry' && meta.queues[1] === 'digest'
  const metrics = inventoryMetrics(health, queues, effective)
  const asOf = text(meta?.asOf)
  const inventory = health.metadataVerified !== false && meta && scopeId && asOf && Date.parse(asOf) <= Date.parse(text(snapshot.generatedAt) ?? '')
    && meta.identity === 'vault-fact-v1' && meta.definition === 'isolated>disputed>dormant>effective'
    && verifiedVersion(meta.version, sources?.inventoryVersion) && verifiedVersion(meta.indexVersion, sources?.inventoryIndexVersion)
    ? { scopeId, version: meta.version, asOf, identity: meta.identity, indexVersion: meta.indexVersion,
        definition: meta.definition, queues: queues ? ['retry', 'digest'] : null } : undefined
  return { ...metrics, effective, comparable: !!inventory && metrics.comparable && effective !== null,
    metadataVerified: !!inventory, ...(inventory && { inventory }) }
}

function recallFields(snapshot: Fields, recall: Fields): AutonomySnapshot['recall'] {
  const meta = recall.window as Fields | null
  const sources = snapshot.sources as Fields | null
  const scopeId = checkedScope(meta?.scopeId, sources?.recallScope)
  if (scopeId === false) return createAutonomyMock().recall

  const from = text(meta?.from), to = text(meta?.to), asOf = text(meta?.asOf)
  const window: AutonomySnapshot['recall']['window'] = recall.metadataVerified !== false && meta && scopeId && from && to && asOf
    && [from, to, asOf].every(value => /(?:Z|[+-]\d\d:\d\d)$/.test(value))
    && Date.parse(to) - Date.parse(from) === 86_400_000 && Date.parse(to) <= Date.parse(asOf)
    && Date.parse(asOf) <= Date.parse(text(snapshot.generatedAt) ?? '') && verifiedVersion(meta.indexVersion, sources?.recallIndexVersion)
    && meta.unit === 'requests' && (meta.coverage === 'partial' || meta.coverage === 'complete')
    ? { from, to, asOf, scopeId, indexVersion: meta.indexVersion, coverage: meta.coverage, unit: meta.unit } : undefined
  return { metadataVerified: !!window, ...(window && { window }),
    ...(!window && meta?.coverage === 'partial' && { reportedPartial: true as const }),
    ...recallMetrics(recall, meta?.coverage, !!window) }
}

export function parseAutonomy(value: unknown): AutonomySnapshot {
  const snapshot = fields(value)
  if ('ok' in snapshot && snapshot.ok !== true) throw new Error('自治快照暂不可用')
  if (!['system', 'health', 'recall', 'activity', 'anomalies'].some(key => key in snapshot)) {
    throw new Error('自治快照格式无效')
  }
  const system = fields(snapshot.system ?? {})
  const evidence = system.coverageEvidence && typeof system.coverageEvidence === 'object' && !Array.isArray(system.coverageEvidence)
    ? fields(system.coverageEvidence) : null
  const health = fields(snapshot.health ?? {})
  const recall = fields(snapshot.recall ?? {})
  const unknown = unknownReasons(snapshot.unknown)
  const page = snapshot.activityPage && typeof snapshot.activityPage === 'object' && !Array.isArray(snapshot.activityPage)
    ? fields(snapshot.activityPage) : null
  return {
    ...(snapshot.ok === true ? { ok: true as const } : {}),
    ...('scopeId' in snapshot && { scopeId: text(snapshot.scopeId) }),
    ...(unknown && { unknown }),
    generatedAt: text(snapshot.generatedAt),
    batchId: text(snapshot.batchId),
    activityCoveredSince: text(snapshot.activityCoveredSince),
    lastChangeAt: text(snapshot.lastChangeAt),
    ...('anomalyCheckId' in snapshot ? { anomalyCheckId: text(snapshot.anomalyCheckId) } : {}),
    system: {
      ...('lastCheckId' in system ? { lastCheckId: text(system.lastCheckId) } : {}),
      ...('configuredMode' in system ? { configuredMode: text(system.configuredMode) } : {}),
      ...('catchupDetail' in system ? { catchupDetail: text(system.catchupDetail) } : {}),
      ...('taskDueAt' in system ? { taskDueAt: text(system.taskDueAt) } : {}),
      ...('lastDoing' in system ? { lastDoing: text(system.lastDoing) } : {}),
      ...('runtimeSource' in system ? {
        runtimeSource: text(system.runtimeSource), heartbeatAt: text(system.heartbeatAt),
      } : {}),
      mode: text(system.mode), state: text(system.state), doing: text(system.doing),
      reason: text(system.reason), lastCheckAt: text(system.lastCheckAt),
      lastCheckResult: text(system.lastCheckResult), nextDueAt: text(system.nextDueAt),
      coverage: text(system.coverage) ?? measurement(system.coverage),
      ...('startedAt' in system && { startedAt: text(system.startedAt) }),
      ...('finishedAt' in system && { finishedAt: text(system.finishedAt) }),
      ...('inspectionModelCalls' in system && { inspectionModelCalls: count(system.inspectionModelCalls) }),
      ...(evidence && { coverageEvidence: {
        observedAt: text(evidence.observedAt),
        unresolvedCount: Array.isArray(evidence.unresolved) && evidence.unresolved.every(reason => text(reason) !== null)
          ? evidence.unresolved.length : null,
        from: text(evidence.from), to: text(evidence.to),
        complete: typeof evidence.complete === 'boolean' ? evidence.complete : null,
        closed: count(evidence.closed), expected: count(evidence.expected),
      } }),
    },
    activity: rows('activity' in snapshot ? snapshot.activity : null, row => ({
      id: typeof row.id === 'number' && Number.isSafeInteger(row.id) && row.id > 0 ? String(row.id) : text(row.id),
      batchId: text(row.batchId), at: text(row.at), kind: text(row.kind), result: text(row.result),
      ...(text(row.resultText) ? { resultText: text(row.resultText) } : {}),
      ...(Array.isArray(row.attemptTimes) && { attemptTimes: row.attemptTimes.filter((time): time is string =>
        typeof time === 'string' && /(?:Z|[+-]\d\d:\d\d)$/.test(time) && Number.isFinite(Date.parse(time))) }),
      ...(row.reasonState === 'recorded' || row.reasonState === 'unrecorded' || row.reasonState === 'withheld'
        ? { reasonState: row.reasonState } : {}),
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
      restartCursor: text(page.restartCursor),
      resumeCursor: text(page.resumeCursor),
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
