/**
 * Regression tests for the /status stats cache: concurrent in-flight
 * coalescing, per-config cache keys, failure retry, and write invalidation.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock('../src/updater.ts', () => ({
  checkForUpdate: vi.fn(),
  startUpdateWatch: vi.fn(),
  getUpdateInfo: vi.fn(() => ({
    currentVersion: '0.0.0-test',
    latestVersion: '0.0.0-test',
    updateAvailable: false,
  })),
  readInstalledVersion: vi.fn(() => null),
}))

vi.mock('../src/utils.ts', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/utils.ts')>()),
  runCore: vi.fn(),
}))

import * as host from '../src/index.ts'
import { runCore } from '../src/utils.ts'
import { ACCEPT_PATH } from '../src/route-accept.ts'
import { DECIDE_PATH } from '../src/route-decide.ts'
import { DISMISS_PATH } from '../src/route-dismiss.ts'

const LOCAL_HOST = '127.0.0.1:3081'
const STATS_PATH = '/api/dsh-unified-agent-memory/status'

interface FakeRoute {
  kind: string
  path: string
  handler: (
    req: {
      socket?: { remoteAddress?: string }
      method?: string
      url?: string
      headers?: Record<string, string>
      on?: (event: string, cb: (chunk?: unknown) => void) => void
    },
    res: { writeHead: (code: number, headers: Record<string, string>) => void; end: (body: string) => void },
  ) => void | Promise<void>
}

function makeCtx() {
  const routes: FakeRoute[] = []
  const services: Record<string, unknown> = {
    tools: { register: () => () => {} },
    webServer: {
      register: (route: FakeRoute) => {
        routes.push(route)
        return () => {}
      },
    },
  }
  const ctx = new Proxy({} as Record<string, unknown>, {
    get(_t, prop: string) {
      if (prop === 'then') return undefined
      if (prop === 'on') return () => () => {}
      if (prop === 'effect') return (fn: () => (() => void) | void) => {
        const d = fn()
        return typeof d === 'function' ? d : () => {}
      }
      if (prop === 'logger') return { info() {}, warn() {}, error() {} }
      if (prop === 'get') {
        return (name: string) => name === 'profileContext'
          ? { name: 'test', dir: '/profiles/test' }
          : services[name]
      }
      if (prop === 'inject') return () => () => {}
      if (prop in services) return services[prop]
      return undefined
    },
  })
  return { ctx, routes }
}

function boot(config: Record<string, unknown> = {}): FakeRoute[] {
  const { ctx, routes } = makeCtx()
  host.apply(ctx as never, { vaultPath: 'C:/vault-a', ...config })
  return routes
}

async function call(
  routes: FakeRoute[],
  path: string,
  opts: { method?: string; body?: string } = {},
): Promise<{ code: number; json: Record<string, unknown> }> {
  const route = routes.find((r) => r.path === path)
  if (!route) throw new Error(`route not registered: ${path}`)
  const out = { code: 0, body: '' }
  const res = {
    writeHead: (code: number) => { out.code = code; return res },
    end: (body: string) => { out.body = String(body ?? '') },
  }
  const method = opts.method ?? 'GET'
  const req: Parameters<FakeRoute['handler']>[0] = {
    socket: { remoteAddress: '127.0.0.1' },
    method,
    url: path,
    headers: { host: LOCAL_HOST },
  }
  if (opts.body !== undefined) {
    const listeners: Record<string, (chunk?: unknown) => void> = {}
    req.on = (event, cb) => {
      listeners[event] = cb
      if (event === 'end') {
        queueMicrotask(() => {
          listeners.data?.(opts.body)
          listeners.end?.()
        })
      }
    }
  }
  await Promise.resolve(route.handler(req, res))
  return { code: out.code, json: JSON.parse(out.body) as Record<string, unknown> }
}

function statusEnvelope(memories: number, pending = 0) {
  return {
    ok: true,
    output: JSON.stringify({
      ok: true,
      command: 'status',
      data: {
        memories: { count: memories, vectors: 0 },
        index: { fts5: true },
        inboxPending: pending,
      },
    }),
  }
}

describe('status stats cache', () => {
  beforeEach(() => {
    host._resetStatsCacheForTesting()
    vi.mocked(runCore).mockReset()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    host._resetStatsCacheForTesting()
  })

  it('coalesces concurrent reads after the TTL expires into one core spawn', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000)
    let deferred: ((value: unknown) => void) | null = null
    let wait = false
    vi.mocked(runCore).mockImplementation(() => {
      if (!wait) return Promise.resolve(statusEnvelope(5, 0)) as never
      return new Promise((resolve) => { deferred = resolve }) as never
    })
    const routes = boot()
    const warm = await call(routes, STATS_PATH)
    expect((warm.json.stats as Record<string, number>).memories).toBe(5)
    expect(vi.mocked(runCore)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(runCore).mock.calls[0][1]).toEqual(['status', '--json', '--snapshot'])

    now.mockReturnValue(1_000_000 + 31_000)
    wait = true
    const pending = Array.from({ length: 8 }, () => call(routes, STATS_PATH))
    await Promise.resolve()
    expect(vi.mocked(runCore)).toHaveBeenCalledTimes(2)
    expect(vi.mocked(runCore).mock.calls[1][1]).toEqual(['status', '--json', '--snapshot'])
    deferred!(statusEnvelope(5, 0))
    const responses = await Promise.all(pending)
    for (const resp of responses) {
      expect((resp.json.stats as Record<string, number>).memories).toBe(5)
    }
  })

  it('keys the cache per vault/config rather than one global slot', async () => {
    vi.mocked(runCore).mockImplementation((cfg: { vaultPath?: string }) =>
      Promise.resolve(statusEnvelope(cfg.vaultPath === 'C:/vault-a' ? 2 : 3, 0)) as never)
    const routesA = boot({ vaultPath: 'C:/vault-a' })
    const routesB = boot({ vaultPath: 'C:/vault-b' })
    const a = await call(routesA, STATS_PATH)
    const b = await call(routesB, STATS_PATH)
    expect((a.json.stats as Record<string, number>).memories).toBe(2)
    expect((b.json.stats as Record<string, number>).memories).toBe(3)
    expect(vi.mocked(runCore)).toHaveBeenCalledTimes(2)
  })

  it('does not cache a failed batch and clears in-flight so the next call retries', async () => {
    let deferred: ((value: unknown) => void) | null = null
    let failing = true
    vi.mocked(runCore).mockImplementation(() => {
      if (!failing) return Promise.resolve(statusEnvelope(7, 0)) as never
      return new Promise((resolve) => { deferred = resolve }) as never
    })
    const routes = boot()
    const failed = Array.from({ length: 8 }, () => call(routes, STATS_PATH))
    await Promise.resolve()
    expect(vi.mocked(runCore)).toHaveBeenCalledTimes(1)
    deferred!({ ok: false, output: '', kind: 'crash', error: 'boom' })
    const failedResponses = await Promise.all(failed)
    for (const resp of failedResponses) expect(resp.json.stats).toBeNull()
    expect(vi.mocked(runCore)).toHaveBeenCalledTimes(1)

    failing = false
    const retried = await call(routes, STATS_PATH)
    expect((retried.json.stats as Record<string, number>).memories).toBe(7)
    expect(vi.mocked(runCore)).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['dismiss', DISMISS_PATH, { name: 'x.md' }, {
      ok: true, command: 'dismiss',
      data: { ok: true, name: 'x.md', movedTo: '已处理/x.md', reason: null },
    }],
    ['accept', ACCEPT_PATH, { name: 'x.md' }, {
      ok: true, command: 'accept',
      data: { ok: true, name: 'x.md', reason: null, promoted: 1, duplicates: 0, conflicts: 0 },
    }],
    ['decide', DECIDE_PATH, { key: 'k1', choice: '用新' }, {
      ok: true, command: 'decide',
      data: { ok: true, key: 'k1', choice: '用新', reason: null, applied: true, target: '常用路径与环境.md' },
    }],
  ])('%s success invalidates the cached /status reading', async (_label, path, body, writeEnvelope) => {
    let pending = 1
    vi.mocked(runCore).mockImplementation((_cfg: unknown, args: string[]) => {
      if (args[0] === 'status') return Promise.resolve(statusEnvelope(5, pending)) as never
      pending = 0
      return Promise.resolve({ ok: true, output: JSON.stringify(writeEnvelope) }) as never
    })
    const routes = boot()
    const first = await call(routes, STATS_PATH)
    expect((first.json.stats as Record<string, number>).pending).toBe(1)
    const written = await call(routes, path, { method: 'POST', body: JSON.stringify(body) })
    expect(written.json.ok).toBe(true)
    const second = await call(routes, STATS_PATH)
    expect((second.json.stats as Record<string, number>).pending).toBe(0)
    const statusCalls = vi.mocked(runCore).mock.calls.filter((c) => c[1]?.[0] === 'status')
    expect(statusCalls).toHaveLength(2)
  })

  it('a refused write does not invalidate the cache', async () => {
    vi.mocked(runCore).mockImplementation((_cfg: unknown, args: string[]) => {
      if (args[0] === 'status') return Promise.resolve(statusEnvelope(5, 1)) as never
      return Promise.resolve({
        ok: true,
        output: JSON.stringify({
          ok: false, command: 'dismiss',
          data: { ok: false, name: 'ghost.md', movedTo: null, reason: 'not-found' },
        }),
      }) as never
    })
    const routes = boot()
    await call(routes, STATS_PATH)
    const refused = await call(routes, DISMISS_PATH, {
      method: 'POST', body: JSON.stringify({ name: 'ghost.md' }),
    })
    expect(refused.json.ok).toBe(false)
    const second = await call(routes, STATS_PATH)
    expect((second.json.stats as Record<string, number>).pending).toBe(1)
    const statusCalls = vi.mocked(runCore).mock.calls.filter((c) => c[1]?.[0] === 'status')
    expect(statusCalls).toHaveLength(1)
  })
})
