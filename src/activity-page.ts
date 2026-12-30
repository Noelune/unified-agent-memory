import { createHash } from 'node:crypto'
import { assembleActivity } from './autonomy-activity.ts'
import type { readActivity } from './autonomy-activity.ts'

export function activityPage(
  window: NonNullable<ReturnType<typeof readActivity>>,
  scope: string,
  url?: string,
) {
  const { records, truncated } = window
  const query = new URLSearchParams(url?.includes('?') ? url.slice(url.indexOf('?') + 1) : '')
  const cursors = query.getAll('cursor')
  const rawLimit = query.get('limit') ?? ''
  const limit = /^[1-9]\d*$/.test(rawLimit) ? Math.min(Number(rawLimit), 100) : 20
  if (records.some(record => !record.id || !/^[1-9]\d{0,18}$/.test(record.id))) {
    return {
      activity: cursors.length ? null : assembleActivity(records, false).slice(0, limit),
      activityPage: { gap: true, truncated, complete: false, restartCursor: null, nextCursor: null, resumeCursor: null },
    }
  }
  const newest = BigInt(records[0]?.id ?? 0)

  function cursor(after: bigint, head: bigint, before: bigint) {
    const position = `${after}.${head}.${before}`
    const anchor = records.find(row => row.id === after.toString())
    const history = head ? records.filter(row => BigInt(row.id!) <= head) : null
    const stamp = createHash('sha256').update(JSON.stringify([scope, position, anchor, history])).digest('hex').slice(0, 24)
    return `${position}.${stamp}`
  }

  let after = 0n
  let head = 0n
  let before = 0n
  if (cursors.length) {
    const [value] = cursors
    const match = /^(\d{1,19})\.(\d{1,19})\.(\d{1,19})\.[a-f0-9]{24}$/.exec(value)
    if (match) [after, head, before] = match.slice(1).map(BigInt)
    const missedWindow = !head && !after && truncated
    if (!match || cursors.length !== 1 || missedWindow || value !== cursor(after, head, before)) {
      return {
        activity: null,
        activityPage: { gap: true, truncated, complete: false, restartCursor: cursor(0n, newest, 0n), nextCursor: null, resumeCursor: null },
      }
    }
  }
  if (!head) head = newest
  const groups = assembleActivity(records.filter(record => BigInt(record.id!) <= head), !truncated)
    .filter(group => BigInt(group.id!) > after && (!before || BigInt(group.id!) < before))
  const activity = groups.slice(0, limit)
  const nextCursor = groups.length > limit ? cursor(after, head, BigInt(activity[limit - 1].id!)) : null
  const complete = !truncated && !cursors.length && !nextCursor
  return {
    activity,
    activityPage: { gap: false, truncated, complete, restartCursor: null, nextCursor, resumeCursor: cursor(head, 0n, 0n) },
  }
}
