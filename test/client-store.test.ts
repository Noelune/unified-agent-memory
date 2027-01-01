import { afterEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import {
  AUTONOMY_URL, currentPanelState, isCurrentSearch, loadActivityPage, loadAutonomy, loadDoc, nextSeq, runSearch, useSearchRun,
} from '../src/client/store.ts'
import { READ_TIMEOUT_MS, ReadTimeout } from '../src/client/read.ts'
import { createAutonomyMock } from '../src/client/types.ts'

const SRC = readFileSync(new URL('../src/client/store.ts', import.meta.url), 'utf8')

type Reply = { ok?: boolean; status?: number; body?: unknown; throws?: boolean }

const calls: { url: string; init: RequestInit | undefined }[] = []

function stubFetch(...replies: (Reply | (() => Promise<Reply>))[]): void {
  calls.length = 0
  let i = 0
  vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    const reply = replies[Math.min(i++, replies.length - 1)]
    // The awaited value is what carries the distinction: a thunk stays a
    // function after `await`, a reply object does not. Inspecting the promise
    // itself would see the wrapping function every time.
    return Promise.resolve().then(() => reply).then(async (raw) => {
      const r: Reply = typeof raw === 'function' ? await (raw as () => Promise<Reply>)() : raw
      if (r.throws) throw new TypeError('network down')
      return {
        ok: (r.status ?? 200) < 400,
        status: r.status ?? 200,
        json: async () => r.body,
      } as unknown as Response
    })
  })
}

