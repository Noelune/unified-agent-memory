/**
 * dsh-unified-agent-memory — shared client types.
 *
 * @module src/client/types
 */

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
  remoteEnabled?: boolean
  version?: string
  latestVersion?: string | null
  updateAvailable?: boolean | null
  /**
   * The submission prefix and where it came from.
   *
   * Two runtimes sharing one vault must be visibly different, and a `fallback`
   * source means they are not — the health pane flags exactly that, so the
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
   * has not answered yet. The health pane prints "—" vs "检查中".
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

export interface ConflictSideDetail {
  text?: string
  recorded?: string
  source?: string
}

export interface ConflictDetail {
  doc?: string
  new?: ConflictSideDetail
  old?: ConflictSideDetail
  change?: { prefix?: string; new?: string; old?: string; suffix?: string } | null
  advice?: { choice?: string; why?: string } | null
}

export interface ConflictItem {
  key: string
  new: string
  old: string
  source: string
  doc: string
  detail?: ConflictDetail | null
}

/** One row of a governance view. */
export interface PreviewItem {
  name: string
  path: string
  mtime: number
}

/** A governance view's payload. `status` distinguishes unsupported from empty. */
export interface PreviewData {
  view: string
  status: string
  count: number
  items: PreviewItem[]
}

/** The four views the core exposes. */
export type PreviewView = 'pending' | 'recent' | 'forgetting' | 'conflicts'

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
  code: string
  /** The core's English sentence. A fallback, not the primary copy. */
  message: string
  /** The core's English remedy. Same caveat. */
  hint: string
}

/** The counts a doctor read carries alongside its issues. */
export interface DoctorCounts {
  memories: number
  vectors: number
  conflicts: number
  inbox: number
  duplicates: number
  orphans: number
}

/**
 * The console's view of a doctor read.
 *
 * `unavailable` is a third state on purpose. An empty `issues` list means the
 * doctor looked and found nothing; `unavailable` means it never looked. The
 * pane prints the first as reassurance and must not do that for the second.
 */
export interface DoctorPayload {
  status: 'ok' | 'loading' | 'unavailable'
  issues: DoctorIssue[]
  counts: DoctorCounts | null
}

export const PANEL_TABS = ['inbox', 'search', 'health', 'stats'] as const

export type PanelTab = (typeof PANEL_TABS)[number]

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

export type MutationPhase = 'idle' | 'submitting' | 'succeeded' | 'failed'

export interface MutationState {
  phase: MutationPhase
  error: PanelError | null
  startedAt: number | null
  finishedAt: number | null
}

export interface SearchPanelState {
  draftQuery: string
  submittedQuery: string
  hybrid: boolean
  results: ReadState<SearchHit[]>
}

export interface ConflictPanelState {
  list: ReadState<ConflictItem[]>
  decisions: Record<string, MutationState>
}

export type UpdatePhase = 'idle' | 'running' | 'installed' | 'current' | 'failed'

export interface UpdateProgress {
  phase: UpdatePhase
  version: string | null
  reason: string | null
}

export type RepairPhase =
  | 'sending'
  | 'sent'
  | 'running'
  | 'verifying'
  | 'failed'
  | 'mismatch'

export interface RepairEntry {
  phase: RepairPhase
  startedAt: number
  sessionId: string | null
  note?: string
  brief?: string
}

export interface PanelState {
  shell: {
    open: boolean
    activeTab: PanelTab
  }
  status: ReadState<StatusPayload>
  update: UpdateProgress
  search: SearchPanelState
  conflicts: ConflictPanelState
  previews: Partial<Record<PreviewView, ReadState<PreviewData>>>
  stats: ReadState<StatsData>
  doctor: ReadState<DoctorPayload>
  repairs: Record<string, RepairEntry>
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

export function createMutationState(): MutationState {
  return {
    phase: 'idle',
    error: null,
    startedAt: null,
    finishedAt: null,
  }
}

export function createPanelState(): PanelState {
  return {
    shell: { open: false, activeTab: 'inbox' },
    status: createReadState<StatusPayload>(),
    update: { phase: 'idle', version: null, reason: null },
    search: {
      draftQuery: '',
      submittedQuery: '',
      hybrid: false,
      results: createReadState<SearchHit[]>(),
    },
    conflicts: {
      list: createReadState<ConflictItem[]>(),
      decisions: {},
    },
    previews: {},
    stats: createReadState<StatsData>(),
    doctor: createReadState<DoctorPayload>(),
    repairs: {},
  }
}
