/**
 * Tests for the host plugin entry (src/index.ts).
 *
 * These exist because of a real regression: the entry read `ctx.webServer` from
 * inside a nested `ctx.inject(['webServer'], ...)` callback. Cordis guards
 * service access against the plugin's own declared `inject`, so that read threw
 * `cannot get property "webServer" without inject`, the loader failed the entry,
 * and neither the memory tools nor the status route ever registered —
 * while the harness still looked healthy.
 *
 * A plain `new Context()` does not reproduce it, so the fake context below
 * enforces the same guard.
 *
 * @module test/plugin.test
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { existsSync, mkdtempSync, statSync, writeFileSync, mkdirSync, rmSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import { upgradeStatePath } from '../src/upgrade.ts'
import { Config, NS, validate } from '../src/settings-namespace.ts'
import type { installSettingsSection } from '../src/settings-namespace.ts'
import { SETTINGS_KEYS, SETTINGS_PATH } from '../src/route-settings.ts'

vi.mock('../src/updater.ts', () => ({
  checkForUpdate: vi.fn(),
  startUpdateWatch: vi.fn(),
  getUpdateInfo: vi.fn(() => ({
    currentVersion: '0.0.0-test',
    latestVersion: '0.0.0-test',
    updateAvailable: false,
  })),
}))

import * as host from '../src/index.ts'

interface FakeRoute {
  kind: string
  path: string
  handler: (
    req: {
      socket?: { remoteAddress?: string }
      method?: string
      headers?: Record<string, string>
    },
    res: { writeHead: (code: number, headers: Record<string, string>) => void; end: (body: string) => void },
  ) => void | Promise<void>
}

/**
 * A request a local client would actually send.
 *
 * The routes now fence on `Host` (DNS rebinding: a browser can be told to
 * resolve `attacker.example` to 127.0.0.1, so the socket address alone does
 * not prove the caller meant to reach the loopback server). A request fixture
 * without that header is not a local request — it is a malformed one — so
 * every "should succeed" case has to carry it.
 */
const LOCAL_HOST = '127.0.0.1:3081'

function localReq(method = 'GET'): {
  socket: { remoteAddress: string }
  method: string
  headers: Record<string, string>
} {
  return { socket: { remoteAddress: '127.0.0.1' }, method, headers: { host: LOCAL_HOST } }
}

/** Build a cordis-like context that refuses services the plugin did not declare. */
function makeCtx(opts: { profile?: string; fiber?: unknown; services?: Record<string, unknown> } = {}) {
  const declared = host.inject as readonly string[]
  const tools: string[] = []
  const routes: FakeRoute[] = []
  const events: Array<{ event: string; handler: unknown }> = []
  const warnings: string[] = []
  /** Disposers returned by `ctx.effect` callbacks, in registration order. */
  const effects: Array<() => void> = []
  /** Route paths whose disposer actually ran. */
  const disposed: string[] = []

  const services: Record<string, unknown> = {
    tools: {
      register: (tool: { name?: string }) => {
        tools.push(tool?.name ?? 'anonymous')
        return () => {}
      },
    },
    webServer: {
      register: (route: FakeRoute) => {
        routes.push(route)
        return () => { disposed.push(route.path) }
      },
    },
    ...opts.services,
  }

  const ctx = new Proxy({} as Record<string, unknown>, {
    get(_target, prop: string) {
      if (prop === 'then') return undefined // not a thenable
      // `on` and `logger` are Context members, not injected services: Cordis
      // provides them on every context, so they are exempt from the guard this
      // fake enforces. Without them here the recall hook could not be observed
      // at all — which is exactly why the standalone discipline package had no
      // test of its registration path.
      if (prop === 'on') {
        return (event: string, handler: unknown) => {
          events.push({ event, handler })
          return () => {}
        }
      }
      if (prop === 'logger') {
        return { warn: (message: string) => { warnings.push(message) } }
      }
      if (prop === 'fiber') return opts.fiber
      // `ctx.effect(fn, label)` is a Context member, like `on`: it runs `fn`
      // immediately and keeps whatever disposer `fn` returns, calling it when
      // the fiber is disposed. Modelling it is what lets a test observe that
      // the plugin actually hands its HTTP route disposers to cordis.
      if (prop === 'effect') {
        return (fn: () => (() => void) | void, _label?: string) => {
          const disposer = fn()
          if (typeof disposer === 'function') effects.push(disposer)
          return () => {}
        }
      }
      // `ctx.get(name)` is a Context method, not a service: Cordis answers it
      // from the service registry.
      //
      // `webServer` is answered from the same `services` table: the host entry
      // resolves it through this accessor rather than declaring it in `inject`
      // (a profile that mounts no HTTP server must still get the tools), so a
      // fake that returns undefined here would model a headless profile and
      // register no routes at all.
      if (prop === 'get') {
        return (name: string) => {
          if (name === 'profileContext' && opts.profile !== undefined) {
            return { name: opts.profile, dir: '/profiles/' + opts.profile }
          }
          return services[name]
        }
      }
      if (!(prop in services)) return undefined
      if (!declared.includes(prop)) {
        throw new Error(`cannot get property "${prop}" without inject`)
      }
      return services[prop]
    },
  })

  return { ctx, tools, routes, events, warnings, effects, disposed }
}

