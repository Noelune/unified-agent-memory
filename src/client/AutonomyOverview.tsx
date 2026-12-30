import { h, useEffect, useRef, useState } from '../deps.ts'
import { activityFeed, activityResult } from './activity.ts'
import { MemoryIcon } from './Icons.tsx'
import type { AutonomyActivity, AutonomyAnomaly, AutonomyRead } from './types.ts'

type Value = string | number | boolean | null
type Facts = Record<string, Value | ReturnType<typeof h>>

type HealthKey = 'effective' | 'isolated' | 'disputed' | 'dormant'
type HealthRow = { key: HealthKey; label: string; value: number }

const HEALTH_LABELS: Record<HealthKey, string> = {
  effective: '有效', dormant: '休眠', isolated: '隔离', disputed: '争议',
}

function display(value: Value): string {
  if (value === null) return '未知'
  if (typeof value === 'boolean') return value ? '是' : '否'
  return String(value)
}

function stateLabel(state: string | null): string {
  switch (state) {
    case 'idle': return '空闲'
    case 'ready': return '就绪'
    case 'running': return '运行中'
    case 'stale': return '上次已知／当前未知'
    case 'failed': return '补跑失败'
    case 'timeout': return '补跑超时'
    case 'busy': return '忙碌'
    case 'waiting': return '等待中'
    case 'paused': return '已暂停'
    case 'blocked': return '受阻'
    case 'degraded': return '降级运行'
    case 'error': return '异常'
    case 'disabled': return '已停用'
    case 'unconfigured': return '未配置'
    default: return display(state)
  }
}

export function modeLabel(mode: string | null): string {
  switch (mode) {
    case 'check': return '仅检查'
    case 'write': return '写入模式'
    case 'auto':
    case 'automatic': return '自动'
    case 'manual': return '手动'
    case 'off':
    case 'disabled': return '已停用'
    default: return display(mode)
  }
}

function actionLabel(action: string | null): string {
  switch (action) {
    case 'catchup': return '正在补跑'
    case 'idle': return '空闲'
    case 'check': return '检查中'
    case 'promote': return '晋升中'
    case 'forget': return '整理中'
    case 'repair': return '修复中'
    case 'recover': return '恢复中'
    case 'wait': return '等待中'
    default: return display(action)
  }
}

function pad(number: number) {
  return String(number).padStart(2, '0')
}

function clock(value: string | number | null, includeDate = false): string | null {
  if (value === null) return null
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return null
  const today = new Date()
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  if (!includeDate && date.toDateString() === today.toDateString()) return time
  const year = date.getFullYear() === today.getFullYear() ? '' : `${date.getFullYear()}-`
  return `${year}${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${time}`
}

function timestamp(value: string | null | undefined) {
  if (value == null) return '未知'
  const label = clock(value, true)
  return label ? h('time', { dateTime: value, title: value }, label) : h('span', { title: value }, value)
}

export function syncLabel(read: AutonomyRead): string {
  const generated = clock(read.data.generatedAt)
  if (generated) return `上次同步 ${generated}`
  const received = clock(read.receivedAt)
  return received ? `${received} 读到` : '同步时间未知'
}

function facts(values: Facts) {
  return h('dl', { className: 'dsh-memory-facts' },
    ...Object.entries(values).map(([label, value]) => h('div', { key: label },
      h('dt', null, label),
      h('dd', null, value !== null && typeof value === 'object' ? value : display(value)),
    )),
  )
}

function percentage(value: number, total: number): string {
  return `${Math.round((value / total) * 100)}%`
}

function oldestBacklog(value: number | null): string {
  if (value === null) return '未知'
  return value > 0 && value < 0.01 ? '不足 0.01 小时' : `${Number(value.toFixed(2))} 小时`
}

function distributionTrack(value: number | null, max: number) {
  return h('span', { className: 'dsh-memory-distribution-track', 'aria-hidden': 'true' },
    value !== null && value > 0 ? h('i', {
      className: 'dsh-memory-distribution-fill', style: { width: `${(value / max) * 100}%` },
    }) : null,
  )
}

