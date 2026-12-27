import { setImmediate } from 'node:timers/promises'
import { expect, it, onTestFinished, vi } from 'vitest'

async function createConsoleReads(items: { key: string }[], tab: 'search' | 'health' = 'search') {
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
  store.setActiveTab(tab)
  const data = { daily: [], access: [], types: [], importance: [], top: [], span: {}, totals: {} }
  const stats = vi.fn(async () => Response.json({ ok: true, data }))
  const conflicts = vi.fn(async () => Response.json({ ok: true, items }))
  const doctor = vi.fn(async () => Response.json({ status: 'ok', issues: [], counts: {} }))
  vi.stubGlobal('fetch', (url: string) => {
    if (url === store.STATS_URL) return stats()
    if (url === store.DOCTOR_URL) return doctor()
    if (url.startsWith(`${store.PREVIEW_URL}?view=conflicts`)) return conflicts()
    throw new Error('Unexpected console request')
  })

  function render() {
    cursor = 0
    return { stats: store.useStats(), conflicts: store.useConflicts() }
  }

  function renderHealth() {
    return { ...render(), doctor: store.useDoctor() }
  }

  function takeCounts() {
    const counts = { conflicts: conflicts.mock.calls.length, stats: stats.mock.calls.length }
    conflicts.mockClear()
    stats.mockClear()
    return counts
  }

  return { render, renderHealth, unmount, takeCounts, conflicts, stats, doctor, store, data }
}

it.each([0, 1])('reuses successful console reads with %i conflicts until manual refresh', async count => {
  const panel = await createConsoleReads(count ? [{ key: 'first' }] : [])
  const first = panel.render()
  expect(first.stats.status).toBe('loading')
  expect(first.conflicts.busy).toBe(true)
  await setImmediate()
  expect(panel.takeCounts()).toEqual({ conflicts: 1, stats: 1 })
  panel.unmount()

  const second = panel.render()
  await setImmediate()
  expect(second.stats.status).toBe('ok')
  expect(second.conflicts.items).toHaveLength(count)
  expect(panel.takeCounts()).toEqual({ conflicts: 0, stats: 0 })

  second.conflicts.reload()
  expect(panel.render().conflicts.busy).toBe(true)
  await setImmediate()
  expect(panel.takeCounts()).toEqual({ conflicts: 1, stats: 0 })

  second.stats.reload()
  expect(panel.render().stats.status).toBe('loading')
  await setImmediate()
  expect(panel.takeCounts()).toEqual({ conflicts: 0, stats: 1 })
})

it.each(['conflicts', 'stats'] as const)('retries only the failed %s read on remount', async failed => {
  const panel = await createConsoleReads([])
  panel[failed].mockRejectedValueOnce(new Error('offline'))
  panel.render()
  await setImmediate()
  expect(panel.takeCounts()).toEqual({ conflicts: 1, stats: 1 })
  panel.unmount()

  panel.render()
  await setImmediate()
  expect(panel.takeCounts()).toEqual({ conflicts: 0, stats: 0, [failed]: 1 })
  const recovered = panel.render()
  expect(recovered.stats.status).toBe('ok')
  expect(recovered.conflicts.items).toEqual([])
})

it.each([
  ['conflicts', 'success'], ['stats', 'success'], ['doctor', 'success'],
  ['conflicts', 'error'], ['stats', 'error'], ['doctor', 'error'],
] as const)('publishes loading once per %s refresh after %s', async (target, previous) => {
  const panel = await createConsoleReads([{ key: 'old' }], 'health')
  const request = panel[target]
  if (previous === 'error') request.mockRejectedValueOnce(new Error('offline'))
  function phase() {
    const state = panel.store.currentPanelState()
    return target === 'conflicts' ? state.conflicts.list.phase : state[target].phase
  }
  panel.renderHealth()
  await setImmediate()
  const ready = panel.renderHealth()
  expect(phase()).toBe(previous)
  expect(request).toHaveBeenCalledTimes(1)
  const fresh = {
    conflicts: { ok: true, items: [{ key: 'fresh' }] },
    stats: { ok: true, data: { ...panel.data, totals: { accesses: 17 } } },
    doctor: { status: 'ok', issues: [], counts: { memories: 23 } },
  }
  request.mockClear().mockResolvedValueOnce(Response.json(fresh[target]))
  const phases: string[] = []
  const unsubscribe = panel.store.subscribe(() => { phases.push(phase()) })
  ready[target].reload()
  expect(phases).toEqual(['loading'])
  panel.renderHealth()
  await setImmediate()
  unsubscribe()
  expect(phases).toEqual(['loading', 'success'])
  expect(request).toHaveBeenCalledTimes(1)
  const result = panel.renderHealth()
  if (target === 'conflicts') expect(result.conflicts.items?.map(item => item.key)).toEqual(['fresh'])
  if (target === 'stats') expect(result.stats.data?.totals.accesses).toBe(17)
  if (target === 'doctor') expect(result.doctor.counts?.memories).toBe(23)
})
