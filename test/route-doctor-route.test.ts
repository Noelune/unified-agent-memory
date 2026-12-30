import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as host from '../src/index.ts'
import { DOCTOR_PATH } from '../src/route-doctor.ts'
import { publishPatrol } from './doctor-fixture.ts'
import type { RouteReq, RouteRes } from '../src/routes.ts'
import * as utils from '../src/utils.ts'

vi.mock('../src/updater.ts', () => ({ startUpdateWatch: vi.fn() }))

type Handler = (req: RouteReq, res: RouteRes) => void | Promise<void>
let root: string
let vault: string
let snapshot: string
const generatedAt = '2026-12-27T11:15:00.000Z'

function boot() {
  const handlers: Handler[] = []
  const install = vi.fn()
  const services: Record<string, unknown> = {
    settings: { installSettingsSection: install },
    webServer: { register(route: { path: string; handler: Handler }) {
      if (route.path === DOCTOR_PATH) handlers.push(route.handler)
    } },
  }
  host.apply({
    tools: { register: vi.fn() }, get: (name: string) => services[name], on: vi.fn(), logger: { warn: vi.fn() },
  } as never, { vaultPath: vault, agentName: 'observer' })
  expect(handlers).toHaveLength(1)
  const get = async (options: Partial<RouteReq> = {}) => {
    const out = { code: 0, body: '' }
    await handlers[0]({
      socket: { remoteAddress: '127.0.0.1' }, headers: { host: 'localhost' },
      method: 'GET', url: DOCTOR_PATH, ...options,
    }, {
      writeHead(code, headers) { out.code = code; expect(headers['cache-control']).toBe('no-store') },
      end(body) { out.body = body ?? '' },
    })
    return { code: out.code, json: JSON.parse(out.body) }
  }
  return { get, change: install.mock.calls[0][4].onChange }
}

function report(overrides = {}) {
  return JSON.stringify({
    ok: true, command: 'doctor', generatedAt,
    data: {
      vault, ok: true, index: { memories: 42, vectors: 3 }, conflicts: { count: 2 }, inbox: { count: 0 },
      canonical: { duplicateLines: [] }, orphanIndexes: { count: 1 },
      issues: [{ severity: 'warn', code: 'conflicts-pending', message: vault, hint: 'internal detail' }],
      ...overrides,
    },
  })
}

beforeEach(() => {
  root = realpathSync(mkdtempSync(join(tmpdir(), 'uam-doctor-')))
  vault = join(root, 'vault')
  mkdirSync(join(vault, '50-Agent-Context'), { recursive: true })
  vi.stubEnv('UNIFIED_MEMORY_INDEX_DB', join(root, 'index.db'))
  const vaultId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
  snapshot = join(root, `doctor-${vaultId}.json`)
  vi.spyOn(utils, 'runCore').mockResolvedValue({ ok: false, output: '', kind: 'crash' })
})

afterEach(() => {
  try {
    expect(utils.runCore).not.toHaveBeenCalled()
  } finally {
    vi.restoreAllMocks()
    vi.unstubAllEnvs()
    rmSync(root, { recursive: true, force: true })
  }
})

