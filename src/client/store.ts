/**
 * dsh-unified-agent-memory — shared client state.
 *
 * The trigger (registered in `sidebar.footer.action`) and the sheet (registered
 * in `shell.overlay`) are two independent Slot occupants, so they cannot share
 * React state through a common parent. This tiny module-level store bridges
 * them: it owns the poll loop and the open/closed flag, and both occupants
 * subscribe with `useSyncExternalStore`-style semantics implemented on top of
 * `useState` + `useEffect` (React 18 is not guaranteed in the client runtime,
 * so the hook is hand-rolled from the APIs `deps.ts` already exposes).
 *
 * @module src/client/store
 */

import { useCallback, useEffect, useRef, useState } from '../deps.ts'
import { parseAutonomy } from './autonomy.ts'
import { readJson, ReadTimeout } from './read.ts'
import { normalizeSearchResults } from '../search-results.ts'
import { transitionSearch } from './search-mode.ts'
import type { SearchEvent } from './search-mode.ts'
import { createPanelState } from './types.ts'
import type { AutonomyRead, AutonomySnapshot, PanelError, PanelState, SearchHit } from './types.ts'

export const BASE_URL = '/api/dsh-unified-agent-memory'
export const AUTONOMY_URL = `${BASE_URL}/autonomy`
export const SEARCH_URL = `${BASE_URL}/search`
export const DOC_URL = `${BASE_URL}/doc`
export const POLL_INTERVAL_MS = 10000

let panel: PanelState = createPanelState()
let pollers = 0
let timer: number | null = null
let abort: AbortController | null = null
let scopeId: string | null = null
const listeners = new Set<() => void>()

function emit(): void {
  listeners.forEach(function (fn) { fn() })
}

function setPanel(next: PanelState): void {
  panel = next
  emit()
}

function panelError(code: string, message: string, retryable = true): PanelError {
  return { code, message, retryable }
}

class SnapshotFailure extends Error {
  constructor(readonly code: 'autonomy-network' | 'autonomy-http' | 'autonomy-invalid' | 'autonomy-unavailable') {
    super('自治快照读取失败')
  }
}

export async function loadAutonomy(signal?: AbortSignal): Promise<AutonomySnapshot> {
  const response = await fetch(AUTONOMY_URL, {
    method: 'GET', cache: 'no-store', headers: { Accept: 'application/json' }, signal,
  }).catch(() => {
    throw new SnapshotFailure('autonomy-network')
  })
  if (!response.ok) throw new SnapshotFailure('autonomy-http')
  const body = await response.json().catch(() => { throw new SnapshotFailure('autonomy-invalid') })
  if (signal && signal === abort?.signal && !signal.aborted) {
    const nextScope = typeof body?.scopeId === 'string' && body.scopeId ? body.scopeId : null
    // A malformed 200 without a scopeId is not a scope switch: keep the last
    // real snapshot (pollAutonomy marks it stale) instead of wiping it before
    // parseAutonomy gets a chance to reject the body.
    const hitScope = panel.search.results.data?.[0]?.scopeId
    if (nextScope !== null && scopeId !== nextScope && (scopeId !== null || panel.autonomy.source === 'live'
      || (hitScope && hitScope !== nextScope))) {
      nextSeq(searchSequence)
      const { autonomy, search } = createPanelState()
      setPanel({ ...panel, autonomy, search })
    }
    if (nextScope !== null) scopeId = nextScope
  }
  if (body?.ok === false) throw new SnapshotFailure('autonomy-unavailable')
  try {
    return parseAutonomy(body)
  } catch {
    throw new SnapshotFailure('autonomy-invalid')
  }
}

/** Read one cursor page of the activity log without disturbing polling state. */
export async function loadActivityPage(cursor?: string, signal?: AbortSignal): Promise<AutonomySnapshot> {
  const url = cursor ? `${AUTONOMY_URL}?cursor=${encodeURIComponent(cursor)}` : AUTONOMY_URL
  const body = await readJson(url, signal) as { ok?: boolean } | null
  if (body?.ok !== true) throw new Error('活动记录读取失败')
  return parseAutonomy(body)
}

function setAutonomy(autonomy: AutonomyRead): void {
  setPanel({ ...panel, autonomy })
}

async function pollAutonomy(): Promise<void> {
  const request = new AbortController()
  abort = request
  const requestedAt = Date.now()
  const timeout = window.setTimeout(() => request.abort(), POLL_INTERVAL_MS)
  setAutonomy({ ...panel.autonomy, phase: 'loading', requestedAt })
  try {
    const data = await loadAutonomy(request.signal)
    if (abort !== request) return
    request.signal.throwIfAborted()
    setAutonomy({
      phase: 'success', source: 'live', stale: false, data, error: null,
      requestedAt, receivedAt: Date.now(),
    })
  } catch (failure) {
    if (abort !== request) return
    const code = request.signal.aborted ? 'autonomy-timeout'
      : failure instanceof SnapshotFailure ? failure.code : 'autonomy-unknown'
    setAutonomy({
      ...panel.autonomy, phase: 'error', stale: panel.autonomy.source === 'live',
      error: panelError(code, '自治快照暂不可读'),
    })
  } finally {
    window.clearTimeout(timeout)
    if (abort === request) {
      abort = null
      timer = window.setTimeout(pollAutonomy, POLL_INTERVAL_MS)
    }
  }
}