function capture() {
  const out: { code: number; headers: Record<string, string>; body: string } = {
    code: 0,
    headers: {},
    body: '',
  }
  const res = {
    writeHead: (code: number, headers: Record<string, string>) => {
      out.code = code
      out.headers = headers
      return res
    },
    end: (body: string) => {
      out.body = body
    },
  }
  return { res, out }
}

async function readRoute(routes: FakeRoute[], path: string, method = 'GET') {
  const route = routes.find((item) => item.path.endsWith(path))!
  const { res, out } = capture()
  await route.handler(localReq(method), res)
  expect(out.code).toBe(200)
  if (method !== 'HEAD') return JSON.parse(out.body)
}

describe('status route: preserve independent measurements when the inbox count is unknown', () => {
  beforeEach(() => host._resetStatsCacheForTesting())

  /**
   * Stand in for the Python core without depending on a real vault.
   *
   * runCore spawns `<pythonPath> -m unified_memory.memory status --json` with
   * corePath prepended to PYTHONPATH, so a scratch directory holding a stub
   * `unified_memory/memory.py` makes the route's real parse/coerce path run
   * against a controlled payload. (`pythonPath` cannot point at the .py file
   * itself: Windows refuses to execFile a script it cannot associate — EFTYPE.)
   */
  const PYTHON = process.env.UAM_TEST_PYTHON ?? 'python'

  function stubCore(payload: string): string {
    const dir = mkdtempSync(join(tmpdir(), 'dsh-stub-core-'))
    mkdirSync(join(dir, 'unified_memory'), { recursive: true })
    writeFileSync(join(dir, 'unified_memory', '__init__.py'), '', 'utf8')
    writeFileSync(
      join(dir, 'unified_memory', 'memory.py'),
      ['import sys', `sys.stdout.write(${JSON.stringify(payload + '\n')})`, ''].join('\n'),
      'utf8',
    )
    return dir
  }

  let dir: string
  afterEach(() => {
    if (dir) rmSync(dir, { recursive: true, force: true })
  })

  async function statsFrom(data: Record<string, unknown>) {
    dir = stubCore(JSON.stringify({ ok: true, command: 'status', data }))
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', pythonPath: PYTHON, corePath: dir })
    const { res, out } = capture()
    await routes[0].handler(localReq(), res)
    return JSON.parse(out.body)
  }

  it('nulls stats when memories/vectors are non-numeric', async () => {
    const body = await statsFrom({
      memories: { count: 'n/a', vectors: 0 },
      index: { fts5: true },
      inboxPending: 3,
    })
    expect(body.stats).toBe(null)
  })

  it('retains the other measurements when inboxPending is corrupt', async () => {
    // A corrupt reading must not be disguised as "0 pending": a genuine 0 and
    // an unreadable value have to stay distinguishable to the client.
    const body = await statsFrom({
      memories: { count: 42, vectors: 7 },
      index: { fts5: true },
      inboxPending: 'corrupt',
    })
    expect(body.stats).toEqual({ memories: 42, vectors: 7, pending: null, pendingReason: 'invalid_count' })
  })

  it('keeps a genuine zero pending reading as zero', async () => {
    const body = await statsFrom({
      memories: { count: 42, vectors: 7 },
      index: { fts5: true },
      inboxPending: 0,
    })
    expect(body.stats).toEqual({ memories: 42, vectors: 7, pending: 0 })
  })

  it('distinguishes an absent inboxPending from a measured zero', async () => {
    const body = await statsFrom({
      memories: { count: 42, vectors: 7 },
      index: { fts5: true },
    })
    expect(body.stats).toEqual({ memories: 42, vectors: 7, pending: null, pendingReason: 'not_reported' })
  })
})

