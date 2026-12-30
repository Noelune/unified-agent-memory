export type RecallSource = { category: 'canonical' | 'knowledge'; injected: number }

function bounded(value: unknown, limit: number): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value <= limit ? value : null
}

function sourceCounts(raw: unknown, limit: number): RecallSource[] | null {
  if (!Array.isArray(raw) || !raw.length || raw.length > 2) return null
  const rows: RecallSource[] = []
  for (const row of raw) {
    const category = row?.category
    const injected = bounded(row?.injected, limit)
    if ((category !== 'canonical' && category !== 'knowledge') || !injected
      || rows.some(item => item.category === category)) return null
    rows.push({ category, injected })
  }
  return rows
}

export function recallMetrics(raw: Record<string, unknown>, initiated: number, complete: boolean) {
  const injected = bounded(raw.injected, initiated)
  const limit = injected ?? (raw.injected === null ? initiated : 0)
  const feedbackRequests = bounded(raw.feedbackRequests, limit) || null
  const adopted = bounded(raw.adopted, feedbackRequests ?? 0)
  const feedbackCoverage = complete && injected && feedbackRequests && raw.feedbackCoverage === feedbackRequests / injected
    ? raw.feedbackCoverage : null
  return { injected, feedbackRequests, feedbackCoverage, bySource: sourceCounts(raw.bySource, limit),
    adopted: feedbackRequests && (adopted !== 0 || feedbackRequests === injected) ? adopted : null }
}
