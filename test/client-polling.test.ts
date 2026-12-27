import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from '../src/deps.ts'
import { MemoryPanel, MemoryTrigger } from '../src/client/Panel.tsx'
import { current, POLL_INTERVAL_MS, setOpen, STATUS_URL } from '../src/client/store.ts'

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

describe('panel status polling', () => {
  const fetchStatus = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.useFakeTimers()
    fetchStatus.mockReset().mockImplementation(async () => Response.json({ ok: true, version: '2' }))
    vi.stubGlobal('window', { fetch: fetchStatus, setTimeout, clearTimeout })
  })

  afterEach(() => {
    mounted.splice(0).forEach(unmount => unmount())
    setOpen(false)
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('keeps the sidebar passive and shares one loop until the last open panel unmounts', async () => {
    mount(() => MemoryTrigger({ wide: true }))
    mount(() => MemoryTrigger({ wide: false }))
    await vi.advanceTimersByTimeAsync(4 * POLL_INTERVAL_MS)
    expect(fetchStatus).not.toHaveBeenCalled()

    setOpen(true)
    const closeFirst = mount(MemoryPanel)
    const closeLast = mount(MemoryPanel)
    expect(fetchStatus).toHaveBeenCalledExactlyOnceWith(STATUS_URL, expect.objectContaining({ cache: 'no-store' }))
    closeFirst()
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchStatus).toHaveBeenCalledTimes(2)
    setOpen(false)
    closeLast()
    await vi.advanceTimersByTimeAsync(4 * POLL_INTERVAL_MS)
    expect(fetchStatus).toHaveBeenCalledTimes(2)
    expect(current().data?.version).toBe('2')
  })

  it('aborts a pending poll and ignores its late response after reopening', async () => {
    let finish!: (response: Response) => void
    fetchStatus.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    mount(() => MemoryTrigger({}))
    setOpen(true)
    const close = mount(MemoryPanel)
    const signal = fetchStatus.mock.calls[0][1]?.signal
    setOpen(false)
    close()
    expect(signal?.aborted).toBe(true)
    setOpen(true)
    const closeAgain = mount(MemoryPanel)
    expect(fetchStatus).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(0)
    finish(Response.json({ ok: true, version: '1' }))
    await vi.advanceTimersByTimeAsync(0)
    expect(current().data?.version).toBe('2')
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchStatus).toHaveBeenCalledTimes(3)
    closeAgain()
  })
})