/**
 * The stats reading is cached, because `/status` is polled every 10 seconds for
 * as long as the sidebar trigger is mounted — i.e. always, in the desktop app.
 * Without the cache each poll spawned a fresh Python interpreter (imports, an
 * SQLite open) on an idle machine.
 *
 * These tests exist because the cache is a correctness risk, not just a
 * performance one: a wrongly-cached DEGRADATION would pin the panel to "—"
 * until the TTL expired even after the core came up.
 */
describe('status route: the stats reading is cached, degradations are not', () => {
  const PYTHON = process.env.UAM_TEST_PYTHON ?? 'python'
  let dirs: string[] = []

  function stubCore(payload: Record<string, unknown>): string {
    const dir = mkdtempSync(join(tmpdir(), 'dsh-stub-stats-'))
    mkdirSync(join(dir, 'unified_memory'), { recursive: true })
    writeFileSync(join(dir, 'unified_memory', '__init__.py'), '', 'utf8')
    writeFileSync(
      join(dir, 'unified_memory', 'memory.py'),
      ['import sys', `sys.stdout.write(${JSON.stringify(JSON.stringify(payload) + '\n')})`, ''].join('\n'),
      'utf8',
    )
    dirs.push(dir)
    return dir
  }

  /** Boot the plugin against one stub core and read `/status`. */
  async function readWith(corePath: string): Promise<Record<string, unknown>> {
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', pythonPath: PYTHON, corePath })
    const route = routes.find((r) => r.path.endsWith('/status'))!
    const { res, out } = capture()
    await route.handler(localReq(), res)
    return JSON.parse(out.body)
  }

  beforeEach(() => {
    host._resetStatsCacheForTesting()
  })

  afterEach(() => {
    for (const d of dirs) rmSync(d, { recursive: true, force: true })
    dirs = []
    host._resetStatsCacheForTesting()
  })

  it('serves the second read from the cache instead of spawning again', async () => {
    const core = stubCore({
      ok: true, command: 'status',
      data: { memories: { count: 11, vectors: 3 }, index: { fts5: true }, inboxPending: 2 },
    })

    const first = await readWith(core)
    expect(first.stats).toEqual({ memories: 11, vectors: 3, pending: 2 })

    // A different stub would answer differently; the cached value must win,
    // which is only observable if the second boot is NOT consulted.
    const other = stubCore({
      ok: true, command: 'status',
      data: { memories: { count: 99, vectors: 99 }, index: { fts5: true }, inboxPending: 99 },
    })
    const second = await readWith(other)
    expect(second.stats).toEqual({ memories: 11, vectors: 3, pending: 2 })
  })

  it('refreshes runtime config and cached counts on a namespace change at the same vault', async () => {
    const install = vi.fn<typeof installSettingsSection>()
    const register = vi.fn<(tool: { name: string; execute: (args: object) => Promise<unknown> }) => void>()
    const { ctx, routes } = makeCtx({ services: { settings: { installSettingsSection: install }, tools: { register } } })
    const core = (count: number) => stubCore({
      ok: true, command: 'status',
      data: { memories: { count, vectors: 3 }, index: { fts5: true }, inboxPending: 2 },
    })
    const config = { vaultPath: 'C:/tmp/vault', pythonPath: PYTHON, corePath: core(11) }
    host.apply(ctx as never, config)
    const status = register.mock.calls.find(([tool]) => tool.name === 'memory_status')![0]
    expect((await readRoute(routes, '/status')).stats.memories).toBe(11)
    install.mock.calls[0][4].onChange({ ...config, corePath: core(27), recallLimit: 12 })
    expect(await readRoute(routes, '/status')).toMatchObject({ stats: { memories: 27 }, recall: { limit: 12 } })
    expect(await status.execute({})).toMatchObject({ ok: true, output: expect.stringContaining('"count":27') })
  })

  it('does NOT cache a degradation, so a recovering core is picked up', async () => {
    // An unreadable reading must retry: caching `null` would tell the panel the
    // core is down for the whole TTL even once it answers.
    const broken = stubCore({ ok: true, command: 'status', data: { memories: 'n/a' } })
    const first = await readWith(broken)
    expect(first.stats).toBe(null)

    const healthy = stubCore({
      ok: true, command: 'status',
      data: { memories: { count: 5, vectors: 5 }, index: { fts5: true }, inboxPending: 0 },
    })
    const second = await readWith(healthy)
    expect(second.stats).toEqual({ memories: 5, vectors: 5, pending: 0 })
  })
})