function healthDistribution(health: AutonomyRead['data']['health']) {
  const rows = (Object.keys(HEALTH_LABELS) as HealthKey[]).map(key => ({
    key, label: HEALTH_LABELS[key], value: key === 'effective' ? health.effectiveFacts ?? null : health[key],
  }))
  const known = rows.filter((row): row is HealthRow => row.value !== null)
  const sum = known.reduce((total, row) => total + row.value, 0)
  const complete = health.comparable === true && !!health.inventory && known.length === rows.length && Number.isSafeInteger(sum)
  return { rows, known, total: complete ? sum : null }
}

function healthComposition(rows: HealthRow[], total: number, effective: number) {
  const max = Math.max(...rows.map(row => row.value))
  const share = percentage(effective, total)
  let offset = 0
  const segments = rows.map(({ key, value }) => {
    if (!value) return null
    const start = offset
    offset += value
    return h('circle', { key, 'data-category': key, cx: 64, cy: 64, r: 50,
      pathLength: total, strokeDasharray: `${value} ${total}`, strokeDashoffset: -start })
  })
  return h('div', { className: 'dsh-memory-composition' },
    h('figure', { className: 'dsh-memory-dial' },
      h('svg', { viewBox: '0 0 128 128', 'aria-hidden': true, focusable: false },
        h('circle', { className: 'dsh-memory-ring-ticks', cx: 64, cy: 64, r: 61,
          pathLength: 100, strokeWidth: 3.5, strokeDasharray: '.23 .77' }),
        h('g', { transform: 'rotate(-90 64 64)', strokeWidth: 10 },
          h('circle', { className: 'dsh-memory-ring-track', cx: 64, cy: 64, r: 50 }),
          ...segments,
        ),
      ),
      h('figcaption', null, h('strong', null, share), '有效占比'),
    ),
    h('div', {
      className: 'dsh-memory-distribution', role: 'list', 'aria-label': '库健康分布',
      'aria-describedby': 'dsh-memory-health-conclusion',
    },
      ...rows.map(row => h('div', {
        key: row.key, className: 'dsh-memory-distribution-row', role: 'listitem', 'data-category': row.key,
      },
        h('span', { className: 'dsh-memory-legend-label' }, row.label),
        h('span', { className: 'dsh-memory-distribution-value' }, row.value),
        h('span', { className: 'dsh-memory-distribution-share' }, percentage(row.value, total)),
        distributionTrack(row.value, max),
      )),
    ),
    h('p', { className: 'dsh-memory-chart-conclusion', id: 'dsh-memory-health-conclusion' },
      h('span', null, `共 ${total} 条，有效占总存量 ${share}；`),
      h('span', null, `其余分类共 ${total - effective} 条。`),
    ),
  )
}

function healthBlock(health: AutonomyRead['data']['health'], stale: boolean) {
  const { rows, known, total } = healthDistribution(health)
  const canDraw = total !== null && total > 0
  return h('section', { className: 'dsh-memory-longterm-block dsh-memory-health', 'aria-label': '库健康' },
    h('div', { className: 'dsh-memory-longterm-head' },
      h('h4', null, '库健康'),
      h('p', { className: 'dsh-memory-backlog' },
        h('span', null, stale ? '上次快照' : '当前快照'),
        h('span', null, '最老积压：' + (health.backlogState === 'empty' ? '无积压' : oldestBacklog(health.oldestBacklogHours))),
      ),
    ),
    canDraw ? healthComposition(known, total, health.effectiveFacts!)
      : h('p', { className: 'dsh-memory-chart-note' }, !known.length && health.effective === null
        ? '四类计数均未知，暂时无法判断存量分布。'
        : total === 0 ? '四类存量均为 0，暂无可比较的记忆。'
        : known.length === rows.length ? '四类计数无法按同一口径安全合计，无法计算有效占比。'
        : '部分分类计数未知，无法计算有效占比。'),
    !canDraw && (known.length || health.effective !== null) ? h('div', { className: 'dsh-memory-longterm-facts' },
      facts({ ...(total === null && health.effective !== null ? { 索引活跃行: health.effective } : {}),
        ...Object.fromEntries(known.map(row => [row.label, row.value])) }),
    ) : null,
    health.inventory ? h('p', { className: 'dsh-memory-chart-note' }, '同一事实只计一次，依次计入隔离、争议、休眠或有效。') : null,
    health.inventory?.queues ? h('p', { className: 'dsh-memory-chart-note' }, '积压范围：失败任务队列与提炼队列。') : null,
  )
}

