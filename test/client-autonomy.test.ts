import { Children, isValidElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { useState } from '../src/deps.ts'
import { activityFeed } from '../src/client/activity.ts'
import { ReadTimeout } from '../src/client/read.ts'
import { parseAutonomy } from '../src/client/autonomy.ts'
import { ActivityPage, AutonomyOverview, LibraryPage, RuntimePage, syncLabel } from '../src/client/AutonomyOverview.tsx'
import { createAutonomyMock, createPanelState, type AutonomyRead, type AutonomySnapshot } from '../src/client/types.ts'

vi.mock('../src/deps.ts', async importOriginal => ({
  ...(await importOriginal<typeof import('../src/deps.ts')>()),
  useEffect: vi.fn(),
  useRef: (current: unknown) => ({ current }),
  useState: vi.fn((initial: boolean) => [initial, vi.fn()]),
}))

const snapshot = {
  generatedAt: '2026-12-27T11:00:00Z', batchId: 'batch-a',
  activityCoveredSince: null, lastChangeAt: null,
  system: {
    mode: '自动', state: '暂缓', doing: '归档对账', reason: '来源未齐',
    lastCheckAt: '2026-12-27T10:00:00Z', lastCheckResult: '仅检查，晋升未到期',
    nextDueAt: '2026-12-28T10:00:00Z', coverage: '部分覆盖',
  },
  activity: [{
    id: 'event-a', batchId: null, at: '2026-12-27T09:00:00Z', kind: '复核', result: '已隔离', reason: '证据不足', object: '记录甲',
  }],
  anomalies: [{
    code: 'gap', impact: '归档缺口', since: '2026-12-26T10:00:00Z', action: '已自动补查', verdict: '尚未恢复',
  }],
  health: { effective: 32, isolated: 1, disputed: 0, dormant: 5, oldestBacklogHours: 1.25 },
  recall: { initiated: 17, injected: 9, adopted: 3, feedbackCoverage: 0.75, degraded: false },
} satisfies AutonomySnapshot

const unverifiedHealth = { metadataVerified: false, comparable: false, effectiveFacts: null, backlogState: 'unknown' }
const unverifiedRecall = { metadataVerified: false, feedbackRequests: null, feedbackCoverage: null, bySource: null }

function measuredHealth(overrides: Record<string, unknown> = {}, source: Record<string, unknown> = {}) {
  const inventory = { scopeId: 'a'.repeat(16), version: 'b'.repeat(64), indexVersion: 'c'.repeat(64),
    asOf: snapshot.generatedAt, identity: 'vault-fact-v1', definition: 'isolated>disputed>dormant>effective', queues: ['retry', 'digest'] }
  return parseAutonomy({ ...snapshot, health: { ...snapshot.health, effective: 51, effectiveFacts: 32, comparable: true,
    backlogState: 'pending', inventory, ...overrides }, sources: { inventoryScope: inventory.scopeId,
    inventoryVersion: inventory.version, inventoryIndexVersion: inventory.indexVersion, ...source } })
}

const recallWindow = { from: '2026-12-26T10:00:00Z', to: '2026-12-27T10:00:00Z', asOf: snapshot.generatedAt,
  unit: 'requests', scopeId: 'a'.repeat(16), indexVersion: 'b'.repeat(64), coverage: 'complete' }

function recallReport(metrics: Record<string, unknown> = {}, changes: Record<string, unknown> = {}) {
  return { ...snapshot, health: {}, sources: { recallScope: recallWindow.scopeId, recallIndexVersion: recallWindow.indexVersion },
    recall: { initiated: 4, injected: 2, ...metrics, window: { ...recallWindow, ...changes } } }
}

function chartMarks(tree: ReactNode) {
  const widths: string[] = []
  let tracks = 0
  let rings = 0
  function visit(node: ReactNode) {
    if (!isValidElement<{ children?: ReactNode; className?: string; style?: { width: string } }>(node)) return
    if (node.props.className === 'dsh-memory-distribution-fill') widths.push(node.props.style!.width)
    if (node.props.className === 'dsh-memory-distribution-track') tracks++
    if (node.props.className === 'dsh-memory-ring-track') rings++
    Children.forEach(node.props.children, visit)
  }
  visit(tree)
  return { widths, tracks, rings }
}

function library(data: AutonomySnapshot) {
  const tree = LibraryPage({ read: live(data) })
  return { tree, content: renderText([tree]), ...chartMarks(tree) }
}

describe('autonomy snapshot contract', () => {
  it('B19 labels observed requests, partial coverage and unsupported delivery without inventing a negative', () => {
    const window = { from: '2026-12-26T11:00:00Z', to: snapshot.generatedAt, asOf: snapshot.generatedAt,
      unit: 'requests', scopeId: 'a'.repeat(16), indexVersion: 'b'.repeat(64), coverage: 'partial' }
    const observed = (change = {}, scope = window.scopeId, injected: number | null = null, degraded = false) =>
      parseAutonomy({ ...snapshot, sources: { recallScope: scope, recallIndexVersion: window.indexVersion },
        recall: { initiated: 2, injected, degraded, window: { ...window, ...change } } })
    const partial = page(live(observed()), LibraryPage)
    expect(partial).toContain('仅统计已记录请求，覆盖不完整')
    expect(partial).toContain('发起 2')
    expect(partial).toContain('宿主未回执注入、采纳与明确反馈')
    expect(partial).not.toContain('注入 未知')
    expect(partial).toContain('降级情况未提供')
    expect(partial).not.toContain('未见降级信号')
    expect(page(live(observed({}, window.scopeId, 1, true)), LibraryPage)).toContain('已降级')
    const complete = page(live(observed({ coverage: 'complete' }, window.scopeId, 0)), LibraryPage)
    expect(complete).toContain('完整覆盖')
    expect(complete).toContain('未见降级信号')
    expect(complete).toContain('注入 0')
    for (const data of [observed({}, 'other'), observed({ unit: 'hits' }), observed({ from: window.to })]) {
      expect(data.recall).toMatchObject({ metadataVerified: false, reportedPartial: true, initiated: 2, degraded: null })
      expect(data.recall.window).toBeUndefined()
      expect(library(data).content).toContain('上报为部分窗 · 仅统计已记录请求 · 口径未核验')
    }
    expect(observed({}, window.scopeId, 3).recall).toMatchObject({ initiated: 2, injected: null })
  })

  it('B20 renders independent counts, late feedback and only attributed injection sources', () => {
    const window = recallWindow
    const render = (metrics = {}, changes = {}) => {
      const report = recallReport(metrics, changes)
      return library(parseAutonomy({ ...report, sources: { ...report.sources, bySource: [{ category: 'unlisted/path', injected: 99 }] } }))
    }
    const measured = { adopted: 1, feedbackRequests: 2, feedbackCoverage: 1,
      bySource: [{ category: 'canonical', injected: 2 }, { category: 'knowledge', injected: 1 }] }
    const full = render(measured)
    expect(full.widths).toEqual(['100%', '50%', '25%'])
    expectTimes(full.tree, window.from, window.to, window.asOf)
    for (const text of ['采纳 1 次', '其中 2 次注入有明确反馈', '反馈覆盖率为100%', `${timeLabel(window.from)} 至 ${timeLabel(window.to)}`,
      `回执截至 ${timeLabel(window.asOf)}`, '规范记忆注入 2', '知识库注入 1',
      '按来源内去重，多来源不可相加', '三项独立统计']) expect(full.content).toContain(text)
    expect(full.content).not.toMatch(/未提供分来源|unlisted|(?:知识库|规范记忆)采[用纳]/)
    const missing = render()
    expect(missing.content).toContain('采纳 未提供')
    expect(missing.content).toContain('明确反馈 未提供')
    expect(missing.content).toContain('未提供分来源统计')
    expect(missing.content).not.toMatch(/unlisted|采纳 0|明确反馈 0|反馈覆盖率为/)
    expect(missing.widths).toEqual(['100%', '50%'])
    const zero = render({ initiated: 0, injected: 0, adopted: 0, feedbackRequests: 0, feedbackCoverage: 0, degraded: false })
    for (const label of ['发起', '注入', '采纳', '明确反馈']) expect(zero.content).toContain(`${label} 0 次`)
    expect(zero.content).toContain('反馈覆盖率不适用（注入为 0）')
    expect(zero.content).not.toMatch(/未见降级信号|反馈覆盖率为/)
    expect(zero.tracks).toBe(4)
    expect(zero.widths).toEqual([])
    const partial = render(measured, { coverage: 'partial' })
    expect(partial.content).toContain('部分窗 · 仅统计已记录请求，覆盖不完整')
    expect(partial.content).toContain('采纳 1 次')
    expect(partial.content).toContain('明确反馈 2 次')
    expect(partial.content).not.toContain('反馈覆盖率为')
    expect(partial.widths).toEqual(['100%', '50%', '25%', '50%'])
    for (const change of [{ unit: 'hits' }, { from: window.to }, { asOf: window.from }]) {
      const invalid = render(measured, change)
      expect(invalid.content).toContain('仅统计已记录请求 · 口径未核验')
      expect(invalid.content).toContain('规范记忆注入 2')
      expect(invalid.content).toContain('口径未核验。仅列有来源回执')
      expect(invalid.content).not.toMatch(/完整覆盖|回执截至|反馈覆盖率为/)
      expectTimes(invalid.tree)
      expect(invalid.widths).toEqual(partial.widths)
    }
  })

  it('isolates only the group with a confirmed foreign scope, including its sources and derived values', () => {
    const foreign = 'd'.repeat(16)
    const inventory = measuredHealth({}, { inventoryScope: foreign })
    expect(inventory.health).toEqual({ metadataVerified: false, comparable: false, effective: null, effectiveFacts: null,
      isolated: null, disputed: null, dormant: null, oldestBacklogHours: null, backlogState: 'unknown' })
    expect(inventory.recall.initiated).toBe(snapshot.recall.initiated)
    expect(library(inventory).content).not.toMatch(/索引活跃行 51|有效 32|最老积压：1.25|有效占总存量/)

    const report = recallReport({ adopted: 1, feedbackRequests: 2, feedbackCoverage: 1, degraded: true,
      bySource: [{ category: 'canonical', injected: 1 }] }, { scopeId: foreign })
    const data = parseAutonomy({ ...report, health: snapshot.health })
    expect(data.health.effective).toBe(snapshot.health.effective)
    expect(data.recall).toEqual({ metadataVerified: false, initiated: null, injected: null, adopted: null,
      feedbackRequests: null, feedbackCoverage: null, bySource: null, degraded: null })
    expect(library(data).content).not.toMatch(/发起 4|规范记忆注入|已降级|反馈覆盖率为|回执截至/)
  })

  it('N06–N09 keeps independent counts but never combines legacy, mixed or incomplete measurements', () => {
    const legacy = fullPanel(live(parseAutonomy(snapshot)))
    expect(legacy).toContain('索引活跃行 32 行')
    expect(legacy).toContain('有效 未知')
    expect(legacy).not.toMatch(/有效占总存量|有效 32 条/)
    for (const mismatch of [{ inventoryVersion: 'e'.repeat(64) }, { inventoryIndexVersion: 'f'.repeat(64) },
      { inventoryVersion: undefined }]) {
      const data = measuredHealth({}, mismatch)
      expect(data.health).toMatchObject({ metadataVerified: false, comparable: false })
      const { content, rings } = library(data)
      for (const label of ['库存口径未核验', '索引活跃行 51 行', '有效 32 条', '最老积压：1.25 小时', '各类独立计数']) {
        expect(content).toContain(label)
      }
      expect(content).not.toMatch(/有效占总存量|其余分类共|\d+%/)
      expect(rings).toBe(0)
      expect(chartMarks(AutonomyOverview({ read: live(data) })).rings).toBe(0)
    }
    const partial = fullPanel(live(measuredHealth({ dormant: null, oldestBacklogHours: null, backlogState: 'unknown' })))
    expect(partial).toContain('隔离 1 条')
    expect(partial).toContain('争议 0 条')
    expect(partial).toContain('休眠 未知')
    expect(partial).toContain('最老积压：未知')
    expect(partial).not.toMatch(/有效占总存量|其余分类共|休眠 0 条/)
    const verified = measuredHealth()
    const complete = fullPanel(live(verified))
    expect(complete).toContain('共 38 条，有效占总存量 84%')
    expect(complete).toContain('其余分类共 6 条')
    expect(complete).not.toContain('共 57 条')
    expect(library(verified).rings).toBe(1)
    expect(chartMarks(AutonomyOverview({ read: live(verified) })).rings).toBe(1)
  })

  it('shows a verified empty inventory and empty queues without a zero-hour substitute', () => {
    const data = measuredHealth({ effective: 0, effectiveFacts: 0, isolated: 0, disputed: 0, dormant: 0,
      oldestBacklogHours: null, backlogState: 'empty' })
    const content = fullPanel(live(data))
    expect(content).toContain('四类存量均为 0')
    expect(content).toContain('最老积压：无积压')
    expect(content).not.toMatch(/0 小时|NaN|有效占总存量/)
    expect(library(data).rings).toBe(0)
    expect(chartMarks(AutonomyOverview({ read: live(data) })).rings).toBe(0)
  })

  it('requires explicit comparability and a safe total even when all four fact counts are present', () => {
    for (const data of [measuredHealth({ comparable: false }), measuredHealth({ dormant: Number.MAX_SAFE_INTEGER })]) {
      expect(data.health.metadataVerified).toBe(true)
      const result = library(data)
      expect(result.content).toContain('各类独立计数，不合计、不计算占比')
      expect(result.content).toContain('有效 32 条')
      expect(result.content).not.toMatch(/有效占总存量|其余分类共|\d+%/)
      expect(result.rings).toBe(0)
      const preview = AutonomyOverview({ read: live(data) })
      expect(chartMarks(preview).rings).toBe(0)
      expect(renderText([preview])).toContain('有效记忆占比 未知（暂不可比）')
    }
  })

  it('shows a single measured count on a labelled scale, leaving absent receipts and sources unknown', () => {
    const data = parseAutonomy({ recall: { initiated: 4 }, unknown: {
      'recall.injected': 'host_receipt_unavailable', 'recall.adopted': 'adoption_unconfirmed',
      'recall.feedbackRequests': 'feedback_unconfirmed', 'recall.bySource': 'source_attribution_unavailable',
    } })
    const result = library(data)
    expect(result.tracks).toBe(1)
    expect(result.widths).toEqual(['80%'])
    for (const label of ['发起 4 次', '刻度 0–5 次', '宿主未回执注入、采纳与明确反馈',
      '快照未提供分来源统计（缺少来源回执）']) expect(result.content).toContain(label)
    expect(result.content).not.toMatch(/注入 未知|采纳 未知|明确反馈 未知/)
    expect(result.content).not.toMatch(/注入 0|采纳 0|明确反馈 0|反馈覆盖率为|\d+%/)
    const preview = AutonomyOverview({ read: live(data) })
    expect(renderText([preview])).toContain('反馈覆盖率 未提供（等宿主回执） 发起 4 次')
    expect(chartMarks(preview).tracks).toBe(0)
    const single = library(parseAutonomy({ health: { isolated: 1 } }))
    expect(single.content).toContain('隔离 1 条 刻度 0–2 条')
    expect(single.widths).toEqual(['50%'])
    expect(single.tracks).toBe(1)
    expect(single.rings).toBe(0)
  })

  it('retains measured inventory and partial requests without sources, but never a share or verified window', () => {
    const { recall } = recallReport({ feedbackRequests: 1, feedbackCoverage: 0.5 }, { coverage: 'partial' })
    const data = parseAutonomy({ generatedAt: snapshot.generatedAt, health: measuredHealth().health, recall })
    expect(data.health).toMatchObject({ metadataVerified: false, comparable: false, effective: 51, effectiveFacts: 32 })
    expect(data.recall).toMatchObject({ metadataVerified: false, reportedPartial: true, initiated: 4, injected: 2,
      feedbackRequests: 1, feedbackCoverage: null, bySource: null })
    const result = library(data)
    expect(result.content).toContain('上报为部分窗 · 仅统计已记录请求 · 口径未核验')
    expect(result.content).toContain('明确反馈 1 次')
    expect(result.content).not.toMatch(/完整覆盖|反馈覆盖率为|有效占总存量|\d+%/)
    expect(result.rings).toBe(0)
  })

  it('shows sparse feedback only with a verified denominator, explicit receipts and a matching reported ratio', () => {
    const verified = parseAutonomy(recallReport({ feedbackRequests: 1, feedbackCoverage: 0.5 }))
    expect(library(verified).content).toContain('反馈覆盖率为50%')
    expect(chartMarks(AutonomyOverview({ read: live(verified) })).widths).toEqual(['50%'])
    for (const metrics of [{ feedbackCoverage: 0.5 }, { feedbackRequests: 1 },
      { injected: null, feedbackRequests: 1, feedbackCoverage: 0.5 }, { feedbackRequests: 1, feedbackCoverage: 1 },
      { feedbackRequests: 0, feedbackCoverage: 0 }, { feedbackRequests: 3, feedbackCoverage: 1 }]) {
      const data = parseAutonomy(recallReport(metrics))
      expect(data.recall.feedbackCoverage).toBeNull()
      expect(library(data).content).not.toMatch(/反馈覆盖率为|\d+%/)
      const preview = AutonomyOverview({ read: live(data) })
      expect(chartMarks(preview).tracks).toBe(0)
      expect(renderText([preview])).toContain('发起 4 次')
    }
  })

  it('rejects only out-of-range counts and invalid attribution, retaining independent observations', () => {
    const data = parseAutonomy(recallReport({ feedbackRequests: 1, feedbackCoverage: 0.5, adopted: 2,
      bySource: [{ category: 'canonical', injected: 3 }] }))
    expect(data.recall).toMatchObject({ initiated: 4, injected: 2, feedbackRequests: 1, feedbackCoverage: 0.5,
      adopted: null, bySource: null })
    const sparse = parseAutonomy(recallReport({ injected: null, feedbackRequests: 5, adopted: 5, degraded: 0 }))
    expect(sparse.recall).toMatchObject({ initiated: 4, injected: null, feedbackRequests: null, adopted: null, degraded: 0 })
    expect(library(sparse).content).toContain('降级 0 次')
    expect(measuredHealth({ effectiveFacts: 52 }).health).toMatchObject({ effective: 51, effectiveFacts: null,
      comparable: false, isolated: 1, disputed: 0, dormant: 5 })
  })

  it('requires an attribution bound and rejects mixed or duplicate sources in the client', () => {
    const source = { category: 'canonical', injected: 2 }
    const read = (overrides: Record<string, unknown>) => parseAutonomy(recallReport({ bySource: [source], ...overrides })).recall
    expect(read({ injected: null }).bySource).toEqual([source])
    expect(read({ injected: undefined }).bySource).toBeNull()
    expect(read({ bySource: [source, { ...source, injected: 0 }] }).bySource).toBeNull()
    expect(read({ bySource: [source, source] }).bySource).toBeNull()
    expect(read({ initiated: null, feedbackRequests: 1, feedbackCoverage: 0.5 })).toMatchObject({
      injected: 2, feedbackRequests: 1, feedbackCoverage: null, bySource: null,
    })
  })

  it('distinguishes envelope availability from business success and legacy evidence', () => {
    const partial = parseAutonomy({ ok: true, health: { effective: 0 } })
    expect(partial.ok).toBe(true)
    expect(partial.health.effective).toBe(0)
    expect(partial.health.oldestBacklogHours).toBeNull()
    expect(partial.activity).toBeNull()
    expect(partial.recall.degraded).toBeNull()
    expect(parseAutonomy(snapshot).ok).toBeUndefined()
    for (const ok of [false, null, 1, 'true']) expect(() => parseAutonomy({ ...snapshot, ok })).toThrow()
    expect(() => parseAutonomy({ ok: true })).toThrow()
    expect(() => parseAutonomy({ ok: true, activity: [false] })).toThrow()
    expect(fullPanel(live(partial))).not.toMatch(/健康良好|全部正常/)
  })

  it('keeps legacy IDs and never merges invalid identities into a reported batch', () => {
    const ids = [42, 'legacy', null, '', ' ', 1.25, false, {}, [], Number.MAX_SAFE_INTEGER + 1, -1]
    const activity = ids.map(id => ({ ...snapshot.activity[0], id, batchId: 'same' }))
    const data = parseAutonomy({ ok: true, activity })
    expect(data.activity!.map(entry => entry.id)).toEqual(['42', 'legacy', ...ids.slice(2).map(() => null)])
    const groups = activityFeed(live(data)).groups
    expect(groups).toHaveLength(ids.length)
    expect(new Set(groups.map(group => group.key)).size).toBe(groups.length)
    expect(groups.slice(2).every(group => group.rows.length === 1 && group.latest.id === null)).toBe(true)
  })

  it('keeps legacy observations, drops unsupported ratios and ignores extra metadata at each depth', () => {
    expect(parseAutonomy({
      ...snapshot, future: true,
      system: { ...snapshot.system, revision: 2 },
      activity: [{ ...snapshot.activity[0], extra: true }],
      anomalies: [{ ...snapshot.anomalies[0], extra: true }],
    })).toEqual({ ...snapshot, health: { ...snapshot.health, ...unverifiedHealth },
      recall: { ...snapshot.recall, ...unverifiedRecall } })
  })

  it('uses a fresh complete, entirely unknown fallback rather than empty feeds or zeroes', () => {
    const mock = createAutonomyMock()
    const unknown = (section: object) => Object.fromEntries(Object.keys(section).map(key => [key, null]))
    expect(mock).toEqual({
      generatedAt: null, batchId: null, activityCoveredSince: null, lastChangeAt: null, activity: null, anomalies: null,
      system: unknown(snapshot.system), health: { ...unknown(snapshot.health), ...unverifiedHealth },
      recall: { ...unknown(snapshot.recall), ...unverifiedRecall },
    })
    expect(parseAutonomy(mock)).toEqual(mock)
    expect(parseAutonomy({ ...mock, system: null, health: null, recall: null })).toEqual(mock)
    expect(createPanelState().autonomy.data).toEqual(mock)
    expect(createAutonomyMock().health).not.toBe(mock.health)
  })

  it('keeps measured zero and false, rejects malformed values, and fills unknown fields with null', () => {
    const result = parseAutonomy({
      ...snapshot, generatedAt: '', batchId: {}, system: { coverage: 0, reason: '  ' },
      activity: [{ id: 'one', result: [] }], anomalies: [{ impact: null }],
      health: { effective: 0, isolated: -1, disputed: 1.5, dormant: '10', oldestBacklogHours: Infinity },
      recall: { initiated: false, injected: 0, feedbackCoverage: 0, degraded: false },
    })
    expect(result).toEqual({
      ...createAutonomyMock(), system: { ...createAutonomyMock().system, coverage: 0 },
      activity: [{ id: 'one', batchId: null, at: null, kind: null, result: null, reason: null, object: null }],
      anomalies: [{ code: null, impact: null, since: null, action: null, verdict: null }],
      health: { ...createAutonomyMock().health, ...unverifiedHealth, effective: 0 },
      recall: { ...unverifiedRecall, initiated: null, injected: 0, adopted: null, degraded: false },
    })
  })

  it.each([{}, [], { system: [] }, { health: false }, { recall: 'none' }, { activity: {} },
    { anomalies: [null] }, { activity: ['bad'] }, { anomalies: undefined },
  ])('does not turn a broken container into evidence of no events: %j', invalid => {
    const value = Array.isArray(invalid) || !Object.keys(invalid).length ? invalid : { ...snapshot, ...invalid }
    expect(() => parseAutonomy(value)).toThrow()
  })
})

interface Button {
  className?: string
  children?: ReactNode
  onClick?: () => void
  'aria-label'?: string
  'aria-expanded'?: boolean
  dangerouslySetInnerHTML?: unknown
}

function localDay(value: string) {
  const date = new Date(value)
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()].map(part => String(part).padStart(2, '0')).join('-')
}