describe('host settings section and read-only fallback', () => {
  beforeEach(() => {
    vi.stubEnv('UNIFIED_MEMORY_AGENT', undefined)
    vi.stubEnv('DSH_PROFILE', 'shell')
    vi.stubEnv('UNIFIED_MEMORY_PYTHON', 'env-python')
    vi.stubEnv('UNIFIED_MEMORY_RECALL', 'always')
    vi.stubEnv('UNIFIED_MEMORY_CATCHUP_MODE', 'check')
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    host._resetStatsCacheForTesting()
  })

  it('installs once with the original entry and resolves sparse values and restores through the same source', async () => {
    const install = vi.fn<typeof installSettingsSection>()
    const { ctx, routes, warnings } = makeCtx({
      profile: 'desktop', services: { settings: { installSettingsSection: install } },
    })
    const config = Object.freeze({ agentName: 'initial', recall: 'off', unrelated: true })
    host.apply(ctx as never, config)
    expect(install).toHaveBeenCalledTimes(1)
    const [owner, namespace, schema, entry, hooks] = install.mock.calls[0]
    expect(owner).toBe(ctx)
    expect(namespace).toBe(NS)
    expect(schema).toBe(Config)
    expect(entry).toBe(config)
    expect(hooks.validate).toBe(validate)
    expect(hooks.validate({ recallLimit: 21 })).toMatchObject({ ok: false, field: 'recallLimit' })
    expect(warnings).toEqual([])

    let current: Record<string, unknown> = { ...config, recallMinQueryChars: 0, recallInstructions: false }
    const layers = hooks.setSource(() => current)
    expect(Object.keys(layers.value)).toEqual(SETTINGS_KEYS)
    expect(Object.keys(layers.base)).toEqual(SETTINGS_KEYS)
    expect(layers.value).toMatchObject({
      agentName: 'initial', pythonPath: 'env-python', recall: 'off', catchupMode: 'check',
      recallMinQueryChars: 0, recallInstructions: false,
    })
    expect(layers.base).toMatchObject({
      agentName: 'dsh-desktop', recall: 'always', recallMinQueryChars: 6, recallInstructions: true,
    })
    hooks.onChange()
    expect(await readRoute(routes, '/status')).toMatchObject({
      agentName: 'initial', recall: { mode: 'off', minQueryChars: 0, instructions: false },
    })
    current = { recallLimit: 13 }
    hooks.onChange()
    expect(await readRoute(routes, '/status')).toMatchObject({
      agentName: 'dsh-desktop', agentSource: 'profile', recall: { mode: 'always', limit: 13, instructions: true },
    })
    const { fields } = await readRoute(routes, SETTINGS_PATH)
    expect(fields).toContainEqual(expect.objectContaining({ key: 'agentName', value: 'dsh-desktop', overridden: false }))
    expect(fields).toContainEqual(expect.objectContaining({ key: 'recallLimit', value: 13, fallback: 5, overridden: true }))
  })

  it('uses the provider user layer instead of schema defaults and returns to the entry on detach', async () => {
    const installSection = vi.fn<typeof installSettingsSection>()
    const user = { recallLimit: 7, recallInstructions: false }
    const settings = { installSection, describe: () => [{ ns: NS, user }] }
    const { ctx, routes } = makeCtx({ services: { settings }, profile: 'web' })
    const config = { recallTimeoutMs: 3000, unrelated: { visible: true } }
    host.apply(ctx as never, config)
    const hooks = installSection.mock.calls[0][4]
    const plain = (value: unknown) => Object.fromEntries(Object.entries(value as Record<string, unknown>).map(([key, field]) => [
      key, field && typeof field === 'object' && typeof (field as { get?: unknown }).get === 'function'
        ? (field as { get: () => unknown }).get() : field,
    ]))
    expect(() => hooks.validate(plain(Config({})))).not.toThrow()
    expect(() => hooks.validate(plain(Config(structuredClone(config))))).not.toThrow()
    expect(() => hooks.validate({ unrelated: { visible: false } })).toThrow()
    expect(() => hooks.validate({ recallLimit: 30 })).toThrow()
    hooks.setSource(() => plain(Config({ ...config, ...user })))
    hooks.onChange()
    expect(await readRoute(routes, '/status')).toMatchObject({
      agentName: 'dsh-web', recall: { mode: 'always', timeoutMs: 3000, limit: 7, instructions: false },
    })
    hooks.setSource(() => config)
    hooks.onChange()
    expect((await readRoute(routes, '/status')).recall).toMatchObject({ timeoutMs: 3000, limit: 5, instructions: true })
  })

  it('re-resolves volatile config when the loader emits loader/volatile-update', async () => {
    const install = vi.fn<typeof installSettingsSection>()
    const { ctx, routes, events } = makeCtx({ profile: 'desktop', services: { settings: { installSettingsSection: install } } })
    const dir = mkdtempSync(join(tmpdir(), 'dsh-stub-core-'))
    try {
      mkdirSync(join(dir, 'unified_memory'), { recursive: true })
      writeFileSync(join(dir, 'unified_memory', '__init__.py'), '', 'utf8')
      writeFileSync(join(dir, 'unified_memory', 'memory.py'),
        ['import sys', 'sys.stdout.write(\'{"ok":true,"command":"status","data":{"memories":{"count":1,"vectors":1},"index":{"fts5":true}}}\')', ''].join('\n'), 'utf8')
      let mode = 'check'
      const config = { vaultPath: 'C:/tmp/vault', pythonPath: process.env.UAM_TEST_PYTHON ?? 'python', corePath: dir,
        catchupMode: { get: () => mode } }
      host.apply(ctx as never, config)
      const handler = events.find(item => item.event === 'loader/volatile-update')?.handler as (() => void) | undefined
      expect(handler).toBeTypeOf('function')
      mode = 'write'
      handler!()
      expect(await readRoute(routes, '/status')).toMatchObject({ catchupMode: 'write' })
    } finally {
      rmSync(dir, { recursive: true, force: true })
    }
  })

  it('registers the namespace independently of HTTP routes', () => {
    const install = vi.fn<typeof installSettingsSection>()
    const { ctx, tools, routes } = makeCtx({ services: { webServer: undefined, installSettingsSection: install } })
    host.apply(ctx as never)
    expect(install).toHaveBeenCalledTimes(1)
    expect(routes).toHaveLength(0)
    expect(tools).toContain('memory_status')
    const hooks = install.mock.calls[0][4]
    expect(hooks.setSource({}).value.agentName).toBe('dsh-shell')
    expect(() => hooks.onChange()).not.toThrow()
  })

  it.each([
    ['missing service', undefined],
    ['missing installer', {}],
    ['failed registration', { installSettingsSection() { throw new Error('registration failed') } }],
  ] as const)('logs once and keeps tools, GET and HEAD on %s', async (_label, settings) => {
    const { ctx, tools, routes, warnings } = makeCtx({ services: { settings } })
    expect(() => host.apply(ctx as never, { recallLimit: 8 })).not.toThrow()
    expect(tools).toHaveLength(6)
    const { fields } = await readRoute(routes, SETTINGS_PATH)
    expect(fields).toContainEqual(expect.objectContaining({ key: 'recallLimit', value: 8, overridden: true }))
    expect(fields).toContainEqual(expect.objectContaining({ key: 'agentName', value: 'dsh-shell', source: 'profile' }))
    await readRoute(routes, SETTINGS_PATH, 'HEAD')
    expect(warnings).toEqual([expect.stringContaining('只读')])
  })

  it.each([true, false])('rejects PUT before reading the body or writing via either path (namespace: %s)', async (available) => {
    const edit = vi.fn()
    const update = vi.fn()
    const install = vi.fn<typeof installSettingsSection>()
    const { ctx, routes } = makeCtx({
      fiber: { entry: {}, update },
      services: { settings: available ? { installSettingsSection: install } : undefined, configEditor: { edit } },
    })
    host.apply(ctx as never, { catchupMode: 'check' })
    const route = routes.find((item) => item.path === SETTINGS_PATH)!
    const { res, out } = capture()
    const request = { ...localReq('PUT'), on: vi.fn() }
    await route.handler(request, res)
    expect(out.code).toBe(405)
    expect(out.headers.Allow).toBe('GET, HEAD')
    expect(JSON.parse(out.body)).toMatchObject({ ok: false, error: expect.stringMatching(/已迁移.*只读/) })
    expect(request.on).not.toHaveBeenCalled()
    expect(edit).not.toHaveBeenCalled()
    expect(update).not.toHaveBeenCalled()
    expect(install).toHaveBeenCalledTimes(available ? 1 : 0)
    const { fields } = await readRoute(routes, SETTINGS_PATH)
    expect(fields).toContainEqual(expect.objectContaining({ key: 'catchupMode', value: 'check' }))
  })

  it('still fences non-local reads and cross-site PUT requests', async () => {
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never)
    const route = routes.find((item) => item.path === SETTINGS_PATH)!
    for (const method of ['GET', 'HEAD', 'PUT']) {
      const request = localReq(method)
      if (method === 'PUT') request.headers.origin = 'https://elsewhere.invalid'
      else request.headers.host = 'elsewhere.invalid'
      const { res, out } = capture()
      await route.handler(request, res)
      expect(out.code).toBe(403)
    }
  })
})

