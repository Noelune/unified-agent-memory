import type { AutonomyActivity, AutonomyRead } from './types.ts'

const DAY_MS = 24 * 60 * 60 * 1000

function timestamp(value: string | null) {
  const time = Date.parse(value ?? '')
  return Number.isFinite(time) ? time : -Infinity
}

function evidenceTime(value: string | null) {
  if (!value || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return -Infinity
  const day = value.slice(0, 10)
  const date = new Date(day)
  if (!Number.isFinite(date.getTime()) || !date.toISOString().startsWith(day)) return -Infinity
  return timestamp(value)
}

function groupActivity(activity: AutonomyActivity[], incomplete: boolean) {
  const entries = [...activity].sort((left, right) => timestamp(right.at) - timestamp(left.at))
  const groups = new Map<string, AutonomyActivity[]>()
  const occurrences = new Map<string, number>()
  const seen = new Set<string>()
  for (const entry of entries) {
    const { batchId, kind, reason, scopeId, operationId, objectId, eventId, groupId } = entry
    if (scopeId && eventId) {
      const identity = JSON.stringify([scopeId, eventId])
      if (seen.has(identity)) continue
      seen.add(identity)
    }
    if (!entry.id || !batchId || !kind || !reason || !scopeId || !operationId || !objectId || !eventId) {
      const key = JSON.stringify(['event', entry.id, entry.at, kind, reason, entry.result, entry.object])
      const occurrence = occurrences.get(key) ?? 0
      occurrences.set(key, occurrence + 1)
      groups.set(`${key}:${occurrence}`, [entry])
      continue
    }
    const key = JSON.stringify([scopeId, batchId, operationId, objectId, groupId, kind, reason])
    const group = groups.get(key)
    if (group) group.push(entry)
    else groups.set(key, [entry])
  }
  return Array.from(groups, ([key, rows]) => {
    const latest = rows[0]
    const count = !incomplete && latest.id && latest.batchId && latest.scopeId && latest.operationId
      && latest.objectId && latest.eventId && latest.count && latest.count >= rows.length
      && rows.every(row => row.countScope === 'group' && row.count === latest.count) ? latest.count : null
    const decisions = latest.adjudicationCount
    const adjudicationCount = count && decisions && decisions <= count
      && rows.every(row => row.adjudicationCount === decisions && ['replace', 'keep', 'coexist'].includes(row.result ?? ''))
      ? decisions : null
    return { key, latest, rows, count, adjudicationCount }
  })
}

export function activityFeed(read: AutonomyRead) {
  const { activity, activityPage, generatedAt, activityCoveredSince, lastChangeAt } = read.data
  const groups = groupActivity(activity ?? [], Boolean(activityPage?.gap || activityPage?.truncated))
  const end = evidenceTime(generatedAt)
  const start = end - DAY_MS
  const since = evidenceTime(activityCoveredSince)
  const last = evidenceTime(lastChangeAt)
  const live = read.source === 'live' && Number.isFinite(end)
  const covered = live && Number.isFinite(since) && since <= end
  const change = live && Number.isFinite(last) && last <= end ? last : null
  const wholePage = activityPage?.complete === true && activityPage.gap === false
    && activityPage.truncated === false && activityPage.nextCursor === null
  const consistent = covered && wholePage && (lastChangeAt === null || change !== null)
    && activity !== null && activity.every(entry => {
      const time = evidenceTime(entry.at)
      return Number.isFinite(time) && time <= end
    })
  const hasWindow = consistent && since <= start
  const recent = hasWindow ? groups.filter(group => timestamp(group.latest.at) >= start) : groups
  const missingChanges = change !== null && !recent.length && change >= start
  return {
    groups, recent,
    pageGroupCount: activity === null ? null : groups.length,
    completeDay: hasWindow && !read.stale && !read.error && !missingChanges,
    coveredSince: covered ? activityCoveredSince : null,
    lastChangeAt: change,
    observedSince: consistent && since > start ? since : null,
    missingChanges,
  }
}

function resultLabel(result: string): string {
  switch (result) {
    case 'submitted': return '已提交'
    case 'duplicate': return '已拦截重复提交'
    case 'promoted': return '已晋升'
    case 'demoted': return '已执行遗忘降级'
    case 'changed': return '已执行修复，待复查'
    case 'pending_verification': return '已执行恢复，待复查'
    case 'recovered': return '已恢复，复查通过'
    case 'replace': return '采用新说法'
    case 'keep': return '保留旧说法'
    case 'coexist': return '两种说法并存'
    case 'skip': return '已跳过'
    case 'failed': return '执行失败'
    case 'deferred': return '已暂缓'
    case 'unchanged': return '未发生变更'
    default: return result
  }
}

function rowResultLabel(row: AutonomyActivity): string {
  const local = row.result ? resultLabel(row.result) : '结果未知（快照未上报）'
  if (!row.resultText) return local
  // The server keeps the bare verb for a single promotion; the client has
  // always rendered that as a completed action. Richer server labels (counts,
  // retries, verified recovery) carry information the client cannot derive.
  if (row.result === 'promoted' && row.resultText === '晋升') return local
  return row.resultText
}

export function activityResult(rows: AutonomyActivity[]) {
  const results = new Map<string, Set<string>>()
  for (const row of rows) {
    const label = rowResultLabel(row)
    const objects = results.get(label) ?? new Set<string>()
    objects.add(row.object ?? '对象未知（快照未上报）')
    results.set(label, objects)
  }
  return Array.from(results, ([label, objects]) => `${label} · ${Array.from(objects).join('、')}`).join('；')
}