function recallConclusion(recall: AutonomyRead['data']['recall']): string {
  const { degraded } = recall
  const noInjections = recall.window?.coverage === 'complete' && recall.injected === 0
  const feedbackCoverage = recall.window?.coverage !== 'partial' && recall.injected && recall.feedbackCoverage
    ? recall.feedbackCoverage : null
  if (!noInjections && feedbackCoverage === null && degraded === null) return '反馈覆盖率和降级情况均未知。'
  const coverage = noInjections ? '反馈覆盖率不适用（注入为 0）' : feedbackCoverage === null ? '反馈覆盖率未知'
    : `反馈覆盖率为 ${feedbackCoverage <= 1 ? percentage(feedbackCoverage, 1) : feedbackCoverage}`
  const status = degraded === null ? '降级情况未知'
    : typeof degraded === 'number' ? `降级计数为 ${degraded}`
    : degraded ? '已降级' : '未见降级信号'
  return `${coverage}，${status}。`
}

function recallBlock(recall: AutonomyRead['data']['recall']) {
  const rows = [
    { label: '发起', value: recall.initiated, icon: 'forward' },
    { label: '注入', value: recall.injected, icon: 'library' },
    { label: recall.window ? '采纳' : '采用', value: recall.adopted, icon: 'check' },
  ] as const
  const known = rows.filter(row => row.value !== null)
  const max = Math.max(0, ...known.map(row => row.value!))
  const canDraw = recall.window?.coverage === 'complete' && known.length >= 2 && max > 0
  return h('section', { className: 'dsh-memory-longterm-block dsh-memory-recall', 'aria-label': '召回质量' },
    h('div', { className: 'dsh-memory-longterm-head' },
      h('h4', null, '召回质量'),
      h('p', { className: 'dsh-memory-chart-conclusion', id: 'dsh-memory-recall-conclusion' }, recallConclusion(recall)),
    ),
    canDraw ? h('div', {
      className: 'dsh-memory-distribution dsh-memory-recall-counts', role: 'list', 'aria-label': '召回质量独立计数',
      'aria-describedby': 'dsh-memory-recall-conclusion',
    },
      ...rows.map(({ label, value, icon }) => h('div', {
        key: label, className: 'dsh-memory-distribution-row', role: 'listitem',
      },
        h('span', { className: 'dsh-memory-legend-label' }, h(MemoryIcon, { name: icon }), label),
        value === null ? null : distributionTrack(value, max),
        h('span', { className: 'dsh-memory-distribution-value', 'data-unknown': value === null }, display(value)),
      )),
    ) : h('p', { className: 'dsh-memory-chart-note' }, !known.length
      ? '发起、注入和采用次数均未知。'
      : known.length < 2 ? '仅一项计数已知，暂时无法比较。'
      : max === 0 ? '已知计数均为 0。' : '观测范围不完整，仅列出已知计数。'),
    !canDraw && known.length ? h('div', { className: 'dsh-memory-longterm-facts dsh-memory-recall-facts' },
      facts(Object.fromEntries(rows.map(({ label, value }) => [label, value]))),
    ) : null,
    known.length ? h('p', { className: 'dsh-memory-chart-note' }, '三项独立统计，不解释为转化漏斗。') : null,
    recall.window ? h('p', { className: 'dsh-memory-chart-note dsh-memory-recall-window' },
      h('span', null, '按发起请求去重', recall.window.coverage === 'complete' ? ' · 完整覆盖' : ' · 仅统计已记录请求，覆盖不完整'),
      h('span', null, timestamp(recall.window.from), ' 至 ', timestamp(recall.window.to), '（不含结束时刻）'),
      h('span', null, '回执截至 ', timestamp(recall.window.asOf)),
    ) : null,
    recall.window ? h('p', { className: 'dsh-memory-chart-note' },
      recall.adopted === null ? '采纳未知。' : `只计宿主明确确认的请求，本窗采用 ${recall.adopted} 次。`,
      '反馈覆盖率按有明确反馈的注入请求占比计算，包含明确未采用。',
    ) : null,
  )
}