function timeLabel(value: string) {
  const date = new Date(value)
  const day = localDay(value)
  return `${date.getFullYear() === new Date().getFullYear() ? day.slice(5) : day} ${date.toTimeString().slice(0, 5)}`
}

function expectTimes(tree: ReactNode, ...values: string[]) {
  type TimeProps = { title?: string; dateTime?: string; children?: ReactNode }
  const times: TimeProps[] = []
  function visit(node: ReactNode) {
    if (!isValidElement<TimeProps>(node)) return
    if (node.type === 'time') times.push(node.props)
    Children.forEach(node.props.children, visit)
  }
  visit(tree)
  expect(times).toEqual(values.map(value => expect.objectContaining({
    title: value, dateTime: value, children: timeLabel(value),
  })))
}

function renderText(nodes: ReactNode[], buttons: Button[] = [], limitPreviewButtons = false) {
  const tags: string[] = []
  function text(node: ReactNode): string {
    if (!isValidElement<Button>(node)) return String(node ?? '')
    if (typeof node.type === 'function') return text((node.type as (props: Button) => ReactNode)(node.props))
    tags.push(String(node.type))
    if (node.type === 'button') {
      buttons.push(node.props)
      if (node.props.className === 'dsh-memory-page-link dsh-memory-load-older') {
        expect(['加载下一页', '重新同步', '加载中…']).toContain(node.props.children)
      } else {
        expect(node.props['aria-expanded']).toEqual(expect.any(Boolean))
        if (node.props.className === 'dsh-memory-reason-toggle') {
          expect(['展开理由', '收起理由']).toContain(node.props['aria-label'])
        } else {
          expect(node.props.className).toBe('dsh-memory-expand')
          expect(['展开本页', '收起']).toContain(node.props.children)
        }
      }
    } else expect(node.props.onClick).toBeUndefined()
    expect(node.props.dangerouslySetInnerHTML).toBeUndefined()
    return Children.toArray(node.props.children).map(text).join(' ')
  }
  const content = nodes.map(text).join(' ')
  if (limitPreviewButtons) expect(buttons.filter(button => button.className === 'dsh-memory-expand').length).toBeLessThanOrEqual(1)
  expect(tags).not.toContain('form')
  return content.replace(/\s+/g, ' ').trim()
}

