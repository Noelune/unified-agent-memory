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
  attemptTimes?: string[]
  count?: number | null
  countScope?: 'group' | 'partial' | null
  adjudicationCount?: number | null
  at: string | null
  kind: string | null
  result: string | null
  resultText?: string | null
  reasonState?: 'recorded' | 'unrecorded' | 'withheld' | null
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
  scopeId?: string | null
  unknown?: Record<string, string>
  generatedAt: string | null
  batchId: string | null
  activityCoveredSince: string | null
  lastChangeAt: string | null
  anomalyCheckId?: string | null
  system: {
    lastCheckId?: string | null
    configuredMode?: string | null
    catchupDetail?: string | null
    lastDoing?: string | null
    taskDueAt?: string | null
    runtimeSource?: string | null
    heartbeatAt?: string | null
    startedAt?: string | null
    finishedAt?: string | null
    inspectionModelCalls?: number | null
    coverageEvidence?: {
      observedAt: string | null
      unresolvedCount: number | null
      from: string | null
      to: string | null
      complete: boolean | null
      closed: number | null
      expected: number | null
    }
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
    restartCursor?: string | null
    resumeCursor?: string | null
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
 * One search hit, as the panel renders it.
 *
 * `title` is usually the note stem and `snippet` the matched line, but both come
 * from a corpus written by other agents: the panel must render them as text.
 */
export interface SearchHit {
  scopeId?: string
  doc: string
  title: string
  snippet: string
}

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