function startPolling(): () => void {
  pollers += 1
  if (pollers === 1) void pollAutonomy()
  return function () {
    pollers -= 1
    if (pollers > 0) return
    if (timer !== null) { window.clearTimeout(timer); timer = null }
    abort?.abort()
    abort = null
  }
}

/** Subscribe to store changes; returns the unsubscribe function. */
export function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return function () { listeners.delete(fn) }
}

export function isOpen(): boolean { return panel.shell.open }

export function setOpen(next: boolean): void {
  if (panel.shell.open === next) return
  const search = next ? panel.search : nextSearch({ type: 'clear' }).search
  setPanel({ ...panel, shell: { open: next }, search })
}

export function current(): AutonomyRead { return panel.autonomy }

export function currentPanelState(): PanelState { return panel }

/**
 * Read the shared state from a Slot occupant.
 *
 * Polling is reference-counted: the first subscriber starts it, the last
 * unmount stops it, so the rail and the wide sidebar can both mount without
 * hitting the route twice.
 */
export function useMemoryState(): AutonomyRead {
  const [snap, setSnap] = useState<AutonomyRead>(current)
  useEffect(function () {
    const unsub = subscribe(function () { setSnap(current()) })
    const stop = startPolling()
    setSnap(current())
    return function () { unsub(); stop() }
  }, [])
  return snap
}

/** Read the shared open/closed flag. */
export function useMemoryOpen(): boolean {
  const [snap, setSnap] = useState<boolean>(isOpen)
  useEffect(function () {
    const unsub = subscribe(function () { setSnap(isOpen()) })
    setSnap(isOpen())
    return unsub
  }, [])
  return snap
}

export function usePanelState(): PanelState {
  const [snap, setSnap] = useState<PanelState>(currentPanelState)
  useEffect(function () {
    const unsub = subscribe(function () { setSnap(currentPanelState()) })
    setSnap(currentPanelState())
    return unsub
  }, [])
  return snap
}

type SearchEdit = Exclude<SearchEvent, { type: 'submit' }>

function nextSearch(event: SearchEdit) {
  const next = transitionSearch(panel.search, event)
  if (next.effect === 'dismiss-results') {
    nextSeq(searchSequence)
  }
  return next
}

export function updateSearch(event: SearchEdit) {
  const { search, effect } = nextSearch(event)
  if (search !== panel.search) setPanel({ ...panel, search })
  return effect
}

function setSearchLoading(search: PanelState['search']): void {
  setPanel({
    ...panel,
    search: { ...search, results: { ...search.results, requestedAt: Date.now() } },
  })
}

function setSearchResults(results: SearchHit[]): void {
  setPanel({
    ...panel,
    search: {
      ...panel.search,
      results: {
        ...panel.search.results,
        phase: results.length === 0 ? 'empty' : 'success',
        data: results,
        error: null,
        receivedAt: Date.now(),
      },
    },
  })
}

function setSearchError(message: string, code = 'search-unavailable'): void {
  setPanel({
    ...panel,
    search: {
      ...panel.search,
      results: {
        ...panel.search.results,
        phase: 'error',
        data: null,
        error: panelError(code, message),
        receivedAt: Date.now(),
      },
    },
  })
}

/**
 * Run a search.
 *
 * **Rejects on failure; resolves only with a real answer.** This is the whole
 * point of the function: a search that could not run and a search that found
 * nothing are different facts, and the panel renders them as different things
 * ("检查没跑起来" vs "没有匹配的记忆"). The earlier version resolved to `[]` on
 * every failure, which made the caller's `.catch` dead code — `useSearchRun`
 * sets `error` there, so `error` could never become true and a dead core was
 * indistinguishable from an empty vault. That is a lie the user cannot detect.
 *
 * A transport success is NOT a business success: the host answers 200 with
 * `{ok:false}` when the core is unavailable, so the body gate rejects too.
 */
export function rejectDocumentScope(hits: SearchHit[]): void {
  if (panel.search.results.data !== hits) return
  setSearchError('记忆库范围已变化，请重新搜索', 'scope-changed')
}

export async function runSearch(query: string, signal?: AbortSignal): Promise<SearchHit[]> {
  // Use the same fused retrieval (lexical + vectors + graph) the model tool
  // and automatic recall use. Without this flag the panel only ever ran local
  // FTS while its route was documented as hybrid search.
  const url = `${SEARCH_URL}?q=${encodeURIComponent(query)}&hybrid=1`
  const body = await readJson(url, signal) as { ok?: boolean; results?: unknown; scopeId?: string } | null
  const results = normalizeSearchResults(body?.results)
  if (body?.ok !== true || !results || (scopeId !== null && body.scopeId !== scopeId)) {
    throw new Error('search: core unavailable')
  }
  const expected = body.scopeId
  return typeof expected === 'string' && expected ? results.map(hit => ({ ...hit, scopeId: expected })) : results
}

