import { h, useEffect, useRef, useState } from '../deps.ts'
import { activityFeed, activityResult } from './activity.ts'
import { ReadTimeout } from './read.ts'
import { MemoryIcon, type MemoryIconName } from './Icons.tsx'
import type { AutonomyActivity, AutonomyAnomaly, AutonomyRead, AutonomySnapshot } from './types.ts'

type Value = string | number | boolean | null
type Facts = Record<string, Value | ReturnType<typeof h>>

type HealthKey = 'effective' | 'isolated' | 'disputed' | 'dormant'
type CountRow = { label: string; value: number | null; path: string; key?: HealthKey; icon?: MemoryIconName }
type HealthRow = CountRow & { key: HealthKey; value: number }

const HEALTH_LABELS: Record<HealthKey, string> = {
  effective: '有效', dormant: '休眠', isolated: '隔离', disputed: '争议',
}

const REASONS: Record<string, string> = {
  unconfigured: '尚未配置记忆库', vault_missing: '记忆库不可用', scope_changed: '已切库，等新快照',
  scope_mismatch: '不属于当前库', scope_unverified: '库范围未确认', read_failed: '快照读取失败',
  invalid_snapshot: '快照格式无效', missing_snapshot: '等下次巡检生成快照', not_reported: '快照未上报',
  no_index_snapshot: '等索引快照', index_version_unverified: '索引版本未确认', invalid_count: '计数无效',
  invalid_duration: '时长无效', inventory_time_unverified: '库存时间未确认',
  inventory_metadata_unverified: '库存定义或版本未确认', incomparable_inventory: '四类不可比',
  active_count_unavailable: '未读到活跃行数', active_count_unverified: '缺少索引计数',
  unavailable: '索引不可用', incomplete: '索引不全', coverage_unknown: '索引覆盖未确认',
  verification_unknown: '索引尚未核验', verification_expired: '索引核验已过期', invalid_time: '核验时间无效',
  queue_state_unavailable: '队列状态未确认', queue_times_unavailable: '缺少队列时间',
  no_attributed_recall_window: '暂无本库召回窗口', recall_recording_disabled: '召回记录未开启',
  recall_metadata_unverified: '窗口或单位未确认', host_receipt_unavailable: '等宿主回执',
  adoption_unconfirmed: '等宿主确认是否采纳', feedback_unconfirmed: '等宿主反馈回执',
  feedback_coverage_unknown: '缺少可核验的反馈比例', feedback_coverage_unverified: '反馈比例未核验',
  source_attribution_unavailable: '缺少来源回执', no_applicable_requests: '没有适用请求',
  incomplete_recall_observation: '召回观测不完整', runtime_not_reported: '等插件上报运行状态',
  no_finished_check: '等下次巡检完成', capture_coverage_unknown: '来源覆盖未确认',
  continuous_range_unavailable: '缺少连续观测记录', committed_change_unknown: '缺少已提交的变化记录',
  cursor_gap: '活动记录断档', audit_unavailable: '未读到活动明细', invalid_audit_time: '记录时间无效',
  reason_unavailable: '事件未写入原因', no_matching_patrol: '等下次巡检', index_signals_only: '仅有索引信号',
  no_incident_history: '缺少异常历史', no_linked_receipt: '等关联处置回执',
  heartbeat_expired: '运行心跳已过期', catchup_failed: '上次补跑失败', catchup_timeout: '上次补跑超时',
  check_mode_no_patrol: '仅检查模式不运行巡检', recall_recording_check_mode: '仅检查模式不记录召回',
  inspection_model_calls_unknown: '巡检模型调用数未上报', invalid_audit_id: '审计记录编号无效',
  execution_batch_unavailable: '执行批次未写入', publication_incomplete: '巡检快照发布未完成',
  expired_snapshot: '巡检快照已过期', incomplete_snapshot: '巡检快照不完整',
}

const UNREPORTED = `未知（${REASONS.not_reported}）`
const READ_FAILED = `未知（${REASONS.read_failed}）`
const HEARTBEAT_EXPIRED = '未知（运行心跳已过期）'

function withReason(data: AutonomySnapshot, path: string, label = '未知', fallback = label.endsWith('未知') ? REASONS.not_reported : '') {
  const code = data.unknown?.[path] ?? data.unknown?.[path.split('.')[0]]
  const reason = !code ? fallback : Object.hasOwn(REASONS, code) ? REASONS[code] : '暂无可核验记录'
  return reason ? `${label}（${reason}）` : label
}

const RECORDING_OFF = new Set(['recall_recording_check_mode', 'recall_recording_disabled'])
const IMPACT_LABELS: Record<string, string> = {
  incomplete_retrieval: '检索结果不完整',
  stale_retrieval: '检索结果可能过期',
  full_text_unavailable: '全文检索不可用',
}
const SCOPE_LABELS: Record<string, string> = {
  index: '索引与检索', embeddings: '向量检索', canonical: '正文质量', inbox: '待处理提交',
  conflicts: '争议处理', drift: '事实核验', sync: '同步冲突', classification: '事实分类',
  'index-scope': '索引范围', orphans: '索引保留',
}
const CATCHUP_JOB_LABELS: Record<string, string> = {
  retry: '重试', promote: '晋升', forget: '遗忘', adjudicate: '裁决', doctor: '巡检',
  vectors: '向量', drift: '漂移核验', backfill: '回填',
}
const CATCHUP_STATUS_LABELS: Record<string, string> = {
  ran: '已运行', partial: '部分完成', skipped: '已跳过', frozen: '已冻结', failed: '失败',
  ready: '就绪', ok: '正常', nothing_due: '无到期任务', deferred: '已推迟',
}

function impactLabel(value: string | null): string | null {
  return value === null ? null : IMPACT_LABELS[value] ?? value
}

