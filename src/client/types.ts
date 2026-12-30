/**
 * dsh-unified-agent-memory — shared client types.
 *
 * @module src/client/types
 */

export interface AutonomyActivity {
  id: string | null
  batchId: string | null
  groupId?: string | null
  scopeId?: string | null
  operationId?: string | null
  objectId?: string | null
  eventId?: string | null
  attemptId?: string | null
  count?: number | null
  countScope?: 'group' | 'partial' | null
  adjudicationCount?: number | null
  at: string | null
  kind: string | null
  result: string | null
  reason: string | null
  object: string | null
}

export interface AutonomyAnomaly {
  incidentId?: string | null
  scope?: string | null
  code: string | null
  impact: string | null
  since: string | null
  action: string | null
  verdict: string | null
}

export interface AutonomySnapshot {
  ok?: true
  unknown?: Record<string, string>
  generatedAt: string | null
  batchId: string | null
  activityCoveredSince: string | null
  lastChangeAt: string | null
  anomalyCheckId?: string | null
  system: {
    lastCheckId?: string | null
    configuredMode?: string | null
    lastDoing?: string | null
    taskDueAt?: string | null
    runtimeSource?: string | null
    heartbeatAt?: string | null
    startedAt?: string | null
    finishedAt?: string | null
    mode: string | null
    state: string | null
    doing: string | null
    reason: string | null
    lastCheckAt: string | null
    lastCheckResult: string | null
    nextDueAt: string | null
    coverage: string | number | null
  }
  activity: AutonomyActivity[] | null
  activityPage?: {
    complete?: boolean | null
    gap: boolean | null
    truncated: boolean | null
    nextCursor: string | null
  }
  anomalies: AutonomyAnomaly[] | null
  health: {
    metadataVerified?: boolean
    effective: number | null
    isolated: number | null
    disputed: number | null
    dormant: number | null
    oldestBacklogHours: number | null
    effectiveFacts?: number | null
    comparable?: boolean
    backlogState?: 'empty' | 'pending' | 'unknown'
    inventory?: {
      scopeId: string
      version: string
      identity: string
      asOf: string
      indexVersion: string | null
      definition: string
      queues: string[] | null
    }
  }
  recall: {
    metadataVerified?: boolean
    reportedPartial?: true
    window?: {
      from: string
      to: string
      asOf: string
      scopeId: string
      indexVersion: string
      coverage: 'complete' | 'partial'
      unit: 'requests'
    }
    initiated: number | null
    injected: number | null
    adopted: number | null
    feedbackRequests?: number | null
    feedbackCoverage: number | null
    bySource?: import('../autonomy-metrics.ts').RecallSource[] | null
    degraded: boolean | number | null
  }
}

export function createAutonomyMock(): AutonomySnapshot {
  return {
    generatedAt: null,
    batchId: null,
    activityCoveredSince: null,
    lastChangeAt: null,
    system: {
      mode: null, state: null, doing: null, reason: null,
      lastCheckAt: null, lastCheckResult: null, nextDueAt: null, coverage: null,
    },
    activity: null,
    anomalies: null,
    health: {
      metadataVerified: false, effective: null, effectiveFacts: null, isolated: null, disputed: null,
      dormant: null, oldestBacklogHours: null, comparable: false, backlogState: 'unknown',
    },
    recall: {
      metadataVerified: false, initiated: null, injected: null, adopted: null, feedbackRequests: null,
      feedbackCoverage: null, bySource: null, degraded: null,
    },
  }
}

/**
 * Shape of the status route payload (`src/index.ts`).
 *
 * `latestVersion` / `updateAvailable` are null while the npm check is still in
 * flight or when it could not reach the registry, so both are modelled as
 * nullable rather than defaulted to false — "unknown" is not "no update".
 *
 * `index` / `stats` are null when the host could not read the core. They stay
 * nullable all the way to the view: absent counts render as "—", never as 0.
 */
