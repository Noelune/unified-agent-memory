import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as host from '../src/index.ts'
import type { RouteReq, RouteRes } from '../src/routes.ts'
import { runCore } from '../src/utils.ts'

vi.mock('../src/updater.ts', () => ({ startUpdateWatch: vi.fn() }))
vi.mock('../src/utils.ts', async (original) => ({
  ...(await original<typeof import('../src/utils.ts')>()), runCore: vi.fn(),
}))

type Handler = (req: RouteReq, res: RouteRes) => void | Promise<void>

function mount(path: string) {
  const handlers: Handler[] = []
  const webServer = {
    register(route: { path: string; handler: Handler }) {
      if (route.path === path) handlers.push(route.handler)
    },
  }
  host.apply({
    tools: { register: vi.fn() },
    get: (name: string) => name === 'webServer' ? webServer : undefined,
    on: vi.fn(),
  } as never, { vaultPath: 'fixture' })
  expect(handlers).toHaveLength(1)
  return handlers[0]
}

describe.each(['accept', 'dismiss', 'decide'])('retired /%s', action => {
  const path = `/api/dsh-unified-agent-memory/${action}`
  let handler: Handler

  beforeEach(() => {
    vi.mocked(runCore).mockReset()
    handler = mount(path)
  })

  async function request(options: Partial<RouteReq> = {}) {
    const result = { code: 0, headers: {} as Record<string, string>, body: '' }
    const on = vi.fn(() => { throw new Error('body must not be consumed') })
    await handler({
      socket: { remoteAddress: '127.0.0.1' }, headers: { host: 'localhost' },
      url: path, method: 'POST', ...options, on,
    }, {
      writeHead(code, headers) { result.code = code; result.headers = headers },
      end(body) { result.body = body ?? '' },
    })
    expect(on).not.toHaveBeenCalled()
    expect(runCore).not.toHaveBeenCalled()
    expect(result.headers['cache-control']).toBe('no-store')
    return { ...result, json: JSON.parse(result.body) }
  }

  it.each([
    { host: 'localhost' },
    { host: 'localhost:3081', origin: 'http://localhost:3081' },
    { host: '[::1]:3081', origin: 'http://[::1]:3081' },
    { host: '127.0.0.1', 'sec-fetch-site': 'same-origin' },
    { host: 'localhost', 'content-length': '99999' },
  ])('refuses a local POST before reading the body: %j', async headers => {
    const out = await request({ headers })
    expect(out.code).toBe(405)
    expect(out.json).toMatchObject({ ok: false, reason: 'read-only' })
    expect(out.headers.Allow).toBe('')
  })

  it.each(['GET', 'HEAD', 'PUT', 'PATCH', 'DELETE'])('does not expose a %s fallback', async method => {
    expect((await request({ method })).code).toBe(405)
  })

  it.each([
    { socket: { remoteAddress: '192.0.2.1' } },
    { headers: {} },
    { headers: { host: 'other.example' } },
    { headers: { host: 'other.example', origin: 'http://other.example' } },
    { headers: { host: 'localhost', origin: 'http://other.example' } },
    { headers: { host: 'localhost', 'sec-fetch-site': 'cross-site' } },
  ])('keeps the original request guards: %j', async options => {
    expect((await request(options)).code).toBe(403)
  })
})