function overview(read: AutonomyRead, buttons: Button[] = []) {
  return renderText([AutonomyOverview({ read })], buttons, true)
}

function page(read: AutonomyRead, component: (props: { read: AutonomyRead }) => ReactNode, buttons: Button[] = []) {
  return renderText([component({ read })], buttons)
}

function fullPanel(read: AutonomyRead, buttons: Button[] = []) {
  return renderText([
    AutonomyOverview({ read }), ActivityPage({ read }), LibraryPage({ read }), RuntimePage({ read }),
  ], buttons)
}

function live(data: AutonomySnapshot): AutonomyRead {
  return { phase: 'success', source: 'live', stale: false, data, error: null, requestedAt: 1, receivedAt: 2 }
}

describe('activity window and snapshot diagnostics', () => {
  const first = (object: string, cursor: string | null, scopeId = 'first') => parseAutonomy({
    scopeId, activity: [{ ...snapshot.activity[0], id: object, object }],
    activityPage: { gap: false, truncated: false, nextCursor: cursor, resumeCursor: 'newer' },
  })

  function pager() {
    const load = vi.fn<(cursor?: string, signal?: AbortSignal) => Promise<AutonomySnapshot>>()
    let state: unknown
    function render(data: AutonomySnapshot) {
      vi.mocked(useState).mockImplementationOnce((initial: unknown) => {
        state ??= initial
        return [state, (next: unknown) => { state = typeof next === 'function' ? next(state) : next }]
      })
      const buttons: Button[] = []
      const text = renderText([ActivityPage({ read: live(data), onLoadOlder: load })], buttons)
      const link = buttons.find(button => button.className === 'dsh-memory-page-link dsh-memory-load-older')
      return { text, click: () => link!.onClick!() }
    }
    return { load, render }
  }

  it('resyncs a gap from its restart position and replaces the window without losing truncation', async () => {
    const { load, render } = pager()
    const head = first('旧首屏', 'older')
    const gap = parseAutonomy({ scopeId: 'first', activity: null,
      activityPage: { gap: true, restartCursor: 'restart', truncated: true, nextCursor: 'invalid' } })
    expect(head.activityPage?.resumeCursor).toBe('newer')
    expect(gap.activityPage?.restartCursor).toBe('restart')
    load.mockResolvedValueOnce(first('旧末页', 'lost')).mockResolvedValueOnce(gap)
      .mockResolvedValueOnce(first('新首屏', 'next')).mockResolvedValueOnce(first('新末页', null))
    await render(head).click()
    await render(head).click()
    const broken = render(head)
    expect(broken.text).toMatch(/断档.*截断.*重新同步/)
    expect(broken.text).toContain('旧末页')
    await broken.click()
    const fresh = render(head)
    expect(fresh.text).toMatch(/截断.*加载下一页.*新首屏/)
    expect(fresh.text).not.toMatch(/旧首屏|旧末页|断档/)
    await fresh.click()
    expect(render(head).text).toContain('新末页')
    expect(load.mock.calls.map(([cursor]) => cursor)).toEqual(['older', 'lost', 'restart', 'next'])
  })

  it('re-enables the same page after a read timeout', async () => {
    const { load, render } = pager()
    const head = first('首屏', 'older')
    load.mockRejectedValueOnce(new ReadTimeout()).mockResolvedValueOnce(first('翻页成功', null))
    await render(head).click()
    const failed = render(head)
    expect(failed.text).toContain('加载下一页超时，请重试')
    expect(load).toHaveBeenCalledOnce()
    await failed.click()
    expect(render(head).text).toContain('翻页成功')
    expect(load.mock.calls.map(([cursor]) => cursor)).toEqual(['older', 'older'])
  })

  it('retains truncation from an older page and rejects an unexpected response scope', async () => {
    const { load, render } = pager()
    const head = first('当前首屏', 'older')
    const partial = first('较早记录', 'more')
    load.mockResolvedValueOnce({ ...partial, activityPage: { ...partial.activityPage!, truncated: true } })
      .mockResolvedValueOnce(first('别库记录', null, 'second'))
    await render(head).click()
    const older = render(head)
    expect(older.text).toMatch(/截断.*较早记录/)
    await older.click()
    const content = render(head).text
    expect(content).toContain('重新加载')
    expect(content).not.toMatch(/较早记录|别库记录/)
  })

  it('offers a positionless read on the first gap, retaining it on failure', async () => {
    const { load, render } = pager()
    const gap = parseAutonomy({ scopeId: 'first', activity: null, activityPage: { gap: true, resumeCursor: 'newer' } })
    load.mockRejectedValueOnce(new Error('internal detail')).mockResolvedValueOnce(first('重读首屏', null))
    await render(gap).click()
    expect(render(gap).text).toContain('重新同步失败')
    await render(gap).click()
    expect(render(gap).text).toContain('重读首屏')
    expect(load.mock.calls.map(([cursor]) => cursor)).toEqual([undefined, undefined])
  })

  it.each(['cursor', 'scope', 'events'])('drops old and late pages only on a changed %s boundary', async change => {
    const { load, render } = pager()
    const late = Promise.withResolvers<AutonomySnapshot>()
    const head = first('原页', 'older')
    load.mockResolvedValueOnce(first('翻到旧页', 'more')).mockReturnValueOnce(late.promise)
    await render(head).click()
    const refreshed = render({ ...head, generatedAt: '2026-12-31T00:00:00Z' })
    expect(refreshed.text).toContain('翻到旧页')
    refreshed.click()
    const changed = first(change === 'events' ? '新页' : '原页', change === 'cursor' ? 'moved' : 'older',
      change === 'scope' ? 'second' : 'first')
    expect(render(changed).text).toContain('重新加载')
    late.resolve(first('迟到页', null))
    await late.promise
    const current = render(changed).text
    expect(current).not.toMatch(/翻到旧页|迟到页|加载中/)
    expect(current).toContain('加载下一页')
  })

  it('shows only reported diagnostic fields and summarizes valid attempt times', () => {
    const startedAt = '2026-12-20T02:00:00Z', finishedAt = '2026-12-20T02:10:00Z'
    const data = parseAutonomy({ system: { startedAt, finishedAt, inspectionModelCalls: null,
      coverageEvidence: { complete: false, from: startedAt, to: finishedAt, closed: 1, expected: 3,
        observedAt: finishedAt, unresolved: ['partial_scope'], source: 'internal-origin' } },
      unknown: { 'system.inspectionModelCalls': 'inspection_model_calls_unknown' },
      activity: [{ attemptTimes: [finishedAt, 'bad-time', startedAt] }], sources: { internal: 'internal-origin' } })
    const content = page(live(data), RuntimePage)
    expect(content).toContain(`开始时间 ${timeLabel(startedAt)} 结束时间 ${timeLabel(finishedAt)}`)
    expect(content).toContain('检查模型调用次数 未知（巡检模型调用数未上报）')
    expect(content).toContain('部分 · 已闭环 1/3 个来源版本')
    expect(content).toContain(`未解决原因 1 项 · 观测时间 ${timeLabel(finishedAt)}`)
    expect(content).toContain(`本页尝试时间 已上报 2 次 · ${timeLabel(startedAt)} 至 ${timeLabel(finishedAt)}`)
    expect(content).not.toMatch(/internal-origin|bad-time|partial_scope/)
    expect(page(live(createAutonomyMock()), RuntimePage)).toMatch(/开始时间 未知.*结束时间 未知.*检查模型调用次数 未知.*覆盖证据 未知.*本页尝试时间 未知/)
  })

  it.each([['autonomy-timeout', '读取超时'], ['autonomy-network', '网络连接失败'], ['autonomy-invalid', '快照格式无效'],
    ['autonomy-http', '服务响应异常'], ['unrecognized', '原因未知']])('handles %s safely across all four pages', (code, reason) => {
    const error = { code, message: 'internal detail', retryable: true }
    for (const component of [AutonomyOverview, ActivityPage, LibraryPage, RuntimePage]) {
      const cold = page({ ...createPanelState().autonomy, phase: 'error', error }, component)
      expect(cold).toContain(reason)
      expect(cold).toContain('将自动重试')
      expect(cold).not.toMatch(/internal detail|本页未见|占位数据|暂无活动|0 组/)
      const stale = page({ ...live(snapshot), phase: 'error', stale: true, error }, component)
      expect(stale).toMatch(/上次.*快照/)
      expect(stale).toContain(timeLabel(snapshot.generatedAt).slice(-5))
    }
  })
})