export interface StatusPayload {
  ok?: boolean
  configured?: boolean
  vaultPath?: string
  pythonPath?: string
  corePath?: string
  version?: string
  latestVersion?: string | null
  updateAvailable?: boolean | null
  /**
   * The submission prefix and where it came from.
   *
   * Two runtimes sharing one vault must be visibly different, and a `fallback`
   * source means they are not — the pending queue flags exactly that, so the
   * field has to survive to the client rather than stopping at the route.
   */
  agentName?: string
  agentSource?: string
  /**
   * Automatic recall's live settings.
   *
   * Its failure mode is "nothing happens", which is indistinguishable from
   * "nothing matched" unless the mode is on screen.
   */
  recall?: {
    mode?: string
    limit?: number
    maxChars?: number
    minQueryChars?: number
    timeoutMs?: number
    instructions?: boolean
  }
  /**
   * The last lifecycle catch-up pass.
   *
   * Its absence (null/undefined) and `ran: false` mean different things: the
   * former is a host too old to report, the latter a pass that has started but
   * has not answered yet. Only the latter gets a "检查中" row.
   */
  catchup?: {
    ran?: boolean
    detail?: string | null
    at?: string | null
    failed?: boolean
  } | null
  index?: { ok: boolean } | null
  stats?: { memories: number; vectors: number; pending: number } | null
}

/**
 * One search hit, as the panel renders it.
 *
 * `title` is usually the note stem and `snippet` the matched line, but both come
 * from a corpus written by other agents: the panel must render them as text.
 */
export interface SearchHit {
  doc: string
  title: string
  snippet: string
}

/** One day (or bucket) of a `daily` / `access` series. */
export interface DayCount { date: string; count: number }

/** A `types` bucket: the memory kind and how many of it. */
export interface TypeCount { type: string; count: number }

/** An `importance` bucket on the 0–1 scale. */
export interface ImportanceCount { value: number; count: number }

/**
 * One `top` entry: a corpus label, rendered as text.
 *
 * `untrusted` is always true — the labels are written by other agents, and the
 * renderer keys off this flag to avoid treating a label as trusted markup. It is
 * pinned to the literal `true` rather than `boolean` so a caller cannot pass a
 * falsy value through without a type error.
 */
export interface TopEntry { id: string; label: string; count: number; untrusted: true }

/**
 * The `/stats` aggregate payload, normalized.
 *
 * Every series is ALWAYS an array and every total is always a number: the route
 * documents this shape, but a missing or malformed field must not hand the
 * geometry helpers an `undefined` to call `.length` on. `data:null` (below) is
 * how "the core could not be read" travels — never an all-zero dataset.
 */
export interface StatsData {
  daily: DayCount[]
  access: DayCount[]
  types: TypeCount[]
  importance: ImportanceCount[]
  top: TopEntry[]
  span: { start: string | null; end: string | null }
  totals: { memories: number; vectors: number; accesses: number; inbox: number }
}

/**
 * The console's view of a stats read.
 *
 * `error` means the route reported a degraded core (`ok:false`) or the transport
 * failed; `data` is null in that case. It does NOT mean "0 memories" — an empty
 * vault yields `status:'ok'` with empty arrays, so the UI can say the right thing.
 */
export interface StatsPayload { status: 'ok' | 'loading' | 'error'; data: StatsData | null }

/** One issue from the core's own health report. */
export interface DoctorIssue {
  severity: 'error' | 'warn' | 'info'
  handling?: string
  code: string
  /** The core's English sentence. A fallback, not the primary copy. */
  message: string
  /** The core's English remedy. Same caveat. */
  hint: string
}

export interface DoctorCounts {
  memories: number
  vectors: number
  conflicts: number
  inbox: number
  duplicates: number
  orphans: number
}

export type ReadPhase = 'idle' | 'loading' | 'success' | 'empty' | 'error'

export interface PanelError {
  code: string
  message: string
  retryable: boolean
}

export interface ReadState<T> {
  phase: ReadPhase
  data: T | null
  error: PanelError | null
  requestedAt: number | null
  receivedAt: number | null
}

export interface AutonomyRead extends ReadState<AutonomySnapshot> {
  phase: Exclude<ReadPhase, 'empty'>
  data: AutonomySnapshot
  source: 'mock' | 'live'
  stale: boolean
}

export interface SearchPanelState {
  draftQuery: string
  submittedQuery: string
  results: ReadState<SearchHit[]>
}

export interface PanelState {
  shell: {
    open: boolean
  }
  autonomy: AutonomyRead
  search: SearchPanelState
}

export function createReadState<T>(): ReadState<T> {
  return {
    phase: 'idle',
    data: null,
    error: null,
    requestedAt: null,
    receivedAt: null,
  }
}

export function createPanelState(): PanelState {
  return {
    shell: { open: false },
    autonomy: {
      ...createReadState<AutonomySnapshot>(),
      phase: 'idle', data: createAutonomyMock(), source: 'mock', stale: false,
    },
    search: {
      draftQuery: '',
      submittedQuery: '',
      results: createReadState<SearchHit[]>(),
    },
  }
}