export function LibraryPage({ read }: { read: AutonomyRead }) {
  if (read.source === 'mock') return h('p', { className: 'dsh-memory-library-state' },
    read.error ? '库快照暂不可读，无法判断库健康和召回质量。' : '正在读取库快照…',
  )
  const { window, bySource } = read.data.recall
  const sources = window && bySource?.length ? bySource : null
  return h('div', { className: 'dsh-memory-library-page' },
    read.stale ? h('p', { className: 'dsh-memory-library-state' }, '读取失败，以下为上次快照，数据可能已过期。') : null,
    healthBlock(read.data.health, read.stale),
    recallBlock(read.data.recall),
    h('section', { className: 'dsh-memory-longterm-block dsh-memory-sources', 'aria-label': '来源贡献' },
      h('div', { className: 'dsh-memory-longterm-head' },
        h('h4', null, h(MemoryIcon, { name: 'library', size: 17 }), '来源贡献'),
        sources ? null : h('span', { className: 'dsh-memory-sources-unavailable' }, '暂不可读'),
      ),
      sources ? h('div', { className: 'dsh-memory-longterm-facts' },
        facts(Object.fromEntries(sources.map(({ category, injected }) => [
          category === 'canonical' ? '规范记忆注入' : '知识库注入', injected,
        ]))),
      ) : null,
      h('p', { className: 'dsh-memory-chart-note' }, sources
        ? '仅列同窗内有来源回执的注入请求。按来源内去重，多来源不可相加。'
        : '快照未提供分来源统计。'),
    ),
  )
}