describe('autonomous activity groups', () => {
  const entry = { ...snapshot.activity[0], batchId: 'operation-1', scopeId: 'vault', operationId: 'operation', objectId: 'note' }
  const receipts = (rows: typeof entry[]) => rows.map(row => ({ ...row, eventId: row.id }))
  const wholePage = { complete: true, gap: false, truncated: false, nextCursor: null }
  const day = { ...snapshot, activityCoveredSince: '2026-12-26T11:00:00Z', activityPage: wholePage, activity: [] }
  const recentText = (read: AutonomyRead) => overview(read).split('最近变化')[1]

  it('O06 requires a continuous, correctly timed day and a complete page, not just a cursor tail', () => {
    expect(activityFeed(live(day)).completeDay).toBe(true)
    for (const data of [
      { ...day, activityPage: undefined }, { ...day, activityPage: { ...wholePage, complete: false } },
      { ...day, activityPage: { ...wholePage, gap: true } }, { ...day, activityPage: { ...wholePage, truncated: true } },
      { ...day, activityPage: { ...wholePage, nextCursor: 'more' } },
      { ...day, activityCoveredSince: '2026-12-26T11:00:01Z' }, { ...day, activityCoveredSince: '2026-12-26T10:00:00' },
      { ...day, generatedAt: '2026-12-25T11:00:00Z' }, { ...day, lastChangeAt: '2026-12-27T11:00:01Z' },
      { ...day, activityCoveredSince: '2026-02-30T00:00:00Z' }, { ...day, activity: [{ ...entry, at: '2026-12-25' }] },
      { ...day, activity: [{ ...entry, at: '2026-12-27T11:00:01Z' }] },
    ]) {
      expect(activityFeed(live(data)).completeDay).toBe(false)
      expect(overview(live(data))).not.toContain('近 24 小时没有记录到变化')
    }
    expect(recentText(live(snapshot))).toContain('本页')
    expect(recentText(live({ ...day, activity: [entry] }))).toContain('近 24 小时')
  })

  it('O09/R24/R25 never borrow a group date and keep prior evidence scoped to its snapshot', () => {
    const noProof = live(parseAutonomy({ activity: [entry], generatedAt: snapshot.generatedAt }))
    expect(activityFeed(noProof).lastChangeAt).toBeNull()
    expect(recentText(live({ ...day, activity: [{ ...entry, at: '2026-01-01T00:00:00Z' }] })))
      .toContain('最后一次变化：未知')
    expect(overview(noProof)).toContain('活动覆盖起点未知')
    expect(overview(noProof)).toContain('最后变化未知')
    const lastChangeAt = '2026-11-19T12:00:00Z'
    const prior = live(parseAutonomy({ ...day, lastChangeAt }))
    expect(activityFeed(prior).lastChangeAt).toBe(Date.parse(lastChangeAt))
    const range = `活动覆盖起点 ${timeLabel(day.activityCoveredSince)} ， 截至 ${timeLabel(day.generatedAt)}`
    const change = `最后变化时间 ${timeLabel(lastChangeAt)}`
    for (const stale of [false, true]) {
      const read = { ...prior, stale }
      expectTimes(AutonomyOverview({ read }), day.activityCoveredSince, day.generatedAt, lastChangeAt)
      const content = overview(read)
      expect(content).toContain(`${stale ? '上次快照 · ' : ''}${range} ${change}`)
      expect(content).toContain(`最后一次变化：${localDay(lastChangeAt)}`)
      expect(content).not.toContain(lastChangeAt)
    }
    const other = live(parseAutonomy({ activity: [], batchId: 'other-vault' }))
    expectTimes(AutonomyOverview({ read: other }))
    expect(overview(other)).not.toContain(localDay(lastChangeAt))
    expect(overview(other)).toContain('最后变化未知')
  })

  it('O14/A05 uses only complete server group counts and keeps unrelated and replayed events apart', () => {
    const group = { ...entry, eventId: 'a', count: 7, countScope: 'group' }
    const activity = [group, { ...group, id: 'replayed' }, { ...group, eventId: 'b', objectId: 'other' },
      { ...group, eventId: 'c', batchId: 'other' }, { ...group, eventId: 'd', scopeId: 'other' }]
    const read = live(parseAutonomy({ ...day, activity }))
    expect(activityFeed(read).groups).toHaveLength(4)
    expect(recentText(read)).toContain('同批 7 项')
    expect(page(read, ActivityPage).match(/同批 7 项/g)).toHaveLength(4)
    for (const incomplete of [{ countScope: 'partial' }, { countScope: null }, { batchId: null }, { operationId: null }]) {
      const partial = live(parseAutonomy({ ...day, activity: [{ ...group, ...incomplete }], activityPage: { nextCursor: 'more' } }))
      expect(recentText(partial)).not.toContain('同批')
      expect(page(partial, ActivityPage)).not.toContain('同批')
    }
    expect(recentText(live(parseAutonomy({ ...day, activity, activityPage: { truncated: true } })))).not.toContain('同批')
  })

  it('A14 never copies whole-group counts into the decision subset', () => {
    const decision = { ...entry, eventId: 'decision', kind: 'decide', result: 'keep', count: 9, countScope: 'group' }
    const subset = (adjudicationCount: number | null) => {
      const activity = [{ ...decision, adjudicationCount }, { ...decision, kind: 'submit', eventId: 'submission' },
        { ...decision, eventId: 'defer', result: 'deferred', operationId: 'hold', adjudicationCount: null }]
      return page(live(parseAutonomy({ activity })), ActivityPage).split('裁决记录')[1]
    }
    expect(subset(2)).toContain('同批 2 项')
    expect(subset(2)).not.toContain('同批 9 项')
    expect(subset(null)).toContain('当前页组内计数未核验，暂不显示批次项数。')
    expect(subset(null)).not.toContain('裁决项数未知')
    expect(subset(null)).not.toContain('同批')
    expect(subset(10)).not.toContain('同批')
  })

  it('A01 counts only the groups on this page and reports both paging and truncation', () => {
    const activity = receipts([entry, { ...entry, id: 'second' }, { ...entry, id: 'third', kind: 'repair' }])
    const read = live(parseAutonomy({ activity, activityPage: { gap: false, truncated: true, nextCursor: 'more' } }))
    const content = page(read, ActivityPage)
    expect(content).toContain('本页活动 2 组')
    expect(content).toContain('历史记录已截断')
    expect(content).toContain('还有下一页')
    expect(content).not.toMatch(/完整活动流|全部活动|\d+ 条|断档/)
    const legacy = page(live(parseAutonomy({ activity })), ActivityPage)
    expect(legacy).toContain('本页活动 2 组')
    expect(legacy).not.toMatch(/完整|截断|断档|下一页/)
  })

  it('A10 counts grouped decisions separately from interspersed non-decisions', () => {
    const decision = { ...entry, kind: 'decide', result: 'replace' }
    const activity = receipts([decision, { ...entry, id: 'other' }, { ...decision, id: 'again', result: 'keep' }])
    const content = page(live(parseAutonomy({ activity })), ActivityPage)
    expect(content).toContain('本页活动 2 组')
    expect(content).toContain('本页裁决 1 组')
    expect(content).not.toMatch(/裁决记录 \d+ 条|本页裁决 2 组|本页未见裁决/)
  })

  it('A11 scopes an empty decision subset to the current page, not the following page', () => {
    const first = page(live(parseAutonomy({ activity: [entry], activityPage: { nextCursor: 'more' } })), ActivityPage)
    expect(first).toContain('本页裁决 0 组')
    expect(first).toContain('本页未见裁决')
    expect(first).not.toMatch(/暂无裁决|裁决记录未知/)
    const next = page(live(parseAutonomy({ activity: [{ ...entry, kind: 'adjudication' }] })), ActivityPage)
    expect(next).toContain('本页裁决 1 组')
    expect(next).not.toContain('本页未见裁决')
  })

  it('A01/A11 shows a gap without reporting zero groups or an empty decision subset', () => {
    const read = live(parseAutonomy({ activity: null, activityPage: { gap: true, truncated: false } }))
    const content = page(read, ActivityPage)
    expect(content).toContain('活动记录存在断档')
    expect(content).toContain('裁决记录未知')
    expect(content).not.toMatch(/本页未见|0 组|截断|下一页/)
    expect(activityFeed(read).pageGroupCount).toBeNull()
    const empty = page(live(parseAutonomy({ activity: [] })), ActivityPage)
    expect(empty).toContain('本页活动 0 组')
    expect(empty).toContain('本页未见裁决')
  })

  it('groups before limiting the preview, orders by latest result and keeps outcomes ahead of one reason', () => {
    const activity = [
      { ...entry, id: 'early', at: '2026-12-27T07:00:00Z', result: '已写入', object: '3 条' },
      { ...entry, id: 'second', batchId: 'operation-2', reason: '检查通过', result: '已恢复' },
      { ...entry, id: 'third', kind: '索引', reason: '写入中断', result: '失败' },
      { ...entry, id: 'late', at: '2026-12-27T10:00:00Z', result: '暂缓', object: '1 份' },
    ]
    const read = live(parseAutonomy({ ...day, activity: receipts(activity).map(row => ({ ...row, count: 2, countScope: 'group' })) }))
    expect(activityFeed(read).groups.map(group => group.latest.id)).toEqual(['late', 'second', 'third'])
    const content = recentText(read)
    expect(content).toMatch(/同批 2 项 暂缓 · 1 份；已写入 · 3 条 原因：证据不足.*已恢复.*失败/)
    expect(content.match(/原因：证据不足/g)).toHaveLength(1)
    expect(activity[0].id).toBe('early')
  })

  it('never guesses a shared batch from the snapshot, timestamp, missing evidence or another decision', () => {
    const activity = [entry, { ...entry, kind: '归档' }, { ...entry, reason: '适用范围不同' },
      { ...entry, batchId: 'other' }, { ...entry, batchId: null }, { ...entry, batchId: ' ' },
      { ...entry, kind: null }, { ...entry, kind: null }, { ...entry, reason: null }, { ...entry, reason: null },
    ].map((row, index) => ({ ...row, id: String(index) }))
    const read = live(parseAutonomy({ ...day, activity }))
    expect(activityFeed(read).groups).toHaveLength(activity.length)
    expect(recentText(read)).not.toContain('同批')
  })

  it('does not use a repeated record id as a batch or hide undated changes behind a quiet summary', () => {
    const unbatched = { ...entry, batchId: null }
    const repeated = live({ ...day, activity: [unbatched, { ...unbatched, object: '记录乙' }] })
    expect(activityFeed(repeated).groups).toHaveLength(2)
    const mixed = live({ ...day, activity: [
      { ...entry, at: '2026-12-20T10:00:00Z' }, { ...entry, id: 'unknown', at: null, object: '日期不详' },
    ] })
    expect(recentText(mixed)).toContain('日期不详')
    expect(overview(mixed)).not.toContain('近 24 小时没有记录到变化')
  })

  it('lists distinct affected objects once, uses explicit unknown labels and does not invent a reason', () => {
    const read = live({ ...day, activity: [entry, { ...entry, id: 'another', object: '记录乙' },
      { ...entry, id: 'unknown', result: null, kind: null, reason: null, object: null }] })
    const content = recentText(read)
    expect(content).toContain('已隔离 · 记录甲 原因：证据不足')
    expect(content).toContain('已隔离 · 记录乙 原因：证据不足')
    expect(content).toContain('类型未知（快照未上报） 结果未知（快照未上报） · 对象未知（快照未上报） 未记录原因')
    expect(content).not.toContain(snapshot.system.reason)
  })

  it('keeps missing targets visible alongside known targets in the same result group', () => {
    const read = live(parseAutonomy({ ...day, activity: [entry, { ...entry, id: 'other', object: '  ' }] }))
    expect(recentText(read)).toContain('已隔离 · 对象未知')
    expect(recentText(read)).not.toContain('同批')
  })

  it('keeps full reason text and an independent, labelled toggle only for clipped reasons', () => {
    const reason = '需要进一步核实。'.repeat(15) + '尚未执行。'
    const read = live({ ...day, activity: [{ ...entry, reason }] })
    const setExpanded = vi.fn()
    for (const expanded of [false, true]) {
      vi.mocked(useState).mockReturnValueOnce([expanded, setExpanded])
        .mockReturnValueOnce([true, vi.fn()])
      const buttons: Button[] = []
      expect(page(read, ActivityPage, buttons)).toContain('原因：' + reason)
      expect(buttons).toHaveLength(1)
      expect(buttons[0]).toMatchObject({ 'aria-label': expanded ? '收起理由' : '展开理由', 'aria-expanded': expanded })
      buttons[0].onClick!()
      expect(setExpanded).toHaveBeenLastCalledWith(!expanded)
    }
    const buttons: Button[] = []
    overview(live(snapshot), buttons)
    expect(buttons).toHaveLength(0)
  })

  it('requires a full rolling day of evidence, using the last change date and the recorded check conclusion', () => {
    const lastChangeAt = new Date(2025, 11, 25, 23, 20).toISOString()
    const content = recentText(live(parseAutonomy({ ...day, lastChangeAt })))
    expect(content).toMatch(/近 24 小时没有记录到变化.*最后一次变化：2025-12-25.*最近检查.*仅检查，晋升未到期/)
    expect(content).not.toMatch(/健康|空闲|归档对账|来源未齐/)
    const empty = recentText(live({ ...day, system: createAutonomyMock().system }))
    expect(empty).toContain('最后一次变化：未知')
    expect(empty).toContain('最近检查：结论未知')
  })

  it('keeps the 24h boundary inclusive, and makes even one older group accessible from the quiet summary', () => {
    const older = { ...entry, at: '2026-12-26T10:59:59Z' }
    const read = live({ ...day, activity: [older], lastChangeAt: older.at })
    expect(recentText(read)).toMatch(/近 24 小时没有记录到变化.*最后一次变化：\d{4}-\d{2}-\d{2}/)
    expect(page(read, ActivityPage)).toContain('已隔离 · 记录甲')
    const boundary = { ...entry, at: day.activityCoveredSince }
    expect(recentText(live({ ...day, activity: [boundary] }))).toContain('已隔离 · 记录甲')
  })

  it('preserves the last known preview on failed polls without claiming fresh coverage', () => {
    const read = live({ ...day, activity: [entry,
      { ...entry, batchId: 'earlier', at: '2026-12-20T10:00:00Z', object: '历史记录' },
    ] })
    const stale = { ...read, stale: true }
    for (const current of [read, stale]) {
      const content = recentText(current)
      expect(content).toContain('已隔离 · 记录甲')
      expect(content).not.toContain('历史记录')
    }
    expect(recentText(stale)).not.toContain('近 24 小时')
  })

  it('does not report a quiet day on interrupted, partial, inconsistent or undated evidence', () => {
    const partial = live({ ...day, activityCoveredSince: '2026-12-26T11:00:01Z' })
    const stale = { ...live(day), stale: true }
    const missing = live({ ...day, lastChangeAt: entry.at })
    for (const read of [partial, stale, missing, live({ ...day, generatedAt: null }),
      live({ ...day, activity: null }), live({ ...day, activityCoveredSince: null }),
      live({ ...day, activityCoveredSince: 'invalid' }), live({ ...day, activity: [{ ...entry, at: null }] }),
    ]) expect(overview(read)).not.toContain('近 24 小时没有记录到变化')
    expect(overview(partial)).toContain('开始观测，未记录变化')
    expect(overview(stale)).toContain('最近变化未知（活动同步中断）')
    expect(overview(missing)).toContain('最近变化明细暂不可读')
  })
})

