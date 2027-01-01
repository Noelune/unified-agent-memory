import { setImmediate } from 'node:timers/promises'
import { expect, it, onTestFinished, vi } from 'vitest'
import { createAutonomyMock } from '../src/client/types.ts'

async function createReader() {
  const state: unknown[] = []
  const effects: { deps: unknown[], cleanup: void | (() => void) }[] = []
  let cursor = 0

  function useState(initial: unknown) {
    const slot = cursor++
    if (!(slot in state)) state[slot] = typeof initial === 'function' ? initial() : initial
    return [state[slot], function (next: unknown) {
      state[slot] = typeof next === 'function' ? next(state[slot]) : next
    }] as const
  }

  vi.doMock('../src/deps.ts', () => ({
    useState,
    useRef: (current: unknown) => useState({ current })[0],
    useEffect(run: () => void | (() => void), deps: unknown[]) {
      const slot = cursor++
      const previous = effects[slot]
      if (previous && deps.length === previous.deps.length &&
          deps.every((dep, index) => Object.is(dep, previous.deps[index]))) return
      previous?.cleanup?.()
      effects[slot] = { deps, cleanup: run() }
    },
  }))

  function unmount() {
    effects.forEach(effect => effect.cleanup?.())
    effects.length = state.length = 0
  }

  onTestFinished(() => {
    unmount()
    vi.unstubAllGlobals()
    vi.doUnmock('../src/deps.ts')
    vi.resetModules()
  })

  const store = await import('../src/client/store.ts')
  const request = vi.fn<typeof fetch>()
  vi.stubGlobal('fetch', request)
  vi.stubGlobal('window', { setTimeout, clearTimeout })

  function render() {
    cursor = 0
    return store.useMemoryState()
  }

  return { render, request, unmount }
}

it('uses only the null mock until a real snapshot is available, then revalidates on remount', async () => {
  const { render, request, unmount } = await createReader()
  const snapshot = { ...createAutonomyMock(), batchId: 'first', activity: [], anomalies: [] }
  request.mockResolvedValueOnce(new Response(null, { status: 404 }))
    .mockResolvedValueOnce(Response.json(snapshot))
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(Response.json({ ...snapshot, batchId: 'second' }))

  expect(render()).toMatchObject({ source: 'mock', receivedAt: null, data: createAutonomyMock() })
  await setImmediate()
  expect(render()).toMatchObject({
    source: 'mock', phase: 'error', stale: false, receivedAt: null, data: createAutonomyMock(),
    error: { code: 'autonomy-http', retryable: true },
  })
  expect(request).toHaveBeenCalledTimes(1)
  unmount()

  render()
  await setImmediate()
  const last = render()
  expect(last).toMatchObject({ source: 'live', data: snapshot, error: null, stale: false })
  unmount()

  expect(render().data).toBe(last.data)
  await setImmediate()
  expect(render()).toMatchObject({
    source: 'live', phase: 'error', data: snapshot, receivedAt: last.receivedAt, stale: true,
    error: { code: 'autonomy-network', retryable: true },
  })
  unmount()

  render()
  expect(render()).toMatchObject({ phase: 'loading', stale: true, data: snapshot })
  await setImmediate()
  expect(render()).toMatchObject({ data: { batchId: 'second' }, phase: 'success', stale: false })
  expect(request).toHaveBeenCalledTimes(4)
})
