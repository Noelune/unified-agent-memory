export type RecallSource = { category: 'canonical' | 'knowledge'; injected: number }
type Fields = Record<string, unknown>
type Reasons = Record<string, string>

export function measurement(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

export function snapshotCount(value: unknown, limit: number | null = null) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && (limit === null || value <= limit) ? value : null
}

function counter(raw: Fields, group: 'health' | 'recall', reasons?: Reasons) {
  return (field: string, limit: number | null = null) => {
    const value = snapshotCount(raw[field], limit)
    if (reasons && value === null && raw[field] != null) reasons[`${group}.${field}`] = 'invalid_count'
    return value
  }
}

export function inventoryMetrics(raw: Fields, queues: boolean, effective: number | null, reasons?: Reasons) {
  const count = counter(raw, 'health', reasons)
  const isolated = count('isolated'), disputed = count('disputed'), dormant = count('dormant')
  const effectiveFacts = count('effectiveFacts', effective)
  const comparable = raw.comparable === true && [isolated, disputed, dormant, effectiveFacts].every(value => value !== null)
  const oldestBacklogHours = measurement(raw.oldestBacklogHours)
  if (reasons && raw.oldestBacklogHours != null && oldestBacklogHours === null) reasons['health.oldestBacklogHours'] = 'invalid_duration'
  const backlogState = queues && raw.backlogState === 'empty' && raw.oldestBacklogHours === null ? 'empty'
    : queues && raw.backlogState === 'pending' && oldestBacklogHours !== null ? 'pending' : 'unknown'
  return { isolated, disputed, dormant, effectiveFacts, comparable, oldestBacklogHours, backlogState } as const
}

function sourceCounts(raw: unknown, limit: number, keepValidSource: boolean): RecallSource[] | null {
  if (!Array.isArray(raw) || !raw.length || raw.length > 2) return null
  const rows: RecallSource[] = []
  for (const row of raw) {
    const category = row?.category
    const injected = snapshotCount(row?.injected, limit)
    if ((category !== 'canonical' && category !== 'knowledge') || !injected) {
      if (keepValidSource) continue
      return null
    }
    if (rows.some(item => item.category === category)) return null
    rows.push({ category, injected })
  }
  return rows.length ? rows : null
}

export function recallMetrics(raw: Fields, coverage: unknown, verified: boolean,
  { reasons, keepValidSource = false }: { reasons?: Reasons; keepValidSource?: boolean } = {}) {
  const count = counter(raw, 'recall', reasons)
  const initiated = count('initiated')
  const injected = count('injected', initiated)
  const feedbackRequests = count('feedbackRequests', injected ?? initiated)
  const adopted = count('adopted', feedbackRequests ?? injected ?? initiated)
  const degraded = raw.degraded === false && (coverage === 'partial' || initiated === 0) ? null
    : typeof raw.degraded === 'boolean' ? raw.degraded : count('degraded', initiated)
  const feedbackCoverage = verified && coverage === 'complete' && initiated !== null && injected && feedbackRequests
    && raw.feedbackCoverage === feedbackRequests / injected ? raw.feedbackCoverage : null
  if (reasons && raw.feedbackCoverage != null && feedbackCoverage === null) reasons['recall.feedbackCoverage'] = 'feedback_coverage_unverified'
  const bySource = initiated === null ? null : sourceCounts(raw.bySource, injected ?? (raw.injected === null ? initiated : 0), keepValidSource)
  return { initiated, injected, adopted, feedbackRequests, feedbackCoverage, bySource, degraded }
}
