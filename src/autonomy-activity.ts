import type { DatabaseSync, SQLOutputValue } from 'node:sqlite'

const WINDOW_SIZE = 500
const actions = new Map([
  ['submit', ['submit', 'submitted', 'submission', '已提交']],
  ['submit-duplicate', ['submit', 'duplicate', 'submission', '已拦截重复提交']],
  ['digest', ['digest', 'submitted', 'submission', '已提炼提交']],
  ['promote', ['promote', 'promoted', 'memory', '晋升']],
  ['demote', ['demote', 'demoted', 'memory', '已执行遗忘降级']],
  ['repair', ['repair', 'changed', 'note', '已执行修复，待复查']],
  ['duplicate-facts', ['repair', 'changed', 'note', '已执行修复，待复查']],
  ['recover', ['recover', 'pending_verification', 'incident', '已执行恢复，待复查']],
  ['decide:用新', ['decide', 'replace', 'conflict', '裁决：采用新说法']],
  ['decide:保留旧', ['decide', 'keep', 'conflict', '裁决：保留旧说法']],
  ['decide:并存', ['decide', 'coexist', 'conflict', '裁决：两种说法并存']],
  ['decide:跳过', ['decide', 'skip', 'conflict', '裁决：跳过']],
  ['decide:暂缓', ['decide', 'deferred', 'conflict', '裁决暂缓']],
])
const reasonLabels = new Map([
  ['submitted', '提交已落盘'], ['duplicate', '重复提交'], ['extracted', '提炼结果已落盘'],
  ['accepted', '已通过晋升检查'], ['decision', '已记录裁决'], ['postponed', '暂缓裁决'],
  ['decay', '符合降级条件'], ['deduplicated', '重复内容'], ['write_failed', '写入失败'],
  ['unavailable', '依赖不可用'], ['repair_applied', '修复已执行'], ['recheck_passed', '复查通过'],
  ['recheck_failed', '复查未通过'], ['blocked', '暂不满足执行条件'], ['budget', '本轮额度已用完'],
  ['no_change', '未发生变更'],
])
const failureLabels = new Map([
  ['promote', '晋升失败'], ['demote', '遗忘失败'], ['decide', '裁决失败'],
  ['repair', '修复失败'], ['recover', '恢复失败'],
])

function recordedReason(value: SQLOutputValue) {
  if (typeof value !== 'string' || !value.trim()) return { reason: null, reasonState: 'unrecorded' }
  if (value.length > 120 || !/^[\p{L}\p{N} ，。、：；！？（）“”‘’,;!?]+\.?$/u.test(value)
    || /\d{5}|[A-Za-z0-9]{24}/.test(value)) return { reason: null, reasonState: 'withheld' }
  return { reason: value, reasonState: 'recorded' }
}

function reference(value: SQLOutputValue) {
  return typeof value === 'string' && /^[\w.:-]{1,96}$/.test(value) ? value : null
}

function project(row: Record<string, SQLOutputValue>, expectedScope: string, restricted: boolean) {
  const { id, action, outcome } = row
  const scopeId = reference(row.scope_id)
  if (row.scope_id !== null && scopeId !== expectedScope) return null
  const known = typeof action === 'string' && actions.get(action)
  if (!known) return null
  if (restricted && row.event_id !== null && outcome === null) return null
  const [kind, executed, object, label] = known
  const verified = kind === 'recover' && outcome === 'verified'
  if (outcome !== null && outcome !== 'executed' && outcome !== 'failed' && outcome !== 'deferred'
    && outcome !== 'unchanged' && !(kind === 'recover' && outcome === 'recovered') && !verified) return null
  const result = verified ? 'recovered' : outcome === 'failed' || outcome === 'deferred' || outcome === 'unchanged'
    ? outcome : executed
  const at = row.occurred_at ?? row.at
  const format = row.occurred_at === null ? /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$/
    : /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/
  const time = typeof at === 'string' && format.test(at) && Number.isFinite(Date.parse(at)) ? at : null
  const why = restricted ? reasonLabels.get(String(row.reason_code)) ?? null : row.reason
  return {
    id: typeof id === 'bigint' && id > 0n ? id.toString() : typeof id === 'string' && id.trim() ? id : null,
    at: time, action, kind, result, label, object, ...recordedReason(why),
    batchId: reference(row.batch_id), incident: reference(row.incident_id), scopeId,
    eventId: reference(row.event_id), operationId: reference(row.operation_id),
    objectId: reference(row.object_id), attemptId: reference(row.attempt_id),
    confirmedDecision: kind === 'decide' && outcome === 'executed' && ['replace', 'keep', 'coexist'].includes(result),
  }
}

type ActivityRecord = NonNullable<ReturnType<typeof project>>