/** A monotonic request counter; the newest token wins. */
export interface SearchSeq {
  current: number
  inFlight?: string
  controller?: AbortController
}

/** Claim the next token. Mirrors `++seq.current` inside the hook's `run`. */
export function nextSeq(seq: SearchSeq): number {
  seq.controller?.abort()
  seq.controller = undefined
  seq.inFlight = undefined
  seq.current += 1
  return seq.current
}

/** True when `mine` has not been superseded by a newer `run`. */
export function isCurrentSearch(seq: SearchSeq, mine: number): boolean {
  return mine === seq.current
}

/**
 * The body of `useSearch.run`, lifted out of the hook so the production path is
 * directly testable (there is no renderer in this repo, so the hook itself
 * cannot be mounted).
 *
 * `useSearch` passes its three `useState` setters and a `useRef({current:0})`
 * cell. The seq MUST survive across `run()` calls — that is the whole point. An
 * earlier revision allocated a fresh `{current:0}` per call, so every call saw
 * `mine === seq.current` and the guard could never fire: a slow older response
 * silently overwrote the newest results. Sharing one seq across calls is what
 * makes "the newer run wins" true, and it is exactly what this function does.
 */
export function useSearchRun(
  setResults: (hits: SearchHit[]) => void,
  setBusy: (busy: boolean, query?: string) => void,
  setError: (error: boolean, timedOut?: boolean) => void,
  seq: SearchSeq = { current: 0 },
): (query: string) => void {
  return function (query: string) {
    if (seq.inFlight === query) return
    const mine = nextSeq(seq)
    const controller = new AbortController()
    seq.controller = controller
    seq.inFlight = query
    setBusy(true, query)
    setError(false)
    runSearch(query, controller.signal)
      .then(function (hits) {
        // A slower earlier run must not overwrite a newer one's results.
        if (!isCurrentSearch(seq, mine)) return
        setResults(hits)
      })
      .catch(function (failure) {
        if (!isCurrentSearch(seq, mine)) return
        if (failure instanceof ReadTimeout) setError(true, true)
        else setError(true)
      })
      .finally(function () {
        if (!isCurrentSearch(seq, mine)) return
        seq.inFlight = undefined
        seq.controller = undefined
        setBusy(false)
      })
  }
}

const searchSequence: SearchSeq = { current: 0 }

export function useSearch(): {
  state: PanelState['search']
  submit: () => void
} {
  const snapshot = usePanelState()
  const seq = useRef<SearchSeq>(searchSequence)

  const submit = useCallback(function () {
    const { search, effect } = transitionSearch(panel.search, { type: 'submit' })
    if (effect !== 'submit') return
    const run = useSearchRun(
      setSearchResults,
      function (busy) { if (busy) setSearchLoading(search) },
      function (failed, timedOut) {
        if (timedOut) setSearchError('搜索超时，请按回车重试', 'search-timeout')
        else if (failed) setSearchError('搜索暂不可用')
      },
      seq.current,
    )
    run(search.submittedQuery)
  }, [])

  return { state: snapshot.search, submit }
}

// ── Doc (one canonical note, opened from search) ────────────────────

/**
 * Read one canonical note, by the file name a search hit reported.
 *
 * The submission inbox route reads a different namespace and refuses a
 * canonical note, which is right for the queue and useless for a search result.
 * `/doc` wraps the core's `show`, which is the reader for `50-Agent-Context`.
 *
 * `path` is returned as well as the body: the panel can display text but cannot
 * hand a file to the user's editor, so the location is the part that lets them
 * finish the job themselves.
 *
 * The route carries the core's `reason` through, so a refused name
 * (`invalid-name`), a note that is gone (`not-found`) and a dead core
 * (`unavailable`) stay three different sentences.
 */
export async function loadDoc(
  name: string,
  expectedScope: string | undefined,
  signal?: AbortSignal,
): Promise<{ ok: boolean; body: string | null; path: string | null; reason: string | null }> {
  const mismatch = { ok: false, body: null, path: null, reason: 'scope_changed' }
  if (!expectedScope || (scopeId !== null && expectedScope !== scopeId)) return mismatch
  try {
    const url = `${DOC_URL}?name=${encodeURIComponent(name)}&scopeId=${encodeURIComponent(expectedScope)}`
    const body = await readJson(url, signal) as
      { ok?: boolean; body?: unknown; path?: unknown; reason?: unknown; scopeId?: unknown } | null
    if ((scopeId !== null && expectedScope !== scopeId) || body?.scopeId !== expectedScope
      || body.reason === 'scope_changed') return mismatch
    if (!body || body.ok !== true || typeof body.body !== 'string') {
      return {
        ok: false,
        body: null,
        path: null,
        reason: typeof body?.reason === 'string' ? body.reason : 'unavailable',
      }
    }
    return {
      ok: true,
      body: body.body,
      path: typeof body.path === 'string' ? body.path : null,
      reason: null,
    }
  } catch (failure) {
    return { ok: false, body: null, path: null, reason: failure instanceof ReadTimeout ? 'timeout' : 'unavailable' }
  }
}