describe('GET /doctor snapshot', () => {
  it('reads the atomic patrol projection, rejects interrupted replacement and never rescans', async () => {
    const raw = publishPatrol(root, vault, 'issue')
    const { get } = boot()
    const inventory = () => readdirSync(root, { recursive: true }).map(file => [file, statSync(join(root, String(file))).mtimeMs])
    const before = inventory()
    const first = (await get()).json
    expect(first).toMatchObject({ ok: true, stale: false, counts: { memories: 2, duplicates: 0 },
      issues: [{ code: 'unindexed-notes' }], patrol: { incidents: [{ verdict: '受限', action: '已执行复核范围' }] } })
    expect(raw).not.toContain('internal-note')
    expect(raw).not.toContain(vault)
    expect((await get()).json).toEqual(first)
    expect(inventory()).toEqual(before)
    expect(publishPatrol(root, vault, 'interrupt')).toBe(raw)
    expect((await get()).json).toMatchObject({ ok: false, reason: 'publication_incomplete', stale: true,
      counts: null, generatedAt: first.generatedAt, issues: first.issues })
    publishPatrol(root, vault, 'clean')
    expect((await get()).json).toMatchObject({ ok: true, stale: false, issues: [] })
  }, 15000)

  it('does not treat an expired patrol or a copied foreign projection as current', async () => {
    const raw = JSON.parse(publishPatrol(root, vault, 'issue'))
    const { get } = boot()
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse(raw.expiresAt))
    expect((await get()).json).toMatchObject({ ok: false, stale: true, reason: 'expired_snapshot', counts: null })
    raw.data.vaultId = 'other'
    writeFileSync(snapshot, JSON.stringify(raw))
    expect((await get()).json).toMatchObject({ ok: false, reason: 'invalid_snapshot', issues: [] })
  })

  it('accepts a saved CLI envelope and does not remeasure changed files', async () => {
    const inbox = join(vault, '50-Agent-Context', 'Agent提交区')
    mkdirSync(inbox)
    writeFileSync(join(inbox, 'first.md'), '- first')
    const raw = execFileSync(process.env.UAM_TEST_PYTHON ?? 'python3', [
      '-B', '-m', 'unified_memory.memory', 'doctor', '--json',
    ], {
      env: { ...process.env, PYTHONPATH: join(process.cwd(), 'core'), UNIFIED_MEMORY_VAULT: vault },
      encoding: 'utf8',
    })
    writeFileSync(snapshot, raw)
    writeFileSync(join(inbox, 'second.md'), '- later change')
    const { get } = boot()
    const before = readdirSync(root, { recursive: true }).map(file => statSync(join(root, String(file))).mtimeMs)
    const first = await get()
    expect(first.json).toMatchObject({ status: 'ok', generatedAt: null, counts: { inbox: 1 } })
    expect(await get()).toEqual(first)
    expect(readdirSync(root, { recursive: true }).map(file => statSync(join(root, String(file))).mtimeMs)).toEqual(before)
  }, 10000)

  it('reads the last report repeatedly without inspecting or repairing the vault', async () => {
    const raw = report()
    writeFileSync(snapshot, raw)
    const { get } = boot()
    const files = readdirSync(root, { recursive: true })
    const modified = statSync(snapshot).mtimeMs
    const first = await get()
    expect(first).toMatchObject({ code: 200, json: {
      ok: true, status: 'ok', generatedAt,
      counts: { memories: 42, vectors: 3, conflicts: 2, inbox: 0, orphans: 1, duplicates: 0 },
      issues: [{ code: 'conflicts-pending', severity: 'warn' }],
    } })
    expect(JSON.stringify(first)).not.toContain(vault)
    expect(JSON.stringify(first)).not.toContain('internal detail')
    expect(await get({ url: `${DOCTOR_PATH}?repair=true&refresh=1` })).toEqual(first)
    expect(await get({ method: 'HEAD' })).toEqual(first)
    expect(readdirSync(root, { recursive: true })).toEqual(files)
    expect(statSync(snapshot).mtimeMs).toBe(modified)
    expect(readFileSync(snapshot, 'utf8')).toBe(raw)
  })

  it('does not create missing snapshots and sees the next published report', async () => {
    const { get } = boot()
    const first = await get()
    expect(first).toMatchObject({ code: 200, json: {
      ok: false, status: 'unavailable', counts: null, issues: [], generatedAt: null, reason: 'missing_snapshot',
    } })
    expect(await get()).toEqual(first)
    expect(readdirSync(root)).toEqual(['vault'])
    writeFileSync(snapshot, report())
    expect((await get()).json.issues).toHaveLength(1)
    writeFileSync(snapshot, report({ issues: [] }))
    expect((await get()).json).toMatchObject({ status: 'ok', issues: [] })
  })

  it('retains prior findings only as stale for the same scope after a read failure', async () => {
    const { get, change } = boot()
    writeFileSync(snapshot, report())
    const first = await get()
    writeFileSync(snapshot, '{')
    expect((await get()).json).toMatchObject({
      status: 'unavailable', reason: 'invalid_snapshot', stale: true, generatedAt,
      issues: first.json.issues, counts: null,
    })
    change({ vaultPath: vault, agentName: 'different' })
    expect((await get()).json).toMatchObject({ status: 'unavailable', generatedAt: null, issues: [] })
    change({ vaultPath: join(root, 'other') })
    expect((await get()).json).toMatchObject({ status: 'unavailable', generatedAt: null, issues: [] })
  })

  it.each([
    () => '{', () => '[]', () => report({ vault: root }), () => report({ issues: null }),
    () => report({ ok: false, issues: [] }), () => report({ issues: [{}] }),
    () => report().replace('"doctor"', '"status"'),
  ])('does not turn invalid or foreign snapshots into a clean bill %#', async raw => {
    writeFileSync(snapshot, raw())
    expect((await boot().get()).json).toMatchObject({
      ok: false, status: 'unavailable', reason: 'invalid_snapshot', issues: [], counts: null,
    })
  })

  it('does not follow a symlink to a report', async () => {
    const target = join(root, 'other.json')
    writeFileSync(target, report())
    symlinkSync(target, snapshot)
    expect((await boot().get()).json.status).toBe('unavailable')
  })

  it('does not deliver a late result after settings change, even when returning to the same vault', async () => {
    writeFileSync(snapshot, report())
    const { get, change } = boot()
    const started = get()
    change({ vaultPath: root })
    change({ vaultPath: vault, agentName: 'observer' })
    expect((await started).json).toMatchObject({ status: 'unavailable', reason: 'scope_changed', issues: [] })
    expect((await get()).json.status).toBe('ok')
  })

  it('rejects reports explicitly scoped to another agent', async () => {
    writeFileSync(snapshot, JSON.stringify({ ...JSON.parse(report()), agentName: 'other' }))
    expect((await boot().get()).json).toMatchObject({ status: 'unavailable', issues: [], counts: null })
  })

  it('preserves a reported failure without inventing measurements or a check time', async () => {
    writeFileSync(snapshot, JSON.stringify({ ok: true, command: 'doctor', data: {
      vault, ok: false, issues: [{ code: 'doctor-failed', severity: 'error', message: 'internal failure' }],
    } }))
    expect((await boot().get()).json).toMatchObject({
      status: 'ok', generatedAt: null, counts: null, issues: [{ code: 'doctor-failed', severity: 'error' }],
    })
  })

  it('preserves host, loopback and method restrictions', async () => {
    const { get } = boot()
    expect((await get({ method: 'POST' })).code).toBe(405)
    expect((await get({ headers: { host: 'other.example' } })).code).toBe(403)
    expect((await get({ socket: { remoteAddress: '192.0.2.1' } })).code).toBe(403)
  })
})