export function readActivity(db: DatabaseSync, expectedScope: string) {
  try {
    const columns = new Set(db.prepare('PRAGMA table_info(audit)').all().map(row => row.name))
    const optional = ['batch_id', 'incident_id', 'outcome', 'reason', 'event_id', 'operation_id',
      'object_id', 'scope_id', 'attempt_id', 'occurred_at', 'reason_code'].map(name =>
      columns.has(name) ? `substr(${name}, 1, 201) AS ${name}` : `NULL AS ${name}`)
    const query = db.prepare(`SELECT id, at, action, ${optional.join(', ')}
      FROM audit ORDER BY id DESC LIMIT ?`)
    query.setReadBigInts(true)
    const rows = query.all(WINDOW_SIZE + 1)
    const seen = new Set<string>()
    const records: ActivityRecord[] = []
    for (const row of rows.slice(0, WINDOW_SIZE).reverse()) {
      const record = project(row, expectedScope, columns.has('reason_code'))
      if (!record) continue
      if (record.scopeId && record.eventId) {
        if (seen.has(record.eventId)) continue
        seen.add(record.eventId)
      }
      records.push(record)
    }
    records.reverse()
    if (rows.length && !records.length) return null
    return { records, truncated: rows.length > WINDOW_SIZE }
  } catch {
    return null
  }
}

interface Group {
  groupId: string | null
  latest: ActivityRecord
  count: number
  decisions: number | null
  attemptTimes: (string | null)[]
}

function describe({ latest, count, attemptTimes }: Group, complete: boolean) {
  let label = latest.label
  if (latest.result === 'deferred') return '已暂缓'
  if (latest.result === 'unchanged') return '未发生变更'
  if (latest.result === 'recovered') label = '已恢复，复查通过'
  else if (latest.result === 'failed') {
    if (complete && attemptTimes.length > 1) return `仍未恢复 · 已尝试 ${attemptTimes.length} 次`
    label = failureLabels.get(latest.kind) ?? '执行失败'
  } else if (latest.kind === 'promote' && complete) return `晋升 ${count} 条`
  return complete && count > 1 ? `${label} · ${count} 次` : label
}

function correlation(record: ActivityRecord) {
  const { id, batchId, scopeId, operationId, objectId, eventId } = record
  return id && batchId && scopeId && operationId && objectId && eventId
    ? JSON.stringify([scopeId, batchId, operationId, objectId]) : null
}

export function assembleActivity(records: ActivityRecord[], complete: boolean) {
  const groups: Group[] = []
  const batches = new Map<string, Group>()
  const failures = new Map<string, Group>()
  for (const record of records.slice().reverse()) {
    const { action, result, reason } = record
    const batch = correlation(record)
    const incident = batch && record.incident ? JSON.stringify([batch, record.incident]) : null
    const failure = incident ? failures.get(incident) : undefined
    if (incident && failure && result === 'recovered') {
      failure.latest = record
      failure.count = 1
      failures.delete(incident)
      continue
    }
    if (failure && result === 'failed' && reason && failure.latest.action === action && failure.latest.reason === reason) {
      failure.latest = record
      failure.count++
      failure.attemptTimes.push(record.at)
      continue
    }
    const linkedAttempt = incident && (result === 'failed' || result === 'recovered')
    const batchKey = batch && reason && !linkedAttempt ? JSON.stringify([batch, action, result, reason, incident]) : null
    const matched = batchKey && batches.get(batchKey)
    if (matched) {
      matched.latest = record
      matched.count++
      matched.decisions = matched.decisions !== null && record.confirmedDecision ? matched.decisions + 1 : null
      continue
    }
    const group = {
      groupId: record.id, latest: record, count: 1, decisions: record.confirmedDecision ? 1 : null,
      attemptTimes: incident && result === 'failed' ? [record.at] : [],
    }
    groups.push(group)
    if (batchKey) batches.set(batchKey, group)
    if (incident && result === 'failed') failures.set(incident, group)
  }
  const latest = new Map(groups.map(group => [group.latest, group]))
  return records.filter(record => latest.has(record)).map(record => {
    const group = latest.get(record)!
    const { id, at, kind, result, reason, reasonState, object } = group.latest
    const { batchId, scopeId, operationId, objectId, eventId, attemptId } = group.latest
    const countScope = correlation(group.latest) ? complete ? 'group' : 'partial' : null
    const confirmed = countScope === 'group'
    return {
      id, groupId: group.groupId, batchId, scopeId, operationId, objectId, eventId, attemptId,
      at, kind, result, resultText: describe(group, complete),
      reason, reasonState, object, count: complete ? group.count : null, countScope,
      adjudicationCount: confirmed ? group.decisions : null,
      ...(group.attemptTimes.length ? { attemptTimes: group.attemptTimes } : {}),
    }
  })
}
