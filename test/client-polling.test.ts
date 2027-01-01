import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from '../src/deps.ts'
import { MemoryPanel, MemoryTrigger } from '../src/client/Panel.tsx'
import { AUTONOMY_URL, current, currentPanelState, loadActivityPage, loadDoc, POLL_INTERVAL_MS, runSearch, setOpen, updateSearch } from '../src/client/store.ts'
import { createAutonomyMock } from '../src/client/types.ts'

vi.mock('../src/deps.ts', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/deps.ts')>()),
  useEffect: vi.fn(),
  useRef: (current: unknown) => ({ current }),
  useState: (initial: unknown) => [typeof initial === 'function' ? initial() : initial, vi.fn()],
}))

const mounted: Array<() => void> = []

function mount(render: () => unknown) {
  const disposers: Array<() => void> = []
  vi.mocked(useEffect).mockImplementation((effect) => {
    const dispose = effect()
    if (typeof dispose === 'function') disposers.push(dispose)
  })
  render()
  const unmount = () => disposers.splice(0).forEach(dispose => dispose())
  mounted.push(unmount)
  return unmount
}

describe('panel autonomy polling', () => {
  const request = vi.fn<typeof fetch>()
  const snapshot = { ...createAutonomyMock(), batchId: 'new', activity: [], anomalies: [] }

  beforeEach(() => {
    vi.useFakeTimers()
    request.mockReset().mockImplementation(async () => Response.json(snapshot))
    vi.stubGlobal('fetch', request)
    vi.stubGlobal('window', { setTimeout, clearTimeout })
  })

  afterEach(() => {
    mounted.splice(0).forEach(unmount => unmount())
    setOpen(false)
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('reads restart and positionless activity pages without changing the polling snapshot', async () => {
    const before = current()
    request.mockImplementation(async () => Response.json({ ok: true, activity: [] }))
    await loadActivityPage('position/1')
    await loadActivityPage()
    expect(request.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      [AUTONOMY_URL + '?cursor=position%2F1', 'GET'], [AUTONOMY_URL, 'GET'],
    ])
    expect(current()).toBe(before)
  })

  it('classifies read failures without exposing response details and automatically recovers', async () => {
    request.mockRejectedValueOnce(new Error('internal detail'))
      .mockResolvedValueOnce(new Response('', { status: 503 }))
      .mockResolvedValueOnce(new Response('broken'))
      .mockResolvedValueOnce(Response.json({ activity: 42 }))
      .mockResolvedValueOnce(Response.json({ ok: false }))
    setOpen(true)
    mount(MemoryPanel)
    await vi.advanceTimersByTimeAsync(0)
    for (const code of ['autonomy-network', 'autonomy-http', 'autonomy-invalid', 'autonomy-invalid', 'autonomy-unavailable']) {
      expect(current().error).toMatchObject({ code, message: '自治快照暂不可读', retryable: true })
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    }
    expect(current()).toMatchObject({ phase: 'success', error: null, stale: false })
  })

  it('keeps the sidebar passive and shares one loop until the last open panel unmounts', async () => {
    mount(() => MemoryTrigger({ wide: true }))
    mount(() => MemoryTrigger({ wide: false }))
    await vi.advanceTimersByTimeAsync(4 * POLL_INTERVAL_MS)
    expect(request).not.toHaveBeenCalled()

    setOpen(true)
    const closeFirst = mount(MemoryPanel)
    const closeLast = mount(MemoryPanel)
    expect(request).toHaveBeenCalledExactlyOnceWith(AUTONOMY_URL, expect.objectContaining({ method: 'GET', cache: 'no-store' }))
    closeFirst()
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(request).toHaveBeenCalledTimes(2)
    setOpen(false)
    closeLast()
    await vi.advanceTimersByTimeAsync(4 * POLL_INTERVAL_MS)
    expect(request).toHaveBeenCalledTimes(2)
    expect(current().data).toEqual(snapshot)
  })

  it('drops cached readings and late search hits when the new scope has no usable snapshot', async () => {
    const pending = Promise.withResolvers<Response>()
    const pendingDoc = Promise.withResolvers<Response>()
    request.mockResolvedValueOnce(Response.json({ ...snapshot, ok: true, scopeId: 'first' }))
      .mockReturnValueOnce(pending.promise)
      .mockReturnValueOnce(pendingDoc.promise)
      .mockResolvedValueOnce(Response.json({ ok: false, scopeId: 'second' }))
    setOpen(true)
    mount(MemoryPanel)
    await vi.advanceTimersByTimeAsync(0)
    expect(current().data.batchId).toBe('new')
    updateSearch({ type: 'input', value: 'note' })
    await vi.advanceTimersByTimeAsync(1)
    const oldSearch = runSearch('note')
    const oldDoc = loadDoc('a.md', 'first')
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS - 1)
    expect(current().phase).toBe('error')
    expect(current().data.batchId).toBeNull()
    expect(currentPanelState().search.draftQuery).toBe('')
    pending.resolve(Response.json({ ok: true, scopeId: 'first', results: [{ doc: 'a.md', title: 'a', snippet: '' }] }))
    pendingDoc.resolve(Response.json({ ok: true, scopeId: 'first', body: 'old', path: 'a.md' }))
    await expect(oldSearch).rejects.toThrow()
    const rejected = { ok: false, reason: 'scope_changed', body: null, path: null }
    expect(await oldDoc).toEqual(rejected)
    expect(await loadDoc('a.md', 'first')).toEqual(rejected)
    expect(request).toHaveBeenCalledTimes(4)
  })

  it('aborts a pending poll and ignores its late response after reopening', async () => {
    let finish!: (response: Response) => void
    request.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    mount(() => MemoryTrigger({}))
    setOpen(true)
    const close = mount(MemoryPanel)
    const signal = request.mock.calls[0][1]?.signal
    setOpen(false)
    close()
    expect(signal?.aborted).toBe(true)
    setOpen(true)
    const closeAgain = mount(MemoryPanel)
    expect(request).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(0)
    finish(Response.json({ ...snapshot, batchId: 'old' }))
    await vi.advanceTimersByTimeAsync(0)
    expect(current().data.batchId).toBe('new')
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(request).toHaveBeenCalledTimes(3)
    closeAgain()
  })

  it('preserves the actual last read across malformed responses, HTTP and network failures until recovery', async () => {
    const previous = {
      ...snapshot, generatedAt: '2026-12-24T10:00:00Z', batchId: 'previous',
      anomalies: [{ code: 'gap', impact: '归档缺口', since: null, action: null, verdict: null }],
    }
    request.mockResolvedValueOnce(Response.json(previous))
      .mockResolvedValueOnce(Response.json({ ...snapshot, anomalies: {} }))
      .mockResolvedValueOnce(new Response('not json'))
      .mockResolvedValueOnce(Response.json(snapshot, { status: 503 }))
      .mockRejectedValueOnce(new Error('offline'))
    mount(MemoryPanel)
    await vi.advanceTimersByTimeAsync(0)
    const last = current()
    expect(last).toMatchObject({ data: previous, phase: 'success', source: 'live', receivedAt: Date.now(), stale: false })
    for (let attempt = 1; attempt <= 4; attempt++) {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
      expect(current()).toMatchObject({ phase: 'error', source: 'live', stale: true, receivedAt: last.receivedAt })
      expect(current().data).toBe(last.data)
    }
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(current()).toEqual({
      data: snapshot, phase: 'success', source: 'live', stale: false, error: null,
      receivedAt: Date.now(), requestedAt: Date.now(),
    })
    expect(request).toHaveBeenCalledTimes(6)
    for (const [url, options] of request.mock.calls) {
      expect(url).toBe(AUTONOMY_URL)
      expect(options?.method).toBe('GET')
    }
  })

  it('times out a stalled request without overlapping polls and resumes automatically', async () => {
    request.mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
      init!.signal!.addEventListener('abort', () => reject(init!.signal!.reason))
    }))
    mount(MemoryPanel)
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(current().phase).toBe('error')
    expect(current().error?.code).toBe('autonomy-timeout')
    expect(request).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(current().phase).toBe('success')
    expect(request).toHaveBeenCalledTimes(2)
  })
})