const hit = (doc: string) => ({ doc, title: doc, snippet: 's' })

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('read-only autonomy transport', () => {
  it('reads the direct snapshot without caching, mutating, or requesting secondary feeds', async () => {
    const snapshot = { ...createAutonomyMock(), batchId: 'batch-1', activity: [], anomalies: [] }
    stubFetch({ body: snapshot })
    const controller = new AbortController()
    expect(AUTONOMY_URL).toBe('/api/dsh-unified-agent-memory/autonomy')
    await expect(loadAutonomy(controller.signal)).resolves.toEqual(snapshot)
    expect(calls).toEqual([{ url: AUTONOMY_URL, init: {
      method: 'GET', signal: controller.signal, headers: { Accept: 'application/json' }, cache: 'no-store',
    } }])
  })

  it.each([
    { throws: true }, { status: 503, body: createAutonomyMock() },
    { body: { ...createAutonomyMock(), ok: false } }, { body: null }, { body: { ok: true } },
  ])('rejects unavailable snapshots instead of committing a successful mock: %j', async reply => {
    stubFetch(reply)
    await expect(loadAutonomy()).rejects.toThrow()
    expect(calls).toHaveLength(1)
  })

  it('does not expose workbench state or any processing path', () => {
    expect(Object.keys(currentPanelState()).sort()).toEqual(['autonomy', 'search', 'shell'])
    expect(SRC).not.toMatch(/\/(?:preview|status|doctor|stats|decide|update)\b|\b(?:POST|sendBrief|buildRepairPrompt)\b/)
    expect(SRC).not.toMatch(/from\s+['"]react['"]/)
  })
})

describe('runSearch', () => {
  it('returns hits when the host answers ok', async () => {
    stubFetch({ body: { ok: true, count: 1, results: [hit('a.md')] } })
    await expect(runSearch('记忆')).resolves.toEqual([hit('a.md')])
    expect(calls[0].url).toBe('/api/dsh-unified-agent-memory/search?q=%E8%AE%B0%E5%BF%86&hybrid=1')
    expect(calls[0].init?.cache).toBe('no-store')
  })

  it('accepts a hybrid hit (line field) and normalises it to snippet', async () => {
    stubFetch({ body: { ok: true, count: 1, results: [{ doc: 'a.md', title: 'A', line: '匹配行', score: 0.9 }] } })
    await expect(runSearch('记忆')).resolves.toEqual([{ doc: 'a.md', title: 'A', snippet: '匹配行' }])
  })

  it('REJECTS a 200 with ok:false rather than reporting an empty result', async () => {
    // The core half reports an unavailable vault this way. A transport-level
    // success is not a business success, and — the point this test exists for —
    // a search that could not run must not RESOLVE, because `useSearchRun` sets
    // `error` in its `.catch`. Resolving here would make that catch dead code
    // and a dead core would render as "没有匹配的记忆".
    //
    // The payload MUST carry a non-empty `results`: with `results: []` the
    // assertion holds even after the `body.ok` gate is deleted, so it proves
    // nothing. A populated payload is what makes the gate observable — drop the
    // gate and `leaked.md` surfaces instead of the rejection.
    stubFetch({ status: 200, body: { ok: false, count: 1, results: [hit('leaked.md')] } })
    await expect(runSearch('x')).rejects.toThrow(/core unavailable/)
  })

  it('REJECTS when the route is unreachable, so failure is distinguishable from empty', async () => {
    // The whole reason `runSearch` rejects: "the search never ran" and "the
    // search found nothing" are different facts and the panel words them
    // differently ("检查没跑起来" vs "没有匹配的记忆"). Resolving `[]` here is the
    // lie this signature exists to prevent.
    stubFetch({ throws: true })
    await expect(runSearch('x')).rejects.toThrow()
  })

  it('REJECTS a 200 whose body is missing the results array', async () => {
    // A truncated body is not an empty vault. Without this the `!Array.isArray`
    // half of the body gate is untested.
    stubFetch({ status: 200, body: { ok: true } })
    await expect(runSearch('x')).rejects.toThrow(/core unavailable/)
  })

  it('delivers a REAL empty result when the host answers ok with no hits', async () => {
    // The other half of the distinction: this one must resolve, or the panel
    // can never say "没有匹配的记忆".
    stubFetch({ status: 200, body: { ok: true, count: 0, results: [] } })
    await expect(runSearch('x')).resolves.toEqual([])
  })
})

describe('loadDoc', () => {
  it('never reads a hit without a known scope and discards a mismatched reply', async () => {
    stubFetch({ body: { ok: true, scopeId: 'other', path: 'other path', body: 'other contents' } })
    const refusal = { ok: false, body: null, path: null, reason: 'scope_changed' }
    expect(await loadDoc('note.md', undefined)).toEqual(refusal)
    expect(calls).toHaveLength(0)
    expect(await loadDoc('note.md', 'expected')).toEqual(refusal)
    expect(calls).toHaveLength(1)
  })

  it('returns body AND path, and encodes the name into the query', async () => {
    stubFetch({ body: {
      ok: true, scopeId: 'scope', name: 'a b.md', path: '/vault/50-Agent-Context/a b.md',
      body: '# 标题\n正文', reason: null, untrusted: true,
    } })
    await expect(loadDoc('a b.md', 'scope')).resolves.toEqual({
      ok: true, body: '# 标题\n正文', path: '/vault/50-Agent-Context/a b.md', reason: null,
    })
    expect(calls[0].url).toBe('/api/dsh-unified-agent-memory/doc?name=a%20b.md&scopeId=scope')
  })

  it('reads /doc, never /note', async () => {
    // `/note` reads the submission inbox and refuses a canonical note. Pointing
    // this at it would make every opened search hit fail with `outside-inbox`.
    stubFetch({ body: { ok: true, scopeId: 'scope', name: 'a.md', path: '/p', body: 'x' } })
    await loadDoc('a.md', 'scope')
    expect(calls[0].url.startsWith('/api/dsh-unified-agent-memory/doc?')).toBe(true)
  })

  it.each(['not-found', 'invalid-name'])('keeps the refusal reason %s', async (reason) => {
    stubFetch({ body: { ok: false, scopeId: 'scope', reason } })
    expect(await loadDoc('x.md', 'scope')).toEqual({ ok: false, body: null, path: null, reason })
  })

  it('treats ok:true with a null body as a refusal, keeping the reason', async () => {
    // The core answers `ok:true, body:null, reason:'not-found'` so a miss exits
    // 0 and the reason survives. A client that gated on `ok` alone would show an
    // empty document for a note that does not exist.
    stubFetch({ body: { ok: true, scopeId: 'scope', name: null, path: null, body: null, reason: 'not-found' } })
    await expect(loadDoc('gone.md', 'scope')).resolves.toEqual({
      ok: false, body: null, path: null, reason: 'not-found',
    })
  })

  it('keeps a transport failure distinct from a missing note', async () => {
    stubFetch({ throws: true })
    await expect(loadDoc('a.md', 'scope')).resolves.toEqual({
      ok: false, body: null, path: null, reason: 'unavailable',
    })
  })

  it('does not trust a success-shaped body on an HTTP error', async () => {
    stubFetch({ status: 500, body: { ok: true, body: 'stale', path: '/old' } })
    await expect(loadDoc('a.md', 'scope')).resolves.toEqual({
      ok: false, body: null, path: null, reason: 'unavailable',
    })
  })

  it('reports a missing path as null rather than inventing one', async () => {
    stubFetch({ body: { ok: true, scopeId: 'scope', name: 'a.md', body: 'x' } })
    const got = await loadDoc('a.md', 'scope')
    expect(got.ok).toBe(true)
    expect(got.path).toBeNull()
  })
})

describe('read deadlines', () => {
  afterEach(() => vi.useRealTimers())

  it('bounds both pending page requests and pending document bodies, then allows manual retries', async () => {
    vi.useFakeTimers()
    const pending = Promise.withResolvers<Response>()
    const request = vi.fn<typeof fetch>().mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({ ok: true, json: () => new Promise(() => {}) } as Response)
      .mockResolvedValueOnce(Response.json({ ok: true, activity: [] }))
      .mockResolvedValueOnce(Response.json({ ok: true, scopeId: 'scope', body: 'fresh' }))
    vi.stubGlobal('fetch', request)
    const page = expect(loadActivityPage('more')).rejects.toBeInstanceOf(ReadTimeout)
    const document = loadDoc('note.md', 'scope')
    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS)
    await page
    expect(await document).toMatchObject({ ok: false, reason: 'timeout', body: null })
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls.every(([, init]) => init?.signal?.aborted)).toBe(true)
    expect((await loadActivityPage('more')).activity).toEqual([])
    expect(await loadDoc('note.md', 'scope')).toMatchObject({ ok: true, body: 'fresh' })
    pending.resolve(Response.json({ ok: true, activity: null }))
    expect(vi.getTimerCount()).toBe(0)
  })

  it('cancels a superseded read and clears its timer even when the transport ignores abort', async () => {
    vi.useFakeTimers()
    const controller = new AbortController()
    stubFetch(() => new Promise(() => {}))
    const pending = loadActivityPage('next', controller.signal)
    controller.abort()
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
    expect(calls[0].init?.signal?.aborted).toBe(true)
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('search race guard', () => {
  it('keeps only the newest sequence token current', () => {
    const seq = { current: 0 }
    const first = nextSeq(seq)
    expect(isCurrentSearch(seq, first)).toBe(true)
    const second = nextSeq(seq)
    expect(isCurrentSearch(seq, first)).toBe(false) // the slow older request
    expect(isCurrentSearch(seq, second)).toBe(true)
  })
})

describe('useSearch concurrency across separate run() calls (production path)', () => {
  it('does not clear a newer success when an older request fails', async () => {
    let release: (reply: Reply) => void = () => {}
    const slow = new Promise<Reply>(resolve => { release = resolve })
    stubFetch(() => slow, { body: { ok: true, results: [hit('new.md')] } })
    const results = vi.fn()
    const failure = vi.fn()
    const run = useSearchRun(results, vi.fn(), failure)
    run('old')
    run('new')
    await vi.waitFor(() => expect(results).toHaveBeenCalledWith([hit('new.md')]))
    release({ throws: true })
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(results).toHaveBeenCalledOnce()
    expect(failure).not.toHaveBeenCalledWith(true)
  })

  // Why this test exists: the hook's guard used to be dead on the production
  // path. `run()` allocated a FRESH `seq = {current:0}` on every call and asked
  // about a SINGLE-element array, so `mine = 1` always equalled `seq.current = 1`
  // and the "is it still current?" check was vacuously true. Two overlapping
  // `run()` calls therefore could not see each other, and a slow older response
  // overwrote the newer result. Replacing the hook's `apply` with a no-op left
  // the whole suite green — the production guard was untested.
  //
  // This test drives the REAL production path (`useSearchRun`, the same closure
  // `useSearch.run` executes) with real `runSearch` and only `fetch` stubbed. It
  // asserts the cross-call property the guard exists for: state must end on the
  // NEWEST result even though the OLDEST request settles LAST.
  it.each([
    { outcome: 'success', body: { ok: true, results: [hit('old.md')] } },
    { outcome: 'failure', body: { ok: false } },
  ])('ignores a stale $outcome after the newer run succeeds', async ({ body }) => {
    let releaseSlow!: () => void
    const slow = new Promise<void>(resolve => { releaseSlow = resolve })
    stubFetch(async () => {
      await slow
      return { body }
    }, { body: { ok: true, results: [hit('new.md')] } })

    const setResults = vi.fn()
    const setBusy = vi.fn()
    const setError = vi.fn()
    const run = useSearchRun(setResults, setBusy, setError)
    run('old')
    run('new')
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(setResults).toHaveBeenCalledWith([hit('new.md')])
    expect(setBusy).toHaveBeenLastCalledWith(false)

    releaseSlow()
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(setResults).toHaveBeenCalledTimes(1)
    expect(setError).not.toHaveBeenCalledWith(true)
    expect(setBusy).toHaveBeenLastCalledWith(false)
  })

  it('keeps busy true until the newest run settles, not the stale one', async () => {
    let releaseSlow: (r: Reply) => void = () => {}
    const slow = new Promise<Reply>((resolve) => { releaseSlow = resolve })
    stubFetch(() => slow, { body: { ok: true, results: [hit('new.md')] } })

    const busyLog: boolean[] = []
    const run = useSearchRun(() => {}, (next) => { busyLog.push(next) }, () => {})

    run('old')
    run('new')
    await new Promise((r) => setTimeout(r, 20))
    // The newer run has settled, so the spinner is off even though the stale
    // request is still in flight. A dead guard would flip busy on the stale
    // settle (or leave it stuck).
    expect(busyLog[busyLog.length - 1]).toBe(false)

    releaseSlow({ body: { ok: true, results: [hit('old.md')] } })
    await new Promise((r) => setTimeout(r, 20))
    // A stale settle must not restart the spinner.
    expect(busyLog[busyLog.length - 1]).toBe(false)
  })

  it('does not send the same search twice while it is in flight', async () => {
    let release: (r: Reply) => void = () => {}
    const pending = new Promise<Reply>((resolve) => { release = resolve })
    stubFetch(() => pending)

    const run = useSearchRun(() => {}, () => {}, () => {})
    run('same')
    run('same')
    expect(calls).toHaveLength(1)

    release({ body: { ok: true, results: [] } })
    await new Promise((resolve) => setTimeout(resolve, 20))
  })
})

describe('useSearch delegates its guard to the shared path', () => {
  // The hook cannot be mounted here (no renderer, by design), so instead of
  // re-testing the guard we pin the one property that makes the mountable
  // guard reachable: the hook's `submit` must route through `useSearchRun` —
  // the shared body the concurrency tests above drive — and must hand it a
  // PERSISTENT seq cell rather than a fresh per-call literal. Re-inlining the
  // guard, or re-introducing a per-call `{current:0}`, breaks this.
  const hookBody = (): string => {
    const start = SRC.indexOf('export function useSearch(')
    expect(start, 'useSearch not found').toBeGreaterThan(-1)
    return SRC.slice(start, SRC.indexOf('\n}\n', SRC.indexOf('  return { state:', start)))
  }

  it('routes the hook run through the shared body, not a private guard copy', () => {
    const body = hookBody()
    // The single-source-of-truth call the hook must make.
    expect(body).toMatch(/useSearchRun\s*\(/)
    // The private re-inlined guard must be gone: the hook may not test the
    // sequence itself.
    expect(body).not.toMatch(/isCurrentSearch\s*\(/)
    expect(body).not.toMatch(/nextSeq\s*\(/)
  })

  it('keeps one search sequence across hook remounts and passes it to the runner', () => {
    const body = hookBody()
    const beforeHook = SRC.slice(0, SRC.indexOf('export function useSearch('))
    expect(beforeHook).toMatch(/^const searchSequence: SearchSeq = \{ current: 0 \}/m)
    expect(body).toMatch(/const seq = useRef<SearchSeq>\(searchSequence\)/)
    expect(body).toMatch(/useSearchRun\([\s\S]*?seq\.current,/)
  })
})