describe('read-only autonomy overview', () => {
  it.each([
    [undefined, '快照未上报', '快照未上报'],
    [{}, '快照未上报', '快照未上报'],
    [{ system: 'runtime_not_reported' }, '等插件上报运行状态', '等插件上报运行状态'],
    [{ system: 'read_failed', 'system.doing': 'not_reported', 'system.reason': 'new_code' }, '快照未上报', '暂无可核验记录'],
  ] as const)('explains missing actions and reasons in both views with unknown=%j', (unknown, action, reason) => {
    const read = live(parseAutonomy({ system: { doing: null, reason: null }, unknown }))
    expect(overview(read)).toContain(`当前动作未知（${action}） 原因未知（${reason}）`)
    expect(page(read, RuntimePage)).toContain(`当前动作 未知（${action}） 原因 未知（${reason}）`)
    expect(fullPanel(read)).not.toMatch(/未知(?!（[^（）]+）)/)
  })

  it('explains missing check evidence, plugin times and the partial coverage label supplied by the host', () => {
    const read = live(parseAutonomy({
      system: { lastCheckId: 'same', runtimeSource: 'plugin', coverage: '仅覆盖已接入来源／全局覆盖未知' },
      anomalyCheckId: 'same', anomalies: [], activity: [],
      unknown: { 'system.lastCheckResult': 'no_finished_check', 'health.inventory': 'coverage_unknown' },
    }))
    const content = fullPanel({ ...read, receivedAt: null })
    for (const label of ['时间未知（快照未上报）', '结论未知（等下次巡检完成）', '运行原因：未知（快照未上报）',
      '上次心跳 未知（快照未上报）', '重试任务最早到期 未知（快照未上报）', '全局覆盖未知（来源覆盖未确认）',
      '近 24 小时覆盖未知（缺少连续观测记录）', '上次读到：未知（尚未读到快照）', '有效记忆占比 未知（索引覆盖未确认）']) {
      expect(content).toContain(label)
    }
    expect(content).not.toMatch(/未知(?!（[^（）]+）)/)
  })

  it('R03–R06 shows a reason only with its matching empty patrol and keeps incomplete checks unknown', () => {
    const system = { lastCheckId: 'current', lastCheckAt: snapshot.generatedAt, lastCheckResult: '检查通过', reason: '补跑巡检' }
    const summary = (anomalies: unknown, anomalyCheckId: string, reason: string | null) => page(live(parseAutonomy({
      system: { ...system, reason }, anomalies, anomalyCheckId,
    })), RuntimePage).split('运行详情')[0]
    expect(summary([], 'current', '补跑巡检')).toMatch(/未记录异常.*上次检查（.+）.*检查通过.*运行原因：补跑巡检/)
    expect(summary([], 'current', null)).toContain('运行原因：未知')
    expect(summary([], 'other', '旧原因')).not.toMatch(/旧原因|检查通过/)
    expect(summary(null, 'current', '补跑巡检')).not.toMatch(/未记录异常|检查通过|运行原因/)
  })

  it('N15–N17 shows scoped incidents independently without calling a plan or a missing finding repaired', () => {
    const read = live(parseAutonomy({ anomalies: [
      { code: 'index-bloat', incidentId: 'first', scope: 'index', since: snapshot.generatedAt, impact: '检索', action: '已认领', verdict: '待核' },
      { code: 'index-bloat', incidentId: 'second', scope: 'index', verdict: '未复现' },
    ] }))
    const runtime = page(read, RuntimePage)
    expectTimes(RuntimePage({ read }), snapshot.generatedAt)
    expect(runtime).toContain(`影响 检索 开始时间 ${timeLabel(snapshot.generatedAt)} 自动处置 已认领`)
    expect(runtime).toMatch(/检索 · 待核.*自动处置 已认领.*检查范围 索引与检索.*开始时间 未知.*未记录处置.*未复现/)
    expect(runtime).not.toContain('已修复')
  })

  it('O11/R05/R21 keeps the completed verdict independent from anomalies and never joins an older run', () => {
    const system = { ...snapshot.system, lastCheckId: 'finished', lastCheckResult: '检查部分完成' }
    for (const anomalies of [snapshot.anomalies, [], null]) {
      const read = live(parseAutonomy({ ...snapshot, activity: [], anomalies, system, anomalyCheckId: 'finished' }))
      expect(overview(read)).toMatch(/最近检查.*检查部分完成/)
      const runtime = page(read, RuntimePage)
      expect(runtime).toContain('检查结论 检查部分完成')
      expect(runtime.match(/检查部分完成/g)).toHaveLength(anomalies?.length === 0 ? 2 : 1)
    }
    for (const anomalyCheckId of [null, 'older']) {
      const runtime = page(live(parseAutonomy({ system, anomalies: [], anomalyCheckId })), RuntimePage)
      expect(runtime.split('运行详情')[0]).not.toContain('检查部分完成')
    }
    for (const partial of [{ reason: '库不可用' }, { lastCheckAt: snapshot.system.lastCheckAt }]) {
      const content = overview(live(parseAutonomy({ system: partial, activity: [] })))
      expect(content).toMatch(/最近检查.*结论未知/)
    }
  })

  it('R17/R18 shows the execution mode separately and cannot describe a stale heartbeat as active', () => {
    const system = { mode: 'check', configuredMode: 'write', state: 'running', doing: 'catchup' }
    const read = live(parseAutonomy({ system }))
    expect(page(read, RuntimePage)).toMatch(/模式 仅检查.*当前动作 正在补跑.*配置模式 写入模式/)
    const stale = live(parseAutonomy({ system: { ...system, state: 'stale', doing: null, lastDoing: 'catchup' } }))
    expect(overview(stale)).toContain('上次已知／当前未知（运行心跳已过期）')
    expect(page(stale, RuntimePage)).toContain('当前动作 未知（运行心跳已过期）')
    expect(overview(live(parseAutonomy({ system: { state: 'stale' } })))).toContain('上次动作：未知（快照未上报）')
    expect(page(stale, RuntimePage)).not.toMatch(/当前动作 正在补跑|空闲/)
  })

  it('O05 keeps the vault reason separate from an explicitly reported check conclusion', () => {
    const system = { reason: 'vault_missing' }
    const missing = overview(live(parseAutonomy({ system })))
    expect(missing).toContain('当前动作未知（快照未上报） vault_missing')
    expect(missing).toContain('关键结论 上次检查结论未知')
    expect(missing.match(/vault_missing/g)).toHaveLength(1)
    const known = overview(live(parseAutonomy({ system: { ...system, lastCheckResult: '上次仅检查' } })))
    expect(known).toContain('关键结论 上次仅检查')
    expect(known).not.toContain('上次检查结论未知')
  })

  it('O05 marks prior evidence as stale and never substitutes poll status for an absent result', () => {
    expect(overview({ ...live(snapshot), stale: true })).toContain(`关键结论 上次快照：${snapshot.system.lastCheckResult}`)
    const missing = live(parseAutonomy({ system: { reason: 'vault_missing' } }))
    expect(overview({ ...missing, stale: true })).toContain('关键结论 上次检查结论未知')
    expect(overview({ ...createPanelState().autonomy, phase: 'error',
      error: { code: 'unavailable', message: '不可读', retryable: true },
    })).toContain('将自动重试')
  })

  it('R23 keeps missing, partial and expired reconciliation distinct from a measured empty period', () => {
    expect(page(live(parseAutonomy({ system: {} })), RuntimePage)).toContain('仅覆盖已接入来源／全局覆盖未知（来源覆盖未确认）')
    const empty = live(parseAutonomy({ system: { coverage: '本期无适用项' } }))
    expect(page(empty, RuntimePage)).toContain('对账覆盖 本期无适用项')
    expect(page({ ...empty, stale: true }, RuntimePage)).not.toContain('本期无适用项')
  })

  it('shows source coverage and last change independently of the event list and reconciliation coverage', () => {
    const activityCoveredSince = '2026-12-26T08:00:00Z'
    const lastChangeAt = '2026-12-27T08:15:00Z'
    const read = live(parseAutonomy({ ...snapshot, activity: null, activityCoveredSince, lastChangeAt }))
    const content = fullPanel(read)
    expectTimes(AutonomyOverview({ read }), activityCoveredSince, snapshot.generatedAt, lastChangeAt)
    expectTimes(RuntimePage({ read }), snapshot.anomalies[0].since, snapshot.system.lastCheckAt, snapshot.system.nextDueAt,
      activityCoveredSince, lastChangeAt, snapshot.generatedAt)
    expect(content).toMatch(/活动记录暂不可读，最后一次变化：[^ ]*\d/)
    expect(content).not.toContain('最近变化未知')
    expect(content).toContain(`对账覆盖 部分覆盖 活动覆盖起点 ${timeLabel(activityCoveredSince)} 最后变化时间 ${timeLabel(lastChangeAt)}`)
    expect(content).not.toContain('近 24 小时没有记录到变化')
  })

  it('renders missing leaf fields as unknown without discarding measured zero or false', () => {
    const content = fullPanel(live(parseAutonomy({
      system: { coverage: 0 }, activity: [{}], anomalies: [{}], health: { oldestBacklogHours: 0 },
      recall: { adopted: 0, degraded: false },
    })))
    for (const value of ['现在 未知（快照未上报） 当前动作未知（快照未上报） 原因未知（快照未上报）', '快照生成： 未知', '批次：未知', '活动覆盖起点 未知', '最后变化时间 未知',
      '状态 未知', '模式 未知', '当前动作 未知', '原因 未知', '上次检查 未知', '检查结论 未知',
      '下次到期 未知', '对账覆盖 0', '时间未知（快照未上报） 类型未知（快照未上报）', '未记录原因',
      '异常与自愈 影响未知（快照未上报） · 复查结论未知（快照未上报）', '异常码：未知', '开始时间 未知', '自动处置 未记录处置',
      '有效、休眠、隔离、争议：未知', '最老积压：0 小时',
      '发起 未提供', '注入 未提供', '采纳 0 次', '反馈覆盖率未提供（缺少注入数），已记录请求中未见降级信号。']) {
      expect(content).toContain(value)
    }
    expect(content).not.toMatch(/未知(?!（[^（）]+）)|undefined|null|未记录异常|未记录变化|已恢复/)
  })

  it('does not substitute a code or an action for missing impact and verdict', () => {
    const content = fullPanel(live(parseAutonomy({ ...snapshot, anomalies: [
      { code: 'gap', action: '已自动补查' }, { code: 'gap', impact: '同步延迟', verdict: '等待复查' },
    ] })))
    expect(content).toContain('异常与自愈 影响未知（快照未上报） · 复查结论未知（快照未上报）')
    expect(content).toMatch(/异常码：gap.*自动处置 已自动补查.*异常码：gap.*影响 同步延迟.*复查结论 等待复查/)
  })

  it('restricts empty anomaly evidence to the last good snapshot after a failed poll', () => {
    const content = fullPanel({ ...live({ ...snapshot, activity: [], anomalies: [] }), stale: true, phase: 'error' })
    expect(content).toContain('上次快照未记录异常，暂无自愈过程可展示。')
    expect(content).toContain('活动同步中断')
    expect(content).not.toMatch(/当前范围未记录|近 24 小时没有记录到变化|已恢复/)
  })

  it('labels source time separately from receipt time, including cross-day and unknown sources', () => {
    const today = new Date()
    today.setHours(10, 42, 0, 0)
    const read = { ...live({ ...snapshot, generatedAt: today.toISOString() }), receivedAt: today.getTime() + 60000 }
    expect(syncLabel(read)).toBe('上次同步 10:42')
    expect(syncLabel({ ...read, data: { ...snapshot, generatedAt: null } })).toBe('10:43 读到')
    expect(syncLabel({ ...read, data: { ...snapshot, generatedAt: 'not-a-time' } })).toBe('10:43 读到')
    expect(syncLabel(live({ ...snapshot, generatedAt: new Date(2020, 1, 4, 15, 6).toISOString() }))).toBe('上次同步 2020-02-04 15:06')
    expect(syncLabel(createPanelState().autonomy)).toBe('同步时间未知（尚未读到快照）')
  })

  it('formats receipt and snapshot times consistently and never renders invalid dates as evidence', () => {
    const read = live({ ...snapshot, system: { ...snapshot.system, nextDueAt: 'not-a-time' } })
    const content = page({ ...read, receivedAt: Date.parse(snapshot.generatedAt) }, RuntimePage)
    expect(content).toContain(`上次读到：${timeLabel(snapshot.generatedAt)}`)
    expect(content).toContain('下次到期 未知（时间无效）')
    expect(content).not.toContain('not-a-time')
    expect(page({ ...read, receivedAt: NaN }, RuntimePage)).toContain('上次读到：未知（时间无效）')
  })

  it('leads with three conclusions and exposes the first impact and verdict before details', () => {
    const content = fullPanel(live({ ...snapshot, anomalies: [
      ...snapshot.anomalies, { ...snapshot.anomalies[0], impact: '同步中断', verdict: null },
    ] }))
    expect(content).toContain('现在 暂缓 归档对账 来源未齐')
    expect(content).toMatch(/现在 暂缓.*最近变化.*异常与自愈 归档缺口 · 尚未恢复.*异常码：gap.*同步中断.*运行详情/)
    expect(content).not.toContain('同步中断 ·')
  })

  it('shows the known start without inferring a recovery or manufacturing a check', () => {
    const anomaly = { ...snapshot.anomalies[0], verdict: null }
    const content = fullPanel(live({ ...snapshot, anomalies: [anomaly] }))
    expect(content).toContain('归档缺口 · 始于')
    expect(content).toContain('复查结论 未知')
    expect(content).not.toContain('已恢复')
    expect(fullPanel(live({ ...snapshot, anomalies: [{ ...anomaly, since: null }] }))).toContain('归档缺口 · 复查结论未知')
    expect(fullPanel(live({ ...createAutonomyMock(), anomalies: [] }))).toContain('当前范围未记录异常，暂无自愈过程可展示。')
  })

  it('shows real zeroes in long-term facts and keeps unavailable values explicit', () => {
    const data = createAutonomyMock()
    const preview = () => fullPanel(live(data))
    expect(preview()).toContain('库健康')
    expect(preview()).toContain('有效、休眠、隔离、争议：未知')
    expect(preview()).toContain('反馈覆盖率未提供（缺少注入数），降级情况未提供。')
    data.health.effective = 0
    expect(preview()).toContain('索引活跃行 0 行')
    expect(preview()).toContain('宿主未回执注入、采纳与明确反馈')
    data.recall.injected = 0
    expect(preview()).toContain('注入 0 次')
    expect(preview()).toContain('发起 未提供')
    expect(library(data)).toMatchObject({ tracks: 2, widths: [], rings: 0 })
    expect(preview()).not.toMatch(/发起 0|采纳 0|有效 0 条|\d+%/)
  })

  it('distinguishes loading, fallback, unavailable fields and observed empty lists', () => {
    const initial = createPanelState().autonomy
    expect(overview(initial)).toContain('正在读取自治快照')
    expect(page(initial, ActivityPage)).toBe('正在读取活动记录…')
    expect(fullPanel(initial)).not.toMatch(/暂不可读|未知|未见|未记录|0 组/)
    const fallback = fullPanel({
      ...initial, phase: 'error', error: { code: 'unavailable', message: '暂不可读', retryable: true },
    })
    expect(fallback.match(/将自动重试/g)).toHaveLength(4)
    expect(fallback).toContain('原因未知（快照读取失败）')
    expect(fallback).not.toMatch(/占位数据|当前动作|反馈覆盖率|本页未见/)
    expect(fallback).not.toMatch(/未知(?!（[^（）]+）)/)
    expect(fallback).toContain('活动记录暂不可读')
    expect(fallback).toContain('库快照暂不可读')
    expect(fallback).toContain('运行快照暂不可读')
    expect(fallback).not.toMatch(/0|未记录异常|未记录变化|已恢复|未见降级信号/)
    const empty = fullPanel(live({ ...createAutonomyMock(), activity: [], anomalies: [] }))
    expect(empty).toContain('当前范围未记录变化')
    expect(empty).toContain('当前范围未记录异常')
    expect(empty).not.toContain('占位数据')
  })

  it('shows current evidence without inventing success or turning an Agent action into a button', () => {
    const read = live(measuredHealth())
    const content = fullPanel(read)
    const { lastCheckAt, nextDueAt, ...system } = snapshot.system
    const { since, ...anomaly } = snapshot.anomalies[0]
    expectTimes(RuntimePage({ read }), since, lastCheckAt, nextDueAt, snapshot.generatedAt)
    for (const value of [snapshot.batchId, ...Object.values(system), ...Object.values(anomaly),
      `开始时间 ${timeLabel(since)}`, `上次检查 ${timeLabel(lastCheckAt)}`, `下次到期 ${timeLabel(nextDueAt)}`,
      `快照生成： ${timeLabel(snapshot.generatedAt)}`, '复核 已隔离 · 记录甲', '原因：证据不足',
      '有效占总存量 84%', '有效', '隔离', '争议', '休眠', '最老积压：1.25 小时',
      '发起 17 次', '注入 9 次', '采纳 3 次', '反馈覆盖率未提供（需明确反馈回执），已记录请求中未见降级信号']) {
      expect(content).toContain(value)
    }
    expect(content).not.toMatch(/待处理|裁决确认|重试|派发|安装更新|健康良好|75%/)
  })

  it('draws only evidence-backed comparisons and states degradation separately', () => {
    const partial = live({ ...snapshot, health: { ...snapshot.health, disputed: null } })
    const partialContent = fullPanel(partial)
    expect(partialContent).toContain('部分分类计数未知（快照未上报），无法计算有效占比。')
    expect(partialContent).toContain('有效记忆占比 未知（分类计数不全）')
    expect(partialContent).not.toContain('84%')

    const degraded = live(parseAutonomy({ ...snapshot, recall: { ...snapshot.recall, degraded: true } }))
    expect(fullPanel(degraded)).toContain('反馈覆盖率未提供（需明确反馈回执），已降级。')
    expect(fullPanel(degraded)).not.toContain('75%')
    const verified = parseAutonomy(recallReport({ injected: 4, feedbackRequests: 3, feedbackCoverage: 0.75, degraded: true }))
    expect(library(verified).content).toContain('反馈覆盖率为75%，已降级。')

    const empty = live({ ...createAutonomyMock(), activity: [], anomalies: [] })
    expect(fullPanel(empty)).toContain('有效、休眠、隔离、争议：未知')
    expect(fullPanel(empty)).toContain('宿主未回执注入、采纳与明确反馈')
    expect(library(empty.data)).toMatchObject({ tracks: 0, widths: [], rings: 0 })
  })

  it('labels the last good snapshot as stale, keeping the original anomaly and source time', () => {
    const read: AutonomyRead = { ...live(snapshot), phase: 'error', stale: true }
    const content = fullPanel(read)
    expect(content).toContain('数据可能已过期')
    expect(content).toContain('上次状态：暂缓')
    expect(content).not.toContain(snapshot.system.doing)
    expectTimes(RuntimePage({ read }), snapshot.anomalies[0].since, snapshot.system.lastCheckAt, snapshot.generatedAt)
    expect(content).toContain(`快照生成： ${timeLabel(snapshot.generatedAt)}`)
    expect(content).not.toContain(snapshot.generatedAt)
    expect(content).toContain('下次到期 未知（快照读取失败）')
    expect(content).toContain('当前运行状态未知（快照读取失败）')
    expect(content).toContain('全局覆盖未知（快照读取失败）')
    expect(content).not.toMatch(/未知(?!（[^（）]+）)/)
    expect(content).toContain('归档缺口')
    expect(content).toContain('尚未恢复')
  })

  it('sorts a copy newest first, keeps older records accessible, and renders untrusted text literally', () => {
    const activity = [null, '2026-12-24', '2026-12-27', '2026-12-25'].map((at, index) => ({
      ...snapshot.activity[0], at, id: String(index), object: '<b>' + index + '</b>',
    }))
    const content = page(live({ ...snapshot, activity }), ActivityPage)
    expect(content).toMatch(/<b>2<\/b>.*<b>3<\/b>.*<b>1<\/b>.*<b>0<\/b>/)
    expect(activity[0].at).toBeNull()
  })

  it('never rounds a non-total share to 100% or a small non-zero share to 0%', () => {
    const large = measuredHealth({
      effective: 2278, effectiveFacts: 2161, isolated: 0, disputed: 2, dormant: 0, comparable: true,
    })
    const result = library(large)
    expect(result.content).toContain('共 2163 条，有效占总存量 99.9%')
    expect(result.content).toContain('其余分类共 2 条')
    expect(result.content).toContain('99.9%')
    expect(result.content).toContain('<0.1%')
    expect(result.content).not.toContain('有效占总存量 100%')
    expect(result.content).not.toMatch(/争议\s*2\s+0%/)
  })

  it('explains idle and check-mode read-only limits without calling them unknown', () => {
    const check = live(parseAutonomy({
      ...snapshot,
      system: {
        ...snapshot.system, state: 'idle', doing: null, reason: null, configuredMode: 'check',
        runtimeSource: 'plugin', lastCheckResult: '仅核对到期任务：检查通过', taskDueAt: null,
        catchupDetail: 'read-only check: promote due',
      },
      anomalies: null,
      activity: [],
      recall: createAutonomyMock().recall,
      unknown: {
        anomalies: 'check_mode_no_patrol', recall: 'recall_recording_check_mode',
        'recall.window': 'recall_recording_check_mode', 'recall.injected': 'recall_recording_check_mode',
        'health.backlogState': 'queue_state_unavailable', 'health.oldestBacklogHours': 'queue_times_unavailable',
      },
    }))
    const overviewText = overview(check)
    expect(overviewText).toContain('无进行中任务（空闲）')
    expect(overviewText).toContain('当前无进行中任务；下次到期')
    expect(overviewText).not.toContain('当前动作未知')
    expect(overviewText).not.toContain('原因未知')
    expect(overviewText).toContain('未提供（仅检查模式不记录召回）')
    expect(overviewText).toContain('只读检查：晋升到期')
    const runtime = page(check, RuntimePage)
    expect(runtime).toContain('无待重试任务')
    expect(runtime).toContain('补跑明细 只读检查：晋升到期')
    expect(runtime).toContain('补跑明细 只读检查：晋升到期')
    expect(runtime).toContain('仅检查模式：补跑只核对到期任务')
    expect(runtime).toContain('仅检查模式不运行巡检')
    const libraryText = library(check.data).content
    expect(libraryText).toContain('仅检查模式不采集召回回执')
    expect(libraryText).toContain('仅检查模式不采集召回来源回执')
    expect(libraryText).not.toContain('召回记录未开启')
    expect(libraryText).not.toContain('反馈覆盖率未知')
  })

  it('renders server resultText and withheld reason states without recreating them', () => {
    const data = live(parseAutonomy({
      ...snapshot,
      activity: [{
        ...snapshot.activity[0], kind: 'promote', result: 'promoted', resultText: '晋升 3 条',
        reason: null, reasonState: 'withheld',
      }],
      unknown: { 'activity[].reason': 'reason_unavailable' },
    }))
    const content = page(data, ActivityPage)
    expect(content).toContain('晋升 3 条 · 记录甲')
    expect(content).toContain('原因未展示（已隐藏敏感内容）')
  })
})
