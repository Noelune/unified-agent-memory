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

interface FakeConfigEditor {
  edit: (
    entry: unknown,
    change: (current: Record<string, unknown>) => Record<string, unknown>,
  ) => Promise<unknown>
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
function makeCtx(opts: { profile?: string; fiber?: { entry?: unknown }; configEditor?: FakeConfigEditor } = {}) {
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
      // from the service registry. `profileContext` and the optional
      // `configEditor` are modelled here because the plugin reads both through
      // this accessor.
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
          if (name === 'configEditor') return opts.configEditor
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

function settingsReq(body: unknown) {
  const raw = JSON.stringify(body)
  return {
    ...localReq('PUT'),
    on(event: string, callback: (chunk?: unknown) => void) {
      if (event === 'data') callback(raw)
      if (event === 'end') callback()
    },
  }
}

function makeConfigEditor(current: Record<string, unknown>, opts: { callChange?: boolean } = {}) {
  const entry = { name: 'settings-entry' }
  let next: Record<string, unknown> | undefined
  const edit = vi.fn(async (_entry: unknown, change: (raw: Record<string, unknown>) => Record<string, unknown>) => {
    if (opts.callChange !== false) next = change(current)
  })
  return { entry, edit, next: () => next }
}

describe('status route: corrupt core readings degrade the whole stats object', () => {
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

  it('nulls stats when inboxPending is non-finite, matching its siblings', async () => {
    // A corrupt reading must not be disguised as "0 pending": a genuine 0 and
    // an unreadable value have to stay distinguishable to the client.
    const body = await statsFrom({
      memories: { count: 42, vectors: 7 },
      index: { fts5: true },
      inboxPending: 'corrupt',
    })
    expect(body.stats).toBe(null)
  })

  it('keeps a genuine zero pending reading as zero', async () => {
    const body = await statsFrom({
      memories: { count: 42, vectors: 7 },
      index: { fts5: true },
      inboxPending: 0,
    })
    expect(body.stats).toEqual({ memories: 42, vectors: 7, pending: 0 })
  })

  it('keeps an absent inboxPending as zero', async () => {
    const body = await statsFrom({
      memories: { count: 42, vectors: 7 },
      index: { fts5: true },
    })
    expect(body.stats).toEqual({ memories: 42, vectors: 7, pending: 0 })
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

    expect(events.map((e) => e.event)).toEqual(['agent/pre-step'])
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

  it('saves against the host current config without reviving startup values', async () => {
    const editor = makeConfigEditor({
      vaultPath: 'C:/host-current',
      recallLimit: 4,
      keepHostOnly: true,
    })
    const { ctx, routes } = makeCtx({ fiber: { entry: editor.entry }, configEditor: editor })
    host.apply(ctx as never, { vaultPath: 'C:/startup-old', recallLimit: 5, startupOnly: true })
    const route = routes.find((item) => item.path.endsWith('/settings'))!

    const { res, out } = capture()
    await route.handler(settingsReq({ values: { recallLimit: 9 }, reset: ['vaultPath'] }), res)

    expect(out.code).toBe(200)
    expect(editor.edit).toHaveBeenCalledWith(editor.entry, expect.any(Function))
    expect(editor.next()).toEqual({ recallLimit: 9, keepHostOnly: true })
    expect(JSON.parse(out.body).fields.find((field: { key: string }) => field.key === 'recallLimit').value).toBe(9)
  })

  it('removes overrides for reset without dropping unrelated host config', async () => {
    const editor = makeConfigEditor({ recallLimit: 7, recallInstructions: false, keepHostOnly: 'yes' })
    const { ctx, routes } = makeCtx({ fiber: { entry: editor.entry }, configEditor: editor })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', recallLimit: 5 })
    const route = routes.find((item) => item.path.endsWith('/settings'))!

    const { res, out } = capture()
    await route.handler(settingsReq({ reset: ['recallLimit', 'recallInstructions'] }), res)

    expect(out.code).toBe(200)
    expect(editor.next()).toEqual({ keepHostOnly: 'yes' })
  })

  it('requires explicit confirmation before enabling lifecycle writes', async () => {
    const editor = makeConfigEditor({ vaultPath: 'C:/tmp/vault', catchupMode: 'check' })
    const { ctx, routes } = makeCtx({ fiber: { entry: editor.entry }, configEditor: editor })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', catchupMode: 'check' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!

    const declined = capture()
    await route.handler(settingsReq({ values: { catchupMode: 'write' }, confirmWrite: false }), declined.res)
    expect(declined.out.code).toBe(409)
    expect(JSON.parse(declined.out.body)).toMatchObject({ ok: false, field: 'catchupMode' })
    expect(editor.next()).toBeUndefined()

    const confirmed = capture()
    await route.handler(settingsReq({ values: { catchupMode: 'write' }, confirmWrite: true }), confirmed.res)
    expect(confirmed.out.code).toBe(200)
    expect(editor.next()).toEqual({ vaultPath: 'C:/tmp/vault', catchupMode: 'write' })
  })

  it('rejects a second settings write while the first editor update is pending', async () => {
    let release: (() => void) | undefined
    const entry = { name: 'settings-entry' }
    const edit = vi.fn(async (_entry: unknown, change: (current: Record<string, unknown>) => Record<string, unknown>) => {
      change({ vaultPath: 'C:/tmp/vault', catchupMode: 'check' })
      await new Promise<void>((resolve) => { release = resolve })
    })
    const { ctx, routes } = makeCtx({ fiber: { entry }, configEditor: { edit } })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', catchupMode: 'check' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!

    const first = capture()
    const firstWrite = route.handler(settingsReq({ values: { recallLimit: 9 } }), first.res)
    await Promise.resolve()
    expect(edit).toHaveBeenCalledTimes(1)

    for (const [input, error] of [
      [{ confirmWrite: null, reset: null, values: null }, 'values 必须是对象'],
      [{ confirmWrite: null, reset: null }, 'reset 必须是字段名数组'],
      [{ confirmWrite: null }, 'confirmWrite 必须是布尔值'],
    ] as const) {
      const invalid = capture()
      await route.handler(settingsReq(input), invalid.res)
      expect(invalid.out.code).toBe(400)
      expect(JSON.parse(invalid.out.body)).toEqual({ ok: false, error })
    }

    const second = capture()
    await route.handler(settingsReq({ values: { recallLimit: 10 } }), second.res)
    expect(second.out.code).toBe(409)
    expect(JSON.parse(second.out.body)).toMatchObject({ ok: false })
    expect(edit).toHaveBeenCalledTimes(1)

    release!()
    await firstWrite
    expect(first.out.code).toBe(200)
  })

  it('returns 409 when the config editor is unavailable', async () => {
    const { ctx, routes } = makeCtx({ fiber: { entry: { name: 'settings-entry' } } })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault', catchupMode: 'check' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!
    const { res, out } = capture()

    await route.handler(settingsReq({ values: { recallLimit: 9 } }), res)

    expect(out.code).toBe(409)
    expect(JSON.parse(out.body)).toEqual({ ok: false, error: '宿主不支持插件配置写入' })
  })

  it('returns 409 when the config editor entry is unavailable', async () => {
    const editor = makeConfigEditor({ vaultPath: 'C:/tmp/vault' })
    const { ctx, routes } = makeCtx({ configEditor: editor })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!
    const { res, out } = capture()

    await route.handler(settingsReq({ values: { recallLimit: 9 } }), res)

    expect(out.code).toBe(409)
    expect(editor.edit).not.toHaveBeenCalled()
  })

  it('returns 409 when the config editor rejects the edit', async () => {
    const entry = { name: 'settings-entry' }
    const edit = vi.fn(async () => { throw new Error('editor rejected') })
    const { ctx, routes } = makeCtx({ fiber: { entry }, configEditor: { edit } })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!
    const { res, out } = capture()

    await route.handler(settingsReq({ values: { recallLimit: 9 } }), res)

    expect(out.code).toBe(409)
    expect(JSON.parse(out.body)).toEqual({ ok: false, error: '宿主配置写入失败' })
  })

  it('returns 409 when the editor silently skips the change callback', async () => {
    const editor = makeConfigEditor({ vaultPath: 'C:/tmp/vault' }, { callChange: false })
    const { ctx, routes } = makeCtx({ fiber: { entry: editor.entry }, configEditor: editor })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!
    const { res, out } = capture()

    await route.handler(settingsReq({ values: { recallLimit: 9 } }), res)

    expect(out.code).toBe(409)
    expect(JSON.parse(out.body)).toEqual({ ok: false, error: '宿主配置编辑器未应用变更' })
  })

  it('does not bypass the editor when an old host only exposes fiber.update', async () => {
    const legacyUpdate = vi.fn(async () => {})
    const { ctx, routes } = makeCtx({ fiber: { update: legacyUpdate } as never })
    host.apply(ctx as never, { vaultPath: 'C:/tmp/vault' })
    const route = routes.find((item) => item.path.endsWith('/settings'))!
    const { res, out } = capture()

    await route.handler(settingsReq({ values: { recallLimit: 9 } }), res)

    expect(out.code).toBe(409)
    expect(legacyUpdate).not.toHaveBeenCalled()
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
    expect(routes).toHaveLength(12)
    const byPath = new Map(routes.map((r) => [r.path, r.kind]))
    expect(byPath.get('/api/dsh-unified-agent-memory/status')).toBe('exact')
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
    // The two answers to the 待确认 queue: `/accept` promotes ONE submission,
    // `/decide` rules on ONE queued conflict. Both are per-row on purpose; the
    // vault-wide `promoter --apply` behind a per-row button would decide the
    // other rows too while looking like it decided one.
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
    expect(routes).toHaveLength(12)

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

    expect(routes).toHaveLength(12)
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