function ActivityReason({ reason }: { reason: string }) {
  const text = useRef<HTMLSpanElement>(null)
  const [expanded, setExpanded] = useState(false)
  const [clipped, setClipped] = useState(false)
  useEffect(() => {
    const element = text.current
    if (!element || expanded) return
    const measure = () => setClipped(element.scrollHeight > element.clientHeight)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [reason, expanded])
  return h('div', { className: 'dsh-memory-event-reason' },
    h('span', { ref: text, 'data-expanded': expanded }, '原因：' + reason),
    clipped ? h('button', {
      type: 'button', className: 'dsh-memory-reason-toggle', 'aria-expanded': expanded,
      'aria-label': expanded ? '收起理由' : '展开理由', onClick: () => setExpanded(!expanded),
    }, expanded ? '收起' : '展开') : null,
  )
}

function quietActivitySummary(read: AutonomyRead, feed: ReturnType<typeof activityFeed>) {
  return read.stale ? '活动同步中断，最近变化未知'
    : feed.missingChanges ? '最近变化明细暂不可读'
    : feed.completeDay ? '近 24 小时没有记录到变化'
    : feed.observedSince !== null ? `仅从 ${clock(feed.observedSince)} 开始观测，未记录变化`
    : '当前范围未记录变化，仅限本页，近 24 小时覆盖未知'
}

function quietActivity(read: AutonomyRead, feed: ReturnType<typeof activityFeed>) {
  const { lastCheckAt, lastCheckResult } = read.data.system
  const last = feed.lastChangeAt === null ? null : new Date(feed.lastChangeAt)
  const date = last ? `${last.getFullYear()}-${pad(last.getMonth() + 1)}-${pad(last.getDate())}` : '未知'
  const check = clock(lastCheckAt)
  return h('div', { className: 'dsh-memory-quiet' },
    h('strong', null, quietActivitySummary(read, feed)),
    h('span', null, `${read.stale ? '上次快照 · ' : ''}最后一次变化：${date}`),
    h('span', null, `最近检查${check ? `（${check}）` : ''}：${lastCheckResult ?? '结论未知'}`),
  )
}

function activityKindLabel(kind: string | null): string {
  switch (kind) {
    case 'submission':
    case 'submit': return '提交'
    case 'digestion':
    case 'digest': return '提炼'
    case 'adjudication':
    case 'decide': return '裁决'
    case 'promotion':
    case 'promote': return '晋升'
    case 'demotion':
    case 'demote': return '降级'
    case 'forgetting':
    case 'forget': return '遗忘'
    case 'quarantine':
    case 'isolation':
    case 'isolate': return '隔离'
    case 'inspection':
    case 'inspect':
    case 'check': return '巡检'
    case 'repair': return '修复'
    case 'recovery':
    case 'recover': return '恢复'
    default: return kind ?? '类型未知'
  }
}

function batchCount(count: number | null, decisions: boolean) {
  const label = count === null && decisions ? '裁决项数未知' : count !== null && count > 1 ? `同批 ${count} 项` : null
  return label ? h('span', { className: 'dsh-memory-event-batch' }, label) : null
}

function activityChip(entry: AutonomyActivity) {
  const icon = isAdjudication(entry) ? 'ruling'
    : entry.kind === 'promotion' || entry.kind === 'promote' ? 'promote'
    : entry.kind === 'repair' ? 'repair' : 'activity'
  const className = icon === 'ruling' ? 'dsh-memory-chip dsh-memory-chip-warning'
    : icon === 'promote' ? 'dsh-memory-chip dsh-memory-chip-promotion'
    : icon === 'repair' ? 'dsh-memory-chip dsh-memory-chip-brand' : 'dsh-memory-chip'
  return h('span', { className },
    h(MemoryIcon, { name: icon, size: 14 }),
    activityKindLabel(entry.kind),
  )
}

function activityOutcome(rows: AutonomyActivity[]) {
  const text = activityResult(rows)
  const ambiguous = rows.some(({ result, object }) =>
    result?.includes(' · ') || result?.includes('；') || object?.includes('；'))
  if (ambiguous) return h('strong', null, text)
  return text.split(/(?<=；)/).map((part, index) => {
    const boundary = part.indexOf(' · ')
    return boundary < 0 ? h('strong', { key: index }, part)
      : h('span', { key: index }, h('strong', null, part.slice(0, boundary)), part.slice(boundary))
  })
}

function activityEventList(groups: ReturnType<typeof activityFeed>['groups'], fullPage: boolean, decisions = false) {
  return h('ol', { className: 'dsh-memory-events', 'data-expanded': fullPage },
    ...groups.map(({ key, latest, rows, count, adjudicationCount }) => h('li', { key },
      h('span', { className: 'dsh-memory-event-time', title: latest.at ?? undefined }, clock(latest.at) ?? '时间未知'),
      h('span', { className: 'dsh-memory-event-meta' },
        activityChip(latest),
        batchCount(decisions ? adjudicationCount : count, decisions),
      ),
      h('div', { className: 'dsh-memory-event-body' },
        fullPage ? activityOutcome(rows) : h('strong', null, activityResult(rows)),
      ),
      latest.reason ? h(ActivityReason, { reason: latest.reason })
        : h('span', { className: 'dsh-memory-event-reason' }, '未记录原因'),
    )),
  )
}

function recentActivity(read: AutonomyRead) {
  const feed = activityFeed(read)
  const { groups, recent } = feed
  const hasHistory = groups.length > recent.length
  const visible = recent.slice(0, 3)
  return h('section', {
    className: 'dsh-memory-recent', 'aria-label': '最近变化', 'data-count': feed.pageGroupCount, 'data-history': hasHistory,
  },
    h('div', { className: 'dsh-memory-recent-head' },
      h('h4', null, '最近变化',
        recent.length ? h('span', { className: 'dsh-memory-recent-range' }, feed.completeDay ? '近 24 小时' : '本页') : null,
      ),
    ),
    read.source === 'live' ? h('p', { className: 'dsh-memory-note dsh-memory-recent-meta' },
      read.stale ? '上次快照 · ' : '',
      feed.coveredSince ? h('span', null, '活动覆盖起点 ', timestamp(feed.coveredSince), '，') : '活动覆盖起点未知',
      feed.coveredSince ? h('span', null, '截至 ', timestamp(read.data.generatedAt)) : null,
      feed.lastChangeAt === null ? h('span', null, '最后变化未知')
        : h('span', null, '最后变化时间 ', timestamp(read.data.lastChangeAt)),
    ) : null,
    read.data.activity === null ? h('div', { className: 'dsh-memory-quiet' },
      h('strong', null, feed.lastChangeAt === null
        ? '活动记录暂不可读，最近变化未知'
        : `活动记录暂不可读，最后一次变化：${clock(feed.lastChangeAt)}`),
    ) : !visible.length ? quietActivity(read, feed) :
      activityEventList(visible, false),
  )
}

function isAdjudication(entry: AutonomyActivity): boolean {
  return entry.kind === 'adjudication' || entry.kind === 'decide'
}

function activityReadWith(read: AutonomyRead, activity: AutonomyActivity[] | null): AutonomyRead {
  return { ...read, data: { ...read.data, activity } }
}

function emptyActivitySection(read: AutonomyRead, feed: ReturnType<typeof activityFeed>, kind: '活动' | '裁决') {
  if (feed.pageGroupCount === null) {
    const loading = read.source === 'mock' && !read.error
    return h('div', { className: 'dsh-memory-quiet' },
      h('strong', null, kind === '裁决' ? '裁决记录未知' : '活动记录暂不可读'),
      h('span', null, loading ? '正在读取自治快照…'
        : kind === '裁决' ? '活动明细不可读，无法判断是否有裁决。' : '无法判断本页是否有活动。'),
    )
  }
  return h('div', { className: 'dsh-memory-quiet' },
    h('strong', null, `本页未见${kind}`),
    h('span', null, kind === '裁决' ? '这里只列出本页活动中明确标为裁决的记录。' : quietActivitySummary(read, feed)),
  )
}

function activitySection(read: AutonomyRead, kind: '活动' | '裁决') {
  const feed = activityFeed(read)
  const title = `${kind}记录`
  return h('section', {
    className: 'dsh-memory-activity-section', 'aria-label': title, 'data-count': feed.pageGroupCount,
  },
    h('div', { className: 'dsh-memory-activity-head' },
      h('h4', null, title),
      feed.pageGroupCount === null ? null : h('span', { className: 'dsh-memory-activity-count' },
        `本页${kind} `, h('strong', null, feed.pageGroupCount), ' 组',
      ),
    ),
    feed.groups.length ? activityEventList(feed.groups, true, kind === '裁决') : emptyActivitySection(read, feed, kind),
  )
}

export function ActivityPage({ read }: { read: AutonomyRead }) {
  const { activity, activityPage } = read.data
  const adjudications = activity === null ? null : activity.filter(isAdjudication)
  const warnings: string[] = []
  if (read.stale) warnings.push('上次快照')
  if (activityPage?.gap) warnings.push('活动记录存在断档')
  if (activityPage?.truncated) warnings.push('历史记录已截断')
  return h('div', { className: 'dsh-memory-activity-page' },
    warnings.length || activityPage?.nextCursor ? h('p', {
      className: 'dsh-memory-activity-notices', 'data-warning': warnings.length > 0,
    },
      ...warnings.map(label => h('span', { key: label }, label)),
      activityPage?.nextCursor ? h('span', { className: 'dsh-memory-note' }, '还有下一页') : null,
    ) : null,
    activitySection(read, '活动'),
    activitySection(activityReadWith(read, adjudications), '裁决'),
  )
}

function verdictChip(verdict: string | null, fallback = '未知') {
  const verified = verdict === '已修复，复查通过'
  const className = verified ? 'dsh-memory-chip dsh-memory-chip-brand'
    : verdict === '处置失败' ? 'dsh-memory-chip dsh-memory-chip-error'
    : ['待人工', '受限', '待核', '已冻结', '尚未恢复', '等待复查'].includes(verdict ?? '')
      ? 'dsh-memory-chip dsh-memory-chip-warning' : 'dsh-memory-chip'
  return h('span', { className },
    verified ? h(MemoryIcon, { name: 'check', size: 14 }) : null,
    verdict ?? fallback,
  )
}

function anomalyList(anomalies: AutonomyAnomaly[]) {
  return h('ul', { className: 'dsh-memory-anomalies' },
    ...anomalies.map((entry, index) => h('li', { key: entry.incidentId ?? `${index}:${entry.code ?? ''}` },
      h('strong', null, '异常码：' + display(entry.code)),
      facts({
        影响: entry.impact, 开始时间: timestamp(entry.since), 自动处置: entry.action ?? '未记录处置',
        复查结论: verdictChip(entry.verdict), 检查范围: entry.scope ?? null,
      }),
    )),
  )
}

export function recovery(read: AutonomyRead) {
  const { anomalies, system } = read.data
  const sameCheck = anomalies?.length === 0 && system.lastCheckId && system.lastCheckId === read.data.anomalyCheckId
  const first = anomalies?.[0]
  const since = clock(first?.since ?? null)
  const scope = read.stale ? '上次快照' : '当前范围'
  return h('section', { className: 'dsh-memory-recovery', 'aria-label': '异常与自愈' },
    first ? h('details', null,
      h('summary', { className: 'dsh-memory-disclosure' },
        h('span', { className: 'dsh-memory-disclosure-copy' },
          h('strong', null, h(MemoryIcon, { name: 'repair' }), '异常与自愈'),
          h('span', { className: 'dsh-memory-anomaly-lead' },
            (first.impact ?? '影响未知') + ' · ',
            verdictChip(first.verdict, since ? `始于 ${since}` : '复查结论未知'),
          ),
        ),
        h(MemoryIcon, { name: 'chevron' }),
      ),
      anomalyList(anomalies),
    ) : h('div', { className: 'dsh-memory-quiet' },
      h('h4', null, '异常与自愈'),
      anomalies === null
        ? h('span', null, '异常记录暂不可读，无法判断是否发生异常或自愈。')
        : h('span', null, `${scope}未记录异常，暂无自愈过程可展示。`),
      sameCheck ? h('span', null, `上次检查（${clock(system.lastCheckAt) ?? '时间未知'}）：${system.lastCheckResult ?? '结论未知'}`) : null,
      sameCheck ? h('span', null, '运行原因：' + (system.reason ?? '未知')) : null,
    ),
  )
}

function runtimeGroup(title: string, values: Facts) {
  return h('section', { className: 'dsh-memory-runtime-group' },
    h('h5', null, title), facts(values),
  )
}

export function RuntimePage({ read }: { read: AutonomyRead }) {
  if (read.source === 'mock') return h('p', { className: 'dsh-memory-runtime-state' },
    read.error ? '运行快照暂不可读，无法判断异常与自愈情况。' : '正在读取运行快照…',
  )
  const { generatedAt, batchId, lastChangeAt, system } = read.data
  const feed = activityFeed(read)
  const expired = read.stale || system.state === 'stale'
  const plugin = system.runtimeSource === 'plugin'
  return h('div', { className: 'dsh-memory-runtime-page' },
    read.stale ? h('p', { className: 'dsh-memory-runtime-state' }, '读取失败，以下为上次快照，当前运行状态未知。') : null,
    recovery(read),
    h('details', { className: 'dsh-memory-evidence', open: true },
      h('summary', { className: 'dsh-memory-disclosure' },
        h('strong', null, h(MemoryIcon, { name: 'runtime' }), '运行详情'),
        h(MemoryIcon, { name: 'chevron' }),
      ),
      runtimeGroup('运行状态', {
        状态: stateLabel(expired ? 'stale' : system.state), 模式: modeLabel(system.mode),
        当前动作: expired ? null : actionLabel(system.doing), 原因: system.reason,
        ...(system.configuredMode ? { 配置模式: modeLabel(system.configuredMode) } : {}),
        ...(plugin ? { 运行来源: '插件进程', 上次心跳: timestamp(system.heartbeatAt) } : {}),
      }),
      runtimeGroup('检查与调度', {
        上次检查: timestamp(system.lastCheckAt), 检查结论: system.lastCheckResult, 下次到期: expired ? null : timestamp(system.nextDueAt),
        ...(plugin ? { 重试任务最早到期: expired ? null : timestamp(system.taskDueAt) } : {}),
      }),
      runtimeGroup('观测范围', {
        对账覆盖: read.stale ? '全局覆盖未知' : system.coverage ?? '仅覆盖已接入来源／全局覆盖未知',
        活动覆盖起点: timestamp(feed.coveredSince), 最后变化时间: feed.lastChangeAt === null ? null : timestamp(lastChangeAt),
      }),
      h('footer', { className: 'dsh-memory-note' },
        h('div', null, '快照生成：', timestamp(generatedAt)),
        h('div', null, '上次读到：' +
          (read.receivedAt === null ? '未知' : new Date(read.receivedAt).toLocaleString('zh-CN'))),
        h('div', null, '批次：' + display(batchId)),
      ),
    ),
  )
}

function effectiveDial(read: AutonomyRead) {
  const { health } = read.data
  const total = read.source === 'live' ? healthDistribution(health).total : null
  if (total === null || total <= 0) return h('div', { className: 'dsh-memory-share-note' },
    h('span', null, '有效记忆占比'),
    h('strong', null, total === 0 ? '不适用' : '未知'),
    total === 0 ? h('span', null, '四类存量均为 0') : null,
  )
  const effective = health.effectiveFacts!
  return h('figure', { className: 'dsh-memory-dial' },
    h('svg', { viewBox: '0 0 104 104', 'aria-hidden': true, focusable: false },
      h('circle', { className: 'dsh-memory-ring-ticks', cx: 52, cy: 52, r: 49,
        pathLength: 120, strokeWidth: 3.5, strokeDasharray: '.4 1.6' }),
      h('circle', { className: 'dsh-memory-ring-track', cx: 52, cy: 52, r: 40, strokeWidth: 6 }),
      effective > 0 ? h('circle', { 'data-category': 'effective', cx: 52, cy: 52, r: 40,
        pathLength: 100, strokeWidth: 6, strokeDasharray: `${effective / total * 100} 100`,
        transform: 'rotate(-90 52 52)' }) : null,
    ),
    h('figcaption', null, h('strong', null, percentage(effective, total)), '有效记忆'),
  )
}

function feedbackBar(read: AutonomyRead) {
  const { window, injected, feedbackCoverage } = read.data.recall
  const complete = read.source === 'live' && window?.coverage === 'complete'
  const share = complete && injected !== null && injected > 0
    && feedbackCoverage !== null && feedbackCoverage > 0 && feedbackCoverage <= 1 ? feedbackCoverage : null
  return h('div', { className: 'dsh-memory-feedback' },
    h('span', null, '反馈覆盖率'),
    share === null ? null : distributionTrack(share, 1),
    h('strong', null, share !== null ? percentage(share, 1)
      : complete && injected === 0 ? '不适用（注入为 0）' : '未知'),
  )
}

function now(read: AutonomyRead) {
  const { state, doing, reason, lastDoing } = read.data.system
  const unavailable = read.source === 'mock' && Boolean(read.error)
  const status = read.stale ? '数据可能已过期' : read.source === 'live' ? stateLabel(state)
    : read.error ? '自治快照暂不可读' : '正在读取自治快照…'
  const explanation = read.stale ? '读取失败，以下为上次读到的快照。'
    : unavailable ? '原因未知，以下为占位数据。' : reason ?? '原因未知'
  const actionLine = h('div', { className: 'dsh-memory-now-action' },
    read.stale ? '上次状态：' + stateLabel(state)
      : state === 'stale' ? '上次动作：' + (lastDoing === 'catchup' ? '补跑' : actionLabel(lastDoing ?? null))
        : doing === null ? '当前动作未知' : actionLabel(doing))
  const reasonLine = h('div', { className: 'dsh-memory-reason' }, explanation)
  return h('section', {
    className: 'dsh-memory-now', 'aria-label': '现在', 'data-stale': read.stale, 'data-unavailable': unavailable,
    'data-state': state ?? 'unknown',
  },
    h('h4', null,
      h('span', { className: 'dsh-memory-now-label' }, '现在'),
      h('span', { className: 'dsh-memory-now-state' }, status),
    ),
    h('div', { className: 'dsh-memory-now-detail' },
      ...(read.stale || unavailable ? [reasonLine, actionLine] : [actionLine, reasonLine]),
    ),
    effectiveDial(read),
    feedbackBar(read),
    h('span', { className: 'dsh-memory-sync' }, syncLabel(read)),
  )
}

function keyConclusion(read: AutonomyRead) {
  const result = read.source === 'live' ? read.data.system.lastCheckResult : null
  const text = !result ? '上次检查结论未知' : read.stale ? `上次快照：${result}` : result
  return h('section', { className: 'dsh-memory-conclusion', 'aria-label': '关键结论', 'data-unknown': !result },
    h('h4', null, '关键结论'),
    h('p', null, text),
  )
}

export function AutonomyOverview({
  read, onOpenActivity,
}: { read: AutonomyRead; onOpenActivity?: () => void }) {
  return h('div', { className: 'dsh-memory-overview' },
    now(read),
    keyConclusion(read),
    recentActivity(read),
    onOpenActivity ? h('button', {
      type: 'button', className: 'dsh-memory-page-link', onClick: onOpenActivity,
    }, '查看活动记录', h(MemoryIcon, { name: 'forward', size: 15 })) : null,
  )
}