const RUNTIME_REASONS = new Set(['heartbeat_expired', 'catchup_failed', 'catchup_timeout'])

function runtimeReason(value: string): string {
  return RUNTIME_REASONS.has(value) ? REASONS[value] : value
}

function catchupDetailLabel(detail: string): string {
  return detail.trim()
    .replace(/^read-only check:\s*/i, '只读检查：')
    .replace(/\b(promote|forget|retry|adjudicate|doctor|vectors|drift|backfill)\s+(ran|partial|skipped|frozen|failed|ready|ok|nothing_due|deferred)\b/g,
      (_, job: string, status: string) => `${CATCHUP_JOB_LABELS[job] ?? job}${CATCHUP_STATUS_LABELS[status] ?? status}`)
    .replace(/\bpromote due\b/g, '晋升到期')
    .replace(/\bforget due\b/g, '遗忘到期')
    .replace(/\bnothing due\b/g, '无到期任务')
}

function idleReading(read: AutonomyRead): boolean {
  return read.source === 'live' && !read.stale
    && (read.data.system.state === 'idle' || read.data.system.state === 'ready')
}

function idleExplanation(data: AutonomySnapshot): string {
  const { nextDueAt } = data.system
  // Keep the date/time together in plain-text sentences so a narrow panel
  // cannot wrap "12-31 13:47" after the hyphen.
  const due = clock(nextDueAt, true)?.replace(/-/g, '\u2011').replace(' ', '\u00a0')
  if (due) return `当前无进行中任务；下次到期 ${due}`
  return withReason(data, 'system.reason', '原因未知')
}

function display(value: Value): string {
  if (value === null) return UNREPORTED
  if (typeof value === 'boolean') return value ? '是' : '否'
  return String(value)
}

