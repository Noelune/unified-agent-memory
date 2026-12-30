import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as host from '../src/index.ts'
import { PREVIEW_PATH } from '../src/route-preview.ts'
import type { RouteReq, RouteRes } from '../src/routes.ts'

vi.mock('../src/updater.ts', () => ({ startUpdateWatch: vi.fn() }))

let root: string
let vault: string
let indexPath: string
let handler: (req: RouteReq, res: RouteRes) => void | Promise<void>
let change: (config: Record<string, unknown>) => void

beforeEach(() => {
  root = realpathSync(mkdtempSync(join(tmpdir(), 'uam-preview-')))
  vault = join(root, 'vault')
  const context = join(vault, '50-Agent-Context')
  const inbox = join(context, 'Agent提交区')
  mkdirSync(inbox, { recursive: true })
  writeFileSync(join(inbox, 'README.md'), '# inbox')
  writeFileSync(join(inbox, '前缀登记.md'), '# registry')
  writeFileSync(join(inbox, 'pending.md'), '- new submission')
  writeFileSync(join(context, 'recent.md'), '- recent note')
  vi.stubEnv('UNIFIED_MEMORY_INDEX_DB', join(root, 'index.db'))
  indexPath = join(root, `index-${createHash('sha256').update(vault).digest('hex').slice(0, 16)}.db`)
  const webServer = {
    register(route: { path: string; handler: typeof handler }) {
      if (route.path === PREVIEW_PATH) handler = route.handler
    },
  }
  const install = vi.fn()
  const services: Record<string, unknown> = { webServer, settings: { installSettingsSection: install } }
  host.apply({
    tools: { register: vi.fn() }, get: (name: string) => services[name], on: vi.fn(), logger: { warn: vi.fn() },
  } as never, { vaultPath: vault, pythonPath: process.env.UAM_TEST_PYTHON ?? 'python3' })
  change = install.mock.calls[0][4].onChange
})

afterEach(() => {
  vi.unstubAllEnvs()
  rmSync(root, { recursive: true, force: true })
})

function inventory() {
  return readdirSync(root, { recursive: true }).map(file => {
    const path = join(root, String(file))
    const stat = statSync(path)
    return [file, stat.mtimeMs, stat.isFile() && createHash('sha256').update(readFileSync(path)).digest('hex')]
  })
}

async function request(query = '', method = 'GET') {
  const out = { code: 0, body: '' }
  await handler({
    method, socket: { remoteAddress: '127.0.0.1' }, headers: { host: 'localhost' }, url: PREVIEW_PATH + query,
  }, {
    writeHead(code) { out.code = code }, end(body) { out.body = body ?? '' },
  })
  return { code: out.code, json: JSON.parse(out.body) }
}

describe('read-only panel previews', () => {
  it('discards a preview if the vault changes mid-read', async () => {
    const pending = request('?view=pending')
    change({ vaultPath: root })
    expect((await pending).json).toMatchObject({ ok: false, reason: 'scope_changed', items: [] })
  })

  it('lists existing notes and conflicts without creating an index', async () => {
    const before = inventory()
    expect((await request()).json).toMatchObject({
      view: 'pending', ok: true, count: 1, items: [{ name: 'pending.md', untrusted: true }],
    })
    expect((await request('?view=recent')).json).toMatchObject({
      view: 'recent', ok: true, count: 1, items: [{ name: 'recent.md', untrusted: true }],
    })
    expect((await request('?view=conflicts')).json).toMatchObject({ view: 'conflicts', ok: true, items: [] })
    expect((await request('?view=forgetting')).json).toMatchObject({ view: 'forgetting', ok: false })
    expect((await request('?view=pending', 'POST')).code).toBe(405)
    expect(inventory()).toEqual(before)
  }, 15000)

  it('uses the existing active rows without refreshing or migrating the index', async () => {
    const db = new DatabaseSync(indexPath)
    try {
      db.exec(`PRAGMA journal_mode = WAL;
        CREATE TABLE memories (id TEXT, doc TEXT, line TEXT, type TEXT, importance REAL, access_count INTEGER, status TEXT);
        INSERT INTO memories VALUES ('old', 'gone.md', 'gone', 'fact', 0, 0, 'superseded'),
          ('high', 'notes/other.md', 'often used', 'fact', 1, 5, 'active'),
          ('low', 'notes/recent.md', 'rarely used', 'fact', 0.2, 0, 'active');`)
    } finally {
      db.close()
    }
    const before = inventory()
    const first = await request('?view=forgetting&limit=1')
    expect(first.json).toMatchObject({
      ok: true, view: 'forgetting', count: 1,
      items: [{ id: 'low', doc: 'recent.md', line: 'rarely used', accessCount: 0, untrusted: true }],
    })
    expect(await request('?view=forgetting&limit=1', 'HEAD')).toEqual(first)
    expect(inventory()).toEqual(before)
  }, 10000)

  it('does not recreate or repair an unreadable index', async () => {
    writeFileSync(indexPath, 'not a database')
    const before = inventory()
    expect((await request('?view=forgetting')).json.ok).toBe(false)
    expect(inventory()).toEqual(before)
  })
})