describe('host plugin contract', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('requires only the services every profile has', () => {
    // `tools` is universal; `webServer` is not. Declaring `webServer` made the
    // whole entry — tools included — unloadable in `dsh-headless`, whose bundle
    // mounts "no Host, HTTP server, Web runtime". The route registration reads
    // it through `ctx.get('webServer')` instead, which answers undefined rather
    // than throwing, so the tools survive in every profile.
    expect(host.inject).toContain('tools')
    expect(host.inject).not.toContain('webServer')
  })

  it('registers the tools even when the profile mounts no HTTP server', () => {
    // The proof of the split: a context with no `webServer` at all still gets
    // every model tool, and simply contributes no routes.
    const tools: string[] = []
    const ctxNoServer = new Proxy({} as Record<string, unknown>, {
      get(_t, prop: string) {
        if (prop === 'then') return undefined
        if (prop === 'on') return () => () => {}
        if (prop === 'logger') return { info: () => {}, warn: () => {} }
        // `get` answers undefined for every service — a headless profile.
        if (prop === 'get') return () => undefined
        if (prop === 'inject') return () => {}
        if (prop === 'tools') return { register: (t: { name?: string }) => { tools.push(t?.name ?? '?'); return () => {} } }
        return undefined
      },
    })

    expect(() => host.apply(ctxNoServer as never, { vaultPath: 'C:/tmp/vault' })).not.toThrow()
    expect(tools).toEqual([
      'memory_search', 'memory_show', 'memory_submit',
      'memory_status', 'memory_preview', 'memory_setup',
    ])
  })

  it('exposes a cordis plugin shape', () => {
    expect(typeof host.apply).toBe('function')
    expect(host.name).toBe('dsh-unified-agent-memory')
  })

  it('does not let a boot of the plugin write into the real home directory', async () => {
    // `apply()` schedules the upgrade reconcile, whose default home is
    // `homedir()`. Under a test runner that is the developer's actual home, and
    // this really happened: `npm run check` wrote `~/.unified-memory/bin/memory`
    // and `~/.unified-memory/upgrade.json`, with the shim pointing at the source
    // checkout instead of the installed package. The guard is `isTestProcess()`
    // in upgrade-boot.ts; this test is what keeps it there.
    const { ctx } = makeCtx()
    const before = existsSync(upgradeStatePath(homedir()))
    const beforeMtime = before ? statSync(upgradeStatePath(homedir())).mtimeMs : 0

    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })
    // Let the scheduled setImmediate (if any) run and its writes land.
    await new Promise((resolve) => setTimeout(resolve, 60))

    const after = existsSync(upgradeStatePath(homedir()))
    expect(after).toBe(before)
    if (before) expect(statSync(upgradeStatePath(homedir())).mtimeMs).toBe(beforeMtime)
  })

  it('registers the automatic recall hook under the real package name', () => {
    // The merged discipline layer. What matters here is not that a listener
    // exists but which EVENT it is on and that it is registered at all: the
    // standalone package had no test of this, so a rename of the host event
    // would have silently disabled recall without failing anything.
    const { ctx, events } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })

    expect(events.map((e) => e.event)).toEqual(['loader/volatile-update', 'agent/pre-step'])
    expect(typeof events[0]?.handler).toBe('function')
  })

  it('publishes the live recall settings in the status payload', async () => {
    // "Nothing was injected" is ambiguous from outside: off, no match, and a
    // broken core all look the same. The payload is how a user tells them apart.
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', recall: 'always', recallTimeoutMs: 3000 })

    const { res, out } = capture()
    await routes[0].handler(localReq(), res)
    const body = JSON.parse(out.body)
    expect(body.recall.mode).toBe('always')
    expect(body.recall.timeoutMs).toBe(3000)
    expect(body.recall.instructions).toBe(true)
  })

  it('takes the write prefix from the host profile, not from the environment', async () => {
    // End-to-end for the bug the panel used to show as "dsh（未识别 profile）":
    // the host publishes its profile through `profileContext`, and nothing
    // about this process looks like DSH_PROFILE.
    const { ctx, routes } = makeCtx({ profile: 'desktop' })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })

    const { res, out } = capture()
    await routes[0].handler(localReq(), res)
    const body = JSON.parse(out.body)
    expect(body.agentName).toBe('dsh-desktop')
    expect(body.agentSource).toBe('profile')
  })

  it('registers the six tools and every route without tripping the guard', () => {
    const { ctx, tools, routes } = makeCtx()

    expect(() => host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })).not.toThrow()

    expect(tools.sort()).toEqual([
      'memory_preview',
      'memory_search',
      'memory_setup',
      'memory_show',
      'memory_status',
      'memory_submit',
    ])
    // Looked up by path, not by index: appending a route must not silently
    // re-point an assertion at a different endpoint.
    expect(routes).toHaveLength(13)
    const byPath = new Map(routes.map((r) => [r.path, r.kind]))
    expect(byPath.get('/api/dsh-unified-agent-memory/status')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/autonomy')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/search')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/preview')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/note')).toBe('exact')
    // `/doc` reads a canonical note for the search pane; `/note` reads the
    // submission inbox for the queue. Two name spaces, two routes.
    expect(byPath.get('/api/dsh-unified-agent-memory/doc')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/dismiss')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/stats')).toBe('exact')
    // `/doctor` carries the core's issue list — the "what do I do about it"
    // half of the health verdict. Read-only, like the rest.
    expect(byPath.get('/api/dsh-unified-agent-memory/doctor')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/settings')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/accept')).toBe('exact')
    expect(byPath.get('/api/dsh-unified-agent-memory/decide')).toBe('exact')
    // The only write that touches the profile rather than the vault: it asks
    // the HOST's plugin manager to install the newer version the sidebar badge
    // found. No pnpm here, and `unsupported` when the host has no manager.
    expect(byPath.get('/api/dsh-unified-agent-memory/update')).toBe('exact')
  })

  it('hands every route disposer to the fiber, so a reload cannot duplicate them', () => {
    // Real regression: the disposers returned by `webServer.register()` were
    // discarded. The webserver keeps an exact route until its own disposer
    // runs, so the next load of this plugin registered the same path twice and
    // the entry died with
    //   webserver: duplicate exact route "/api/dsh-unified-agent-memory/status"
    // From the outside that is an upgrade that installs and then never appears.
    const { ctx, routes, effects, disposed } = makeCtx()

    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })
    expect(routes).toHaveLength(13)

    // Cordis calls each effect disposer when the fiber is disposed.
    for (const dispose of effects) dispose()

    expect(new Set(disposed)).toEqual(new Set(routes.map((route) => route.path)))
  })

  it('mounts the HTTP routes when webServer becomes active after apply', () => {
    // Real regression (0.14.1 on DSH 0.3.0-rc.2): the HTTP server binds
    // asynchronously, so ctx.get('webServer') at apply() time answered
    // undefined and the early return skipped route registration for the whole
    // session. Tools and recall stayed registered, but every panel request
    // fell through to the host /api prefix (401) and the panel said
    // "记忆核心暂不可用". Waiting through ctx.inject(['webServer']) must mount
    // the routes as soon as the service appears.
    const tools: string[] = []
    const routes: FakeRoute[] = []
    const disposed: string[] = []
    const effects: Array<() => void> = []
    const deferred: Array<(child: Record<string, unknown>) => void> = []
    let webServerAvailable = false
    const webServer = {
      register: (route: FakeRoute) => {
        routes.push(route)
        return () => { disposed.push(route.path) }
      },
    }
    const makeEffect = () => (fn: () => (() => void) | void) => {
      const disposer = fn()
      if (typeof disposer === 'function') effects.push(disposer)
      return () => {}
    }
    const ctx = new Proxy({} as Record<string, unknown>, {
      get(_t, prop: string) {
        if (prop === 'then') return undefined
        if (prop === 'on') return () => () => {}
        if (prop === 'logger') return { info: () => {}, warn: () => {} }
        if (prop === 'effect') return makeEffect()
        if (prop === 'get') {
          return (name: string) => (name === 'webServer' && webServerAvailable ? webServer : undefined)
        }
        if (prop === 'inject') {
          return (deps: string[], apply: (child: Record<string, unknown>) => void) => {
            if (deps.includes('webServer')) deferred.push(apply)
            return {}
          }
        }
        if (prop === 'tools') {
          return { register: (t: { name?: string }) => { tools.push(t?.name ?? '?'); return () => {} } }
        }
        return undefined
      },
    })

    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })

    // Tools register either way; at apply time the server is not there yet.
    expect(tools).toContain('memory_status')
    expect(routes).toHaveLength(0)
    expect(deferred).toHaveLength(1)

    // The server finishes binding and the injected child context activates.
    webServerAvailable = true
    const child = new Proxy({} as Record<string, unknown>, {
      get(_t, prop: string) {
        if (prop === 'then') return undefined
        if (prop === 'webServer') return webServer
        if (prop === 'get') return (name: string) => (name === 'webServer' ? webServer : undefined)
        if (prop === 'effect') return makeEffect()
        return undefined
      },
    })
    for (const apply of deferred) apply(child)

    expect(routes).toHaveLength(13)
    expect(routes.map((route) => route.path)).toContain('/api/dsh-unified-agent-memory/preview')
    // The disposers belong to the child fiber, so a reload cannot duplicate.
    for (const dispose of effects) dispose()
    expect(new Set(disposed)).toEqual(new Set(routes.map((route) => route.path)))
  })

  it('answers a loopback GET with the status payload', async () => {
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', pythonPath: 'python' })

    const { res, out } = capture()
    // The handler now awaits a read-only core call, so completion is observed
    // by awaiting it rather than by reading `out` synchronously.
    await routes[0].handler(localReq(), res)

    expect(out.code).toBe(200)
    const body = JSON.parse(out.body)
    expect(body.ok).toBe(true)
    expect(body.configured).toBe(true)
    expect(body.vaultPath).toBe('C:/tmp/vault')
    // The route always advertises the new read-only keys; with no working core
    // in this test they degrade to null rather than erroring.
    expect(body).toHaveProperty('index')
    expect(body).toHaveProperty('stats')
  })

  it('refuses non-loopback callers, since the payload carries local paths', () => {
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })

    const { res, out } = capture()
    routes[0].handler({ socket: { remoteAddress: '203.0.113.7' }, method: 'GET' }, res)

    expect(out.code).toBe(403)
    expect(JSON.parse(out.body).ok).toBe(false)
  })

  it('rejects non-GET methods', () => {
    const { ctx, routes } = makeCtx()
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })

    const { res, out } = capture()
    routes[0].handler({ socket: { remoteAddress: '127.0.0.1' }, method: 'POST' }, res)

    expect(out.code).toBe(405)
  })
})