function stateLabel(data: AutonomySnapshot): string {
  const { state } = data.system
  switch (state) {
    case 'idle': return '空闲'
    case 'ready': return '就绪'
    case 'running': return '运行中'
    case 'stale': return `上次已知／当前${HEARTBEAT_EXPIRED}`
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
    default: return state ?? withReason(data, 'system.state')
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

function timestamp(value: string | null | undefined, missing = UNREPORTED) {
  if (value == null) return missing
  const label = clock(value, true)
  return label ? h('time', { dateTime: value, title: value }, label) : '未知（时间无效）'
}

export function syncLabel(read: AutonomyRead): string {
  const generated = clock(read.data.generatedAt)
  if (generated) return `上次同步 ${generated}`
  const received = clock(read.receivedAt)
  return received ? `${received} 读到` : withReason(read.data, 'generatedAt', '同步时间未知', read.error ? REASONS.read_failed : '尚未读到快照')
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
  if (value === total) return '100%'
  if (value === 0) return '0%'
  const pct = (value / total) * 100
  // Keep whole percentages for ordinary shares, but never round a non-zero
  // remainder to 0% or a non-total share to 100%.
  if (pct > 99) return `${Math.min(99.9, Math.round(pct * 10) / 10)}%`
  if (pct < 1) return pct < 0.1 ? '<0.1%' : `${Math.round(pct * 10) / 10}%`
  return `${Math.round(pct)}%`
}

function oldestBacklog(data: AutonomySnapshot): string {
  const { backlogState, oldestBacklogHours: value } = data.health
  if (backlogState === 'empty') return '无积压'
  if (value === null) {
    const path = data.unknown?.['health.backlogState'] ? 'health.backlogState'
      : data.unknown?.['health.oldestBacklogHours'] ? 'health.oldestBacklogHours' : 'health.backlogState'
    return withReason(data, path)
  }
  return value > 0 && value < 0.01 ? '不足 0.01 小时' : `${Number(value.toFixed(2))} 小时`
}

function distributionTrack(value: number, max: number) {
  return h('span', { className: 'dsh-memory-distribution-track', 'aria-hidden': 'true' },
    value > 0 ? h('i', {
      className: 'dsh-memory-distribution-fill', style: { width: `${(value / max) * 100}%` },
    }) : null,
  )
}

function independentCounts(data: AutonomySnapshot, rows: CountRow[], label: string, unit: string, missingLabel = '未知') {
  const values = rows.flatMap(row => row.value === null ? [] : [row.value])
  if (!values.length) {
    const missing = new Map<string, string[]>()
    for (const row of rows) {
      const reason = withReason(data, row.path, missingLabel)
      missing.set(reason, [...(missing.get(reason) ?? []), row.label])
    }
    return h('p', { className: 'dsh-memory-chart-note' },
      [...missing].map(([reason, labels]) => `${labels.join('、')}：${reason}`).join('；'))
  }
  const max = Math.max(0, ...values)
  const single = values.length === 1 && max > 0
  const step = 10 ** (String(max).length - 1)
  const scale = single ? (Math.floor(max / step) + 1) * step : max
  return h('div', { className: 'dsh-memory-distribution dsh-memory-independent-counts', role: 'list', 'aria-label': label },
    ...rows.map(row => h('div', {
      key: row.path, className: 'dsh-memory-distribution-row', role: 'listitem', 'data-category': row.key,
    },
      h('span', { className: 'dsh-memory-legend-label' }, row.icon ? h(MemoryIcon, { name: row.icon }) : null, row.label),
      row.value === null ? null : distributionTrack(row.value, scale),
      h('span', { className: 'dsh-memory-distribution-value', 'data-unknown': row.value === null },
        row.value === null ? withReason(data, row.path, missingLabel) : `${row.value} ${unit}`),
      single && row.value !== null ? h('span', { className: 'dsh-memory-count-scale' }, `刻度 0–${scale} ${unit}`) : null,
    )),
  )
}

function healthDistribution(health: AutonomySnapshot['health']) {
  const rows = (Object.keys(HEALTH_LABELS) as HealthKey[]).map(key => ({
    key, label: HEALTH_LABELS[key], path: key === 'effective' ? 'health.effectiveFacts' : `health.${key}`,
    value: key === 'effective' ? health.effectiveFacts ?? null : health[key],
  }))
  const known = rows.filter((row): row is HealthRow => row.value !== null)
  const comparable = health.metadataVerified !== false && health.inventory && health.comparable === true && known.length === rows.length
  const sum = comparable ? known.reduce((total, row) => total + row.value, 0) : null
  return { rows, known, total: Number.isSafeInteger(sum) ? sum : null }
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

function healthBlock(data: AutonomySnapshot, stale: boolean) {
  const { health } = data
  const { rows, known, total } = healthDistribution(health)
  const composition = total !== null && total > 0
  return h('section', { className: 'dsh-memory-longterm-block dsh-memory-health', 'aria-label': '库健康' },
    h('div', { className: 'dsh-memory-longterm-head' },
      h('h4', null, '库健康'),
      h('p', { className: 'dsh-memory-backlog' },
        h('span', null, stale ? '上次快照' : '当前快照'),
        h('span', null, '最老积压：' + oldestBacklog(data)),
      ),
    ),
    health.metadataVerified === false ? h('p', { className: 'dsh-memory-chart-note' },
      withReason(data, 'health.inventory', '库存口径未核验')) : null,
    composition ? healthComposition(known, total, health.effectiveFacts!)
      : independentCounts(data, rows, '库存独立计数', '条'),
    !composition && known.length > 0 ? h('p', { className: 'dsh-memory-chart-note' },
      total === 0 ? '四类存量均为 0，暂无可比较的记忆。'
      : known.length === rows.length ? withReason(data, 'health.comparable', '各类独立计数，不合计、不计算占比')
      : withReason(data, 'health.inventory', '部分分类计数未知') + '，无法计算有效占比。') : null,
    !composition ? independentCounts(data, [
      { label: '索引活跃行', value: health.effective, path: 'health.effective' },
    ], '索引活跃行独立计数', '行') : null,
    !composition && health.effective !== null && data.unknown?.['health.effectiveVerification']
      ? h('p', { className: 'dsh-memory-chart-note' }, withReason(data, 'health.effectiveVerification', '活跃行未核验')) : null,
    health.inventory && health.metadataVerified !== false ? h('p', { className: 'dsh-memory-chart-note' }, '同一事实只计一次，依次计入隔离、争议、休眠或有效。') : null,
    health.inventory?.queues ? h('p', { className: 'dsh-memory-chart-note' }, '积压范围：失败任务队列与提炼队列。') : null,
  )
}

function recallScope(data: AutonomySnapshot) {
  const { window, metadataVerified, reportedPartial } = data.recall
  const partial = window?.coverage === 'partial' || reportedPartial
  if (!window || metadataVerified === false) {
    return withReason(data, 'recall.window', `${partial ? '上报为部分窗 · ' : ''}仅统计已记录请求 · 口径未核验`)
  }
  return partial ? '部分窗 · 仅统计已记录请求，覆盖不完整' : '完整覆盖 · 仅统计已记录请求，按发起请求去重'
}

function feedbackMetric(data: AutonomySnapshot) {
  const { window, metadataVerified, injected, feedbackRequests, feedbackCoverage } = data.recall
  const complete = metadataVerified !== false && window?.coverage === 'complete'
  if (complete && injected === 0) return { share: null, label: '不适用（注入为 0）' }
  if (complete && injected !== null && injected > 0 && feedbackRequests != null && feedbackRequests > 0
    && feedbackRequests <= injected && feedbackCoverage !== null && feedbackCoverage > 0 && feedbackCoverage <= 1) {
    return { share: feedbackCoverage, label: percentage(feedbackCoverage, 1) }
  }
  const label = injected === null ? withReason(data, 'recall.injected', '未提供', '缺少注入数')
    : window?.coverage === 'partial' ? '未提供（部分窗）'
    : feedbackRequests == null ? withReason(data, 'recall.feedbackRequests', '未提供', '需明确反馈回执')
    : feedbackRequests === 0 ? withReason(data, 'recall.feedbackCoverage', '未提供', '明确反馈为 0，未核验比例')
    : withReason(data, 'recall.feedbackCoverage', '未提供', '缺少已核验比例')
  return { share: null, label }
}

function recallRows(recall: AutonomySnapshot['recall'], share: number | null) {
  const rows: CountRow[] = [
    { label: '发起', value: recall.initiated, path: 'recall.initiated', icon: 'forward' },
    { label: '注入', value: recall.injected, path: 'recall.injected', icon: 'library' },
    { label: '采纳', value: recall.adopted, path: 'recall.adopted', icon: 'check' },
  ]
  if (share === null) {
    rows.push({ label: '明确反馈', value: recall.feedbackRequests ?? null, path: 'recall.feedbackRequests', icon: 'activity' })
  }
  if (typeof recall.degraded === 'number') {
    rows.push({ label: '降级', value: recall.degraded, path: 'recall.degraded', icon: 'runtime' })
  }
  return rows
}

function recallBlock(data: AutonomySnapshot) {
  const { recall } = data
  const code = data.unknown?.recall ?? ''
  const recordingOff = RECORDING_OFF.has(code)
    && [recall.initiated, recall.injected, recall.adopted, recall.feedbackRequests, recall.degraded]
      .every(value => value === null)
  if (recordingOff) {
    return h('section', { className: 'dsh-memory-longterm-block dsh-memory-recall', 'aria-label': '召回质量' },
      h('div', { className: 'dsh-memory-longterm-head' }, h('h4', null, '召回质量')),
      h('p', { className: 'dsh-memory-chart-note' },
        code === 'recall_recording_check_mode'
          ? '仅检查模式不采集召回回执，暂不计算反馈覆盖率、采纳与来源贡献。'
          : '召回记录未开启，暂不计算反馈覆盖率、采纳与来源贡献。'),
    )
  }
  const { degraded, window } = recall
  const { share, label } = feedbackMetric(data)
  const rows = recallRows(recall, share)
  const receiptMissing = recall.injected === null && recall.adopted === null
    && recall.feedbackRequests === null && recall.feedbackCoverage === null
  const visibleRows = receiptMissing ? rows.filter(row => row.value !== null) : rows
  const status = degraded === null ? withReason(data, 'recall.degraded', '降级情况未提供')
    : typeof degraded === 'number' ? null : degraded ? '已降级'
    : window?.coverage === 'complete' ? '未见降级信号' : '已记录请求中未见降级信号'
  return h('section', { className: 'dsh-memory-longterm-block dsh-memory-recall', 'aria-label': '召回质量' },
    h('div', { className: 'dsh-memory-longterm-head' },
      h('h4', null, '召回质量'),
      h('p', { className: 'dsh-memory-chart-conclusion' },
        `反馈覆盖率${share === null ? '' : '为'}${label}${status ? `，${status}` : ''}。`),
    ),
    h('p', { className: 'dsh-memory-chart-note' }, recallScope(data)),
    visibleRows.length ? independentCounts(data, visibleRows, '召回质量独立计数', '次', '未提供') : null,
    receiptMissing ? h('p', { className: 'dsh-memory-chart-note' },
      '宿主未回执注入、采纳与明确反馈，暂不能核验反馈覆盖率；当前仅确认发起次数。')
      : rows.some(row => row.value !== null) ? h('p', { className: 'dsh-memory-chart-note' },
        '发起、注入、采纳三项独立统计，不解释为转化漏斗。采纳只计宿主明确确认的请求。',
        share !== null ? `其中 ${recall.feedbackRequests} 次注入有明确反馈，包含明确未采纳。` : null,
      ) : null,
    window ? h('p', { className: 'dsh-memory-chart-note dsh-memory-recall-window' },
      h('span', null, timestamp(window.from), ' 至 ', timestamp(window.to), '（不含结束时刻）'),
      h('span', null, '回执截至 ', timestamp(window.asOf)),
    ) : null,
  )
}

function pageState(message: string) {
  return h('p', { className: 'dsh-memory-page-state' }, message)
}

function coldSnapshot(read: AutonomyRead, subject: string) {
  if (!read.error && read.phase !== 'error') return pageState(`正在读取${subject}…`)
  let reason: string
  switch (read.error?.code) {
    case 'autonomy-network': reason = '网络连接失败'; break
    case 'autonomy-timeout': reason = '读取超时'; break
    case 'autonomy-http': reason = '服务响应异常'; break
    case 'autonomy-invalid': reason = '快照格式无效'; break
    case 'autonomy-unavailable': reason = '快照暂不可用，原因未知（服务未说明）'; break
    default: reason = '原因未知（快照读取失败）'
  }
  return pageState(`${subject}暂不可读：${reason}，将自动重试。`)
}

export function LibraryPage({ read }: { read: AutonomyRead }) {
  if (read.source === 'mock') return coldSnapshot(read, '库快照')
  const { bySource, metadataVerified } = read.data.recall
  const sources = bySource?.length ? bySource : null
  const recallCode = read.data.unknown?.recall ?? ''
  const recordingOff = RECORDING_OFF.has(recallCode)
    && [read.data.recall.initiated, read.data.recall.injected, read.data.recall.adopted,
      read.data.recall.feedbackRequests, read.data.recall.degraded].every(value => value === null)
  return h('div', { className: 'dsh-memory-library-page' },
    read.stale ? pageState(`读取失败，以下为上次快照，数据可能已过期。${syncLabel(read)}`) : null,
    healthBlock(read.data, read.stale),
    recallBlock(read.data),
    h('section', { className: 'dsh-memory-longterm-block dsh-memory-sources', 'aria-label': '来源贡献' },
      h('div', { className: 'dsh-memory-longterm-head' },
        h('h4', null, h(MemoryIcon, { name: 'library', size: 17 }), '来源贡献'),
        sources || recordingOff ? null : h('span', { className: 'dsh-memory-sources-unavailable' }, '暂不可读'),
      ),
      sources ? facts(Object.fromEntries(sources.map(({ category, injected }) => [
        category === 'canonical' ? '规范记忆注入' : '知识库注入', injected,
      ]))) : null,
      h('p', { className: 'dsh-memory-chart-note' }, sources
        ? `${metadataVerified === false ? '口径未核验。' : ''}仅列有来源回执的注入请求。按来源内去重，多来源不可相加。`
        : recordingOff
          ? (recallCode === 'recall_recording_check_mode'
            ? '仅检查模式不采集召回来源回执。'
            : '召回记录未开启，暂无来源回执。')
          : withReason(read.data, 'recall.bySource', '快照未提供分来源统计')),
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
  return read.stale ? '最近变化未知（活动同步中断）'
    : feed.missingChanges ? '最近变化明细暂不可读'
    : feed.completeDay ? '近 24 小时没有记录到变化'
    : feed.observedSince !== null ? `仅从 ${clock(feed.observedSince)} 开始观测，未记录变化`
    : withReason(read.data, 'activityCoveredSince', '当前范围未记录变化，仅限本页，近 24 小时覆盖未知', REASONS.continuous_range_unavailable)
}

function quietActivity(read: AutonomyRead, feed: ReturnType<typeof activityFeed>) {
  const { lastCheckAt, lastCheckResult } = read.data.system
  const last = feed.lastChangeAt === null ? null : new Date(feed.lastChangeAt)
  const date = last ? `${last.getFullYear()}-${pad(last.getMonth() + 1)}-${pad(last.getDate())}` : withReason(read.data, 'lastChangeAt')
  const check = clock(lastCheckAt)
  return h('div', { className: 'dsh-memory-quiet' },
    h('strong', null, quietActivitySummary(read, feed)),
    h('span', null, `${read.stale ? '上次快照 · ' : ''}最后一次变化：${date}`),
    h('span', null, `最近检查${check ? `（${check}）` : ''}：${lastCheckResult ?? withReason(read.data, 'system.lastCheckResult', '结论未知')}`),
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
    default: return kind ?? `类型${UNREPORTED}`
  }
}

function batchCount(count: number | null) {
  const label = count !== null && count > 1 ? `同批 ${count} 项` : null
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

function activityEventList(data: AutonomySnapshot, groups: ReturnType<typeof activityFeed>['groups'], fullPage: boolean, decisions = false) {
  return h('ol', { className: 'dsh-memory-events', 'data-expanded': fullPage },
    ...groups.map(({ key, latest, rows, count, adjudicationCount }) => h('li', { key },
      h('span', { className: 'dsh-memory-event-time', title: latest.at ?? undefined },
        clock(latest.at) ?? withReason(data, 'activity[].at', '时间未知')),
      h('span', { className: 'dsh-memory-event-meta' },
        activityChip(latest),
        batchCount(decisions ? adjudicationCount : count),
      ),
      h('div', { className: 'dsh-memory-event-body' },
        fullPage ? activityOutcome(rows) : h('strong', null, activityResult(rows)),
      ),
      latest.reason ? h(ActivityReason, { reason: latest.reason })
        : h('span', { className: 'dsh-memory-event-reason' }, latest.reasonState === 'withheld'
          ? '原因未展示（已隐藏敏感内容）'
          : withReason(data, 'activity[].reason', '未记录原因')),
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
      feed.coveredSince ? h('span', null, '活动覆盖起点 ', timestamp(feed.coveredSince), '，')
        : withReason(read.data, 'activityCoveredSince', '活动覆盖起点未知'),
      feed.coveredSince ? h('span', null, '截至 ', timestamp(read.data.generatedAt, withReason(read.data, 'generatedAt'))) : null,
      feed.lastChangeAt === null ? h('span', null, withReason(read.data, 'lastChangeAt', '最后变化未知'))
        : h('span', null, '最后变化时间 ', timestamp(read.data.lastChangeAt)),
    ) : null,
    read.data.activity === null ? h('div', { className: 'dsh-memory-quiet' },
      h('strong', null, withReason(read.data, 'activity', feed.lastChangeAt === null
        ? '活动记录暂不可读，最近变化未知'
        : `活动记录暂不可读，最后一次变化：${clock(feed.lastChangeAt)}`)),
    ) : !visible.length ? quietActivity(read, feed) :
      activityEventList(read.data, visible, false),
  )
}

function isAdjudication(entry: AutonomyActivity): boolean {
  return entry.kind === 'adjudication' || entry.kind === 'decide'
}

function emptyActivitySection(read: AutonomyRead, feed: ReturnType<typeof activityFeed>, kind: '活动' | '裁决') {
  if (feed.pageGroupCount === null) {
    return h('div', { className: 'dsh-memory-quiet' },
      h('strong', null, withReason(read.data, 'activity', kind === '裁决' ? '裁决记录未知' : '活动记录暂不可读')),
      h('span', null, kind === '裁决' ? '活动明细不可读，无法判断是否有裁决。' : '无法判断本页是否有活动。'),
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
    kind === '裁决' && feed.groups.some(({ adjudicationCount }) => adjudicationCount === null)
      ? h('p', { className: 'dsh-memory-note' }, '当前页组内计数未核验，暂不显示批次项数。') : null,
    feed.groups.length ? activityEventList(read.data, feed.groups, true, kind === '裁决') : emptyActivitySection(read, feed, kind),
  )
}

type ActivityLoader = (cursor?: string, signal?: AbortSignal) => Promise<AutonomySnapshot>
type ActivityWindow = {
  boundary: string
  head?: AutonomySnapshot
  events?: AutonomyActivity[]
  page?: AutonomySnapshot['activityPage']
  request?: AbortController
  error?: string
  changed?: boolean
}

function ActivityView({ read, loading, error, changed, loadOlder }: {
  read: AutonomyRead
  loading?: boolean
  error?: string
  changed?: boolean
  loadOlder?: () => void
}) {
  const { activity, activityPage } = read.data
  const gap = activityPage?.gap
  const cursor = gap ? null : activityPage?.nextCursor
  const warnings: string[] = []
  if (read.stale) warnings.push(`读取失败，以下为上次快照，数据可能已过期。${syncLabel(read)}`)
  if (changed) warnings.push('首屏或范围已变化，旧页已失效，请按需重新加载。')
  if (gap) warnings.push('活动记录存在断档')
  if (activityPage?.truncated) warnings.push('历史记录已截断')
  if (read.data.unknown?.['activity[].batchId'] === 'execution_batch_unavailable') {
    warnings.push('部分历史记录缺少批次关联')
  }
  return h('div', { className: 'dsh-memory-activity-page' },
    warnings.length || cursor ? h('p', {
      className: 'dsh-memory-activity-notices', 'data-warning': warnings.length > 0,
    },
      ...warnings.map(label => h('span', { key: label }, label)),
      cursor ? h('span', { className: 'dsh-memory-note' }, '还有下一页') : null,
    ) : null,
    loadOlder && (gap || cursor) ? h('button', {
      type: 'button', className: 'dsh-memory-page-link dsh-memory-load-older',
      disabled: loading, onClick: loadOlder,
    }, loading ? '加载中…' : gap ? '重新同步' : '加载下一页') : null,
    error ? h('p', { className: 'dsh-memory-load-error', role: 'alert' }, error) : null,
    activitySection(read, '活动'),
    activitySection({ ...read, data: { ...read.data, activity: activity?.filter(isAdjudication) ?? null } }, '裁决'),
  )
}

function activityBoundary({ scopeId, activityPage, activity }: AutonomySnapshot) {
  return JSON.stringify([scopeId, activityPage?.nextCursor, activityPage?.resumeCursor, activityPage?.restartCursor,
    activityPage?.gap, activityPage?.truncated, activity?.map(row => [row.scopeId, row.eventId, row.id, row.at])])
}

function ActivityPager({ read, onLoadOlder }: { read: AutonomyRead; onLoadOlder: ActivityLoader }) {
  const boundary = activityBoundary(read.data)
  const [saved, setWindow] = useState<ActivityWindow>({ boundary })
  const current: ActivityWindow = saved.boundary === boundary ? saved : {
    boundary, changed: Boolean(saved.events || saved.head || saved.page || saved.request || saved.error),
  }
  if (current !== saved) setWindow(current)
  useEffect(() => () => current.request?.abort(), [current.request])
  const head = current.head ?? read.data
  const page = current.page ?? head.activityPage
  const activity = head.activity && current.events ? [...head.activity, ...current.events] : head.activity
  const view = { ...read, data: { ...head, activity, activityPage: page } }
  async function load(): Promise<void> {
    const resync = page?.gap === true
    if (current.request || (!resync && !page?.nextCursor)) return
    const pending = { ...current, request: new AbortController(), error: undefined }
    setWindow(pending)
    function finish(result: ActivityWindow) {
      if (pending.request.signal.aborted) return
      setWindow(active => active === pending ? result : active)
    }
    try {
      const cursor = resync ? page.restartCursor : page?.nextCursor
      const next = await onLoadOlder(cursor ?? undefined, pending.request.signal)
      if ((next.scopeId ?? null) !== (head.scopeId ?? null)) {
        finish({ boundary, changed: true })
        return
      }
      const incoming = next.activityPage
      const flags = [page?.truncated, incoming?.truncated]
      const truncated = flags.includes(true) ? true : flags.every(flag => flag === false) ? false : null
      if (incoming?.gap) {
        finish({ ...current, page: { ...incoming, complete: false, nextCursor: null, truncated } })
      } else if (next.activity === null) {
        finish({ ...current, error: '活动记录暂不可读，请重试。' })
      } else {
        const merged = { ...incoming, nextCursor: incoming?.nextCursor ?? null, gap: false, truncated,
          complete: resync && truncated === false && incoming?.complete === true }
        finish(resync ? { boundary, head: next, page: merged }
          : { boundary, head: current.head, events: [...(current.events ?? []), ...next.activity], page: merged })
      }
    } catch (failure) {
      const action = resync ? '重新同步' : '加载下一页'
      finish({ ...current, error: `${action}${failure instanceof ReadTimeout ? '超时' : '失败'}，请重试。` })
    }
  }
  return h(ActivityView, {
    read: view, loading: Boolean(current.request), error: current.error, changed: current.changed,
    loadOlder: () => { void load() },
  })
}

export function ActivityPage({ read, onLoadOlder }: {
  read: AutonomyRead
  onLoadOlder?: ActivityLoader
}) {
  if (read.source === 'mock') return coldSnapshot(read, '活动记录')
  if (!onLoadOlder) return ActivityView({ read })
  return h(ActivityPager, { read, onLoadOlder })
}

function verdictChip(verdict: string | null, fallback: string) {
  const verified = verdict === '已修复，复查通过'
  const className = verified ? 'dsh-memory-chip dsh-memory-chip-brand'
    : verdict === '处置失败' ? 'dsh-memory-chip dsh-memory-chip-error'
    : ['保留原状', '受限', '待核', '已冻结', '尚未恢复', '等待复查'].includes(verdict ?? '')
      ? 'dsh-memory-chip dsh-memory-chip-warning' : 'dsh-memory-chip'
  return h('span', { className },
    verified ? h(MemoryIcon, { name: 'check', size: 14 }) : null,
    verdict ?? fallback,
  )
}

function anomalyList(data: AutonomySnapshot, anomalies: AutonomyAnomaly[]) {
  return h('ul', { className: 'dsh-memory-anomalies' },
    ...anomalies.map((entry, index) => h('li', { key: entry.incidentId ?? `${index}:${entry.code ?? ''}` },
      h('strong', null, '异常码：' + (entry.code ?? withReason(data, 'anomalies[].code'))),
      facts({
        影响: impactLabel(entry.impact) ?? withReason(data, 'anomalies[].impact'), 开始时间: timestamp(entry.since, withReason(data, 'anomalies[].since')),
        自动处置: entry.action ?? withReason(data, 'anomalies[].action', '未记录处置'),
        复查结论: verdictChip(entry.verdict, withReason(data, 'anomalies[].verdict')),
        检查范围: entry.scope ? SCOPE_LABELS[entry.scope] ?? entry.scope : withReason(data, 'anomalies'),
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
  const noPatrol = read.data.unknown?.anomalies === 'check_mode_no_patrol'
  return h('section', { className: 'dsh-memory-recovery', 'aria-label': '异常与自愈' },
    first ? h('details', null,
      h('summary', { className: 'dsh-memory-disclosure' },
        h('span', { className: 'dsh-memory-disclosure-copy' },
          h('strong', null, h(MemoryIcon, { name: 'repair' }), '异常与自愈'),
          h('span', { className: 'dsh-memory-anomaly-lead' },
            (impactLabel(first.impact) ?? withReason(read.data, 'anomalies[].impact', '影响未知')) + ' · ',
            verdictChip(first.verdict, since ? `始于 ${since}` : withReason(read.data, 'anomalies[].verdict', '复查结论未知')),
          ),
        ),
        h(MemoryIcon, { name: 'chevron' }),
      ),
      anomalyList(read.data, anomalies),
    ) : h('div', { className: 'dsh-memory-quiet' },
      h('h4', null, '异常与自愈'),
      anomalies === null
        ? h('span', null, noPatrol
          ? '仅检查模式不运行巡检，暂无异常与自愈记录。'
          : withReason(read.data, 'anomalies', '异常记录暂不可读，无法判断是否发生异常或自愈'))
        : h('span', null, `${scope}未记录异常，暂无自愈过程可展示。`),
      sameCheck ? h('span', null, `上次检查（${clock(system.lastCheckAt) ?? withReason(read.data, 'system.lastCheckAt', '时间未知')}）：${system.lastCheckResult ?? withReason(read.data, 'system.lastCheckResult', '结论未知')}`) : null,
      sameCheck ? h('span', null, '运行原因：' + (system.reason !== null ? runtimeReason(system.reason)
        : idleReading(read) ? idleExplanation(read.data) : withReason(read.data, 'system.reason'))) : null,
    ),
  )
}

function runtimeGroup(title: string, values: Facts) {
  return h('section', { className: 'dsh-memory-runtime-group' },
    h('h5', null, title), facts(values),
  )
}

function coverageSummary(evidence: AutonomySnapshot['system']['coverageEvidence']) {
  if (!evidence) return UNREPORTED
  const status = evidence.complete === null ? '完整性未记录' : evidence.complete ? '完整' : '部分'
  const range = evidence.from && evidence.to
    ? `${clock(evidence.from, true) ?? '时间无效'} 至 ${clock(evidence.to, true) ?? '时间无效'}`
    : '来源范围未记录'
  const progress = evidence.closed != null && evidence.expected != null
    ? `已闭环 ${evidence.closed}/${evidence.expected} 个来源版本`
    : '来源版本闭环数未记录'
  const unresolved = evidence.unresolvedCount == null ? '未解决原因未记录' : `未解决原因 ${evidence.unresolvedCount} 项`
  return `${range} · ${status} · ${progress} · ${unresolved} · 观测时间 ${clock(evidence.observedAt, true) ?? '时间未记录'}`
}

function attemptSummary(activity: AutonomyActivity[] | null) {
  if (!activity) return UNREPORTED
  const times = activity.flatMap(row => row.attemptTimes ?? []).map(time => Date.parse(time)).filter(Number.isFinite)
  if (!times.length) return '本页无失败尝试记录'
  times.sort((first, second) => first - second)
  const start = clock(times[0], true)
  return `已上报 ${times.length} 次 · ${start}` + (times.length > 1 ? ` 至 ${clock(times[times.length - 1], true)}` : '')
}

export function RuntimePage({ read }: { read: AutonomyRead }) {
  if (read.source === 'mock') return coldSnapshot(read, '运行快照')
  const { generatedAt, batchId, lastChangeAt, system } = read.data
  const feed = activityFeed(read)
  const expired = read.stale ? READ_FAILED : system.state === 'stale' ? HEARTBEAT_EXPIRED : null
  const coverage = system.coverage ?? '仅覆盖已接入来源／全局覆盖未知'
  const plugin = system.runtimeSource === 'plugin'
  const idle = idleReading(read)
  const currentAction = expired ?? (system.doing !== null
    ? actionLabel(system.doing)
    : idle ? '无进行中任务（空闲）' : withReason(read.data, 'system.doing'))
  const reason = system.reason !== null ? runtimeReason(system.reason)
    : idle ? idleExplanation(read.data) : withReason(read.data, 'system.reason')
  const taskDue = expired ?? (system.taskDueAt !== null
    ? timestamp(system.taskDueAt, withReason(read.data, 'system.taskDueAt'))
    : idle && plugin ? '无待重试任务' : withReason(read.data, 'system.taskDueAt'))
  return h('div', { className: 'dsh-memory-runtime-page' },
    read.stale ? pageState(`当前运行状态${READ_FAILED}，以下为上次快照。`) : null,
    system.configuredMode === 'check'
      ? h('p', { className: 'dsh-memory-mode-note' },
        '仅检查模式：补跑只核对到期任务，不执行写入、巡检、召回记录或对账回执。')
      : null,
    recovery(read),
    h('details', { className: 'dsh-memory-evidence', open: true },
      h('summary', { className: 'dsh-memory-disclosure' },
        h('strong', null, h(MemoryIcon, { name: 'runtime' }), '运行详情'),
        h(MemoryIcon, { name: 'chevron' }),
      ),
      runtimeGroup('运行状态', {
        状态: expired ? `上次已知／当前${expired}` : stateLabel(read.data),
        模式: modeLabel(system.mode ?? withReason(read.data, 'system.mode')),
        当前动作: currentAction,
        原因: reason,
        开始时间: timestamp(system.startedAt, withReason(read.data, 'system.startedAt')),
        结束时间: timestamp(system.finishedAt, withReason(read.data, 'system.finishedAt')),
        ...(system.configuredMode ? { 配置模式: modeLabel(system.configuredMode) } : {}),
        ...(plugin ? { 运行来源: '插件进程', 上次心跳: timestamp(system.heartbeatAt, withReason(read.data, 'system.heartbeatAt')) } : {}),
      }),
      runtimeGroup('检查与调度', {
        上次检查: timestamp(system.lastCheckAt, withReason(read.data, 'system.lastCheckAt')),
        检查结论: system.lastCheckResult ?? withReason(read.data, 'system.lastCheckResult'),
        检查模型调用次数: system.inspectionModelCalls ?? withReason(read.data, 'system.inspectionModelCalls'),
        ...(system.catchupDetail ? { 补跑明细: catchupDetailLabel(system.catchupDetail) } : {}),
        下次到期: expired ?? timestamp(system.nextDueAt, withReason(read.data, 'system.nextDueAt')),
        ...(plugin ? { 重试任务最早到期: taskDue } : {}),
      }),
      runtimeGroup('观测范围', {
        对账覆盖: read.stale ? `全局覆盖${READ_FAILED}` : typeof coverage === 'string' && coverage.endsWith('未知')
          ? withReason(read.data, 'system.coverage', coverage, REASONS.capture_coverage_unknown) : coverage,
        活动覆盖起点: timestamp(feed.coveredSince, withReason(read.data, 'activityCoveredSince')),
        最后变化时间: feed.lastChangeAt === null ? withReason(read.data, 'lastChangeAt') : timestamp(lastChangeAt),
        覆盖证据: coverageSummary(system.coverageEvidence),
        本页尝试时间: attemptSummary(read.data.activity),
      }),
      h('footer', { className: 'dsh-memory-note' },
        h('div', null, '快照生成：', timestamp(generatedAt, withReason(read.data, 'generatedAt'))),
        h('div', null, '上次读到：' + (clock(read.receivedAt, true) ?? (read.receivedAt === null ? '未知（尚未读到快照）' : '未知（时间无效）'))),
        h('div', null, '批次：' + (batchId ?? withReason(read.data, 'batchId'))),
      ),
    ),
  )
}

function effectiveDial(read: AutonomyRead) {
  const { health } = read.data
  const { total, known, rows } = healthDistribution(health)
  if (read.source !== 'live' || total === null || total === 0) {
    const limit = read.source !== 'live' ? READ_FAILED
      : health.metadataVerified === false ? withReason(read.data, 'health.inventory', '未知', '口径未核验')
      : known.length < rows.length ? '未知（分类计数不全）' : withReason(read.data, 'health.comparable', '未知', '暂不可比')
    return h('div', { className: 'dsh-memory-share-note' },
      h('span', null, '有效记忆占比'),
      h('strong', null, total === 0 ? '不适用' : limit),
      total === 0 ? h('span', null, '四类存量均为 0') : null,
    )
  }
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
  const live = read.source === 'live'
  const recordingOff = RECORDING_OFF.has(read.data.unknown?.recall ?? '')
  const { share, label } = live ? feedbackMetric(read.data) : { share: null, label: READ_FAILED }
  const counts = live && share === null && !recordingOff
    ? recallRows(read.data.recall, share).filter(row => row.value !== null) : []
  return h('div', { className: 'dsh-memory-feedback' },
    h('span', null, '反馈覆盖率'),
    share === null ? null : distributionTrack(share, 1),
    h('strong', null, label),
    live && share === null && !recordingOff ? h('div', { className: 'dsh-memory-feedback-counts' },
      ...counts.map(row => h('span', { key: row.path }, row.label, ' ', h('b', null, row.value), ' 次')),
      h('span', { className: 'dsh-memory-chart-note' }, recallScope(read.data)),
    ) : null,
  )
}

function now(read: AutonomyRead) {
  const { state, doing, reason, lastDoing } = read.data.system
  const status = read.stale ? '数据可能已过期' : stateLabel(read.data)
  const explanation = read.stale ? '读取失败，以下为上次读到的快照。'
      : reason !== null ? runtimeReason(reason)
        : idleReading(read) ? idleExplanation(read.data)
          : withReason(read.data, 'system.reason', '原因未知')
  const actionLine = h('div', { className: 'dsh-memory-now-action' },
    read.stale ? '上次状态：' + stateLabel(read.data)
      : state === 'stale' ? '上次动作：' + (lastDoing === 'catchup' ? '补跑' : actionLabel(lastDoing ?? withReason(read.data, 'system.lastDoing')))
      : doing === null ? (idleReading(read) ? '无进行中任务（空闲）' : withReason(read.data, 'system.doing', '当前动作未知')) : actionLabel(doing))
  const reasonLine = h('div', { className: 'dsh-memory-reason' }, explanation)
  return h('section', {
    className: 'dsh-memory-now', 'aria-label': '现在', 'data-stale': read.stale,
    'data-state': state ?? 'unknown',
  },
    h('h4', null,
      h('span', { className: 'dsh-memory-now-label' }, '现在'),
      h('span', { className: 'dsh-memory-now-state' }, status),
    ),
    h('div', { className: 'dsh-memory-now-detail' },
      ...(read.stale ? [reasonLine, actionLine] : [actionLine, reasonLine]),
    ),
    effectiveDial(read),
    feedbackBar(read),
    h('span', { className: 'dsh-memory-sync' }, syncLabel(read)),
  )
}

function keyConclusion(read: AutonomyRead) {
  const result = read.source === 'live' ? read.data.system.lastCheckResult : null
  const base = !result ? withReason(read.data, 'system.lastCheckResult', '上次检查结论未知') : read.stale ? `上次快照：${result}` : result
  const detail = read.source === 'live' && !read.stale && read.data.system.catchupDetail
    ? catchupDetailLabel(read.data.system.catchupDetail) : null
  const text = detail && !base.includes(detail) ? `${base}；${detail}` : base
  return h('section', { className: 'dsh-memory-conclusion', 'aria-label': '关键结论', 'data-unknown': !result },
    h('h4', null, '关键结论'),
    h('p', null, text),
  )
}

export function AutonomyOverview({
  read, onOpenActivity,
}: { read: AutonomyRead; onOpenActivity?: () => void }) {
  if (read.source === 'mock') return coldSnapshot(read, '自治快照')
  return h('div', { className: 'dsh-memory-overview' },
    now(read),
    keyConclusion(read),
    recentActivity(read),
    onOpenActivity ? h('button', {
      type: 'button', className: 'dsh-memory-page-link', onClick: onOpenActivity,
    }, '查看活动记录', h(MemoryIcon, { name: 'forward', size: 15 })) : null,
  )
}
