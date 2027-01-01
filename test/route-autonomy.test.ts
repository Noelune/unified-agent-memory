import { createHash } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as host from '../src/index.ts'
import * as catchup from '../src/catchup-boot.ts'
import { publishPatrol } from './doctor-fixture.ts'
import * as utils from '../src/utils.ts'
import { AUTONOMY_PATH } from '../src/route-autonomy.ts'
import { parseAutonomy } from '../src/client/autonomy.ts'
import { activityFeed } from '../src/client/activity.ts'
import { createPanelState } from '../src/client/types.ts'
import { SEARCH_PATH } from '../src/route-search.ts'
import type { RouteReq, RouteRes } from '../src/routes.ts'

vi.mock('../src/updater.ts', () => ({
  startUpdateWatch: vi.fn(),
  getUpdateInfo: () => ({ currentVersion: 'test', latestVersion: null, updateAvailable: null }),
  readInstalledVersion: () => null,
}))

const STATUS_PATH = '/api/dsh-unified-agent-memory/status'
const unknownRecall = { metadataVerified: false, window: null, initiated: null, injected: null, adopted: null,
  feedbackRequests: null, feedbackCoverage: null, bySource: null, degraded: null }
const unknownInventory = { metadataVerified: false, inventory: null, comparable: false, effectiveFacts: null,
  isolated: null, disputed: null, dormant: null, oldestBacklogHours: null, backlogState: 'unknown' }
type Handler = (req: RouteReq, res: RouteRes) => void | Promise<void>
let root: string
let vault: string
let indexPath: string

function boot(vaultPath = vault, config: Record<string, unknown> = {}) {
  const handlers = new Map<string, Handler>()
  const install = vi.fn()
  const services: Record<string, unknown> = {
    settings: { installSettingsSection: install },
    webServer: { register: (route: { path: string; handler: Handler }) => handlers.set(route.path, route.handler) },
  }
  const ctx = {
    tools: { register: vi.fn() },
    get: (name: string) => services[name],
    on: vi.fn(),
    logger: { warn: vi.fn() },
  }
  host.apply(ctx as never, { vaultPath, pythonPath: process.env.UAM_TEST_PYTHON ?? 'python', ...config })
  const request = async (path = AUTONOMY_PATH, options: Partial<RouteReq> = {}) => {
    const result = { code: 0, headers: {} as Record<string, string>, body: '' }
    await handlers.get(path)!({
      socket: { remoteAddress: '127.0.0.1' }, headers: { host: 'localhost' }, method: 'GET', ...options,
    }, {
      writeHead(code, headers) { result.code = code; result.headers = headers },
      end(body) { result.body = body ?? '' },
    })
    expect(result.headers['cache-control']).toBe('no-store')
    return { code: result.code, json: JSON.parse(result.body) }
  }
  return { request, change: install.mock.calls[0][4].onChange }
}

function seed(extra = '', verifiedNote = false) {
  const db = new DatabaseSync(indexPath)
  try {
    db.exec(`PRAGMA journal_mode = WAL;
      CREATE TABLE docs (path TEXT PRIMARY KEY, digest TEXT);
      CREATE TABLE doc_versions (path TEXT PRIMARY KEY, digest TEXT, verified_at INTEGER);
      CREATE TABLE embeddings (id TEXT);
      CREATE TABLE memories (status TEXT);
      CREATE TABLE audit (id INTEGER PRIMARY KEY, at TEXT, action TEXT, target TEXT, detail TEXT);
      ${extra}`)
    if (verifiedNote) {
      const note = join(vault, '50-Agent-Context', 'fixture.md')
      writeFileSync(note, '# fixture')
      db.prepare("INSERT INTO docs VALUES (?, 'digest')").run(note)
      db.prepare("INSERT INTO doc_versions VALUES (?, 'digest', unixepoch())").run(note)
    }
  } finally {
    db.close()
  }
}

function inventory() {
  return readdirSync(root, { recursive: true }).map(file => {
    const path = join(root, String(file))
    const stat = statSync(path)
    return [file, stat.mtimeMs, stat.isFile() && createHash('sha256').update(readFileSync(path)).digest('hex')]
  })
}

function status(data: Record<string, unknown>) {
  return { ok: true, output: JSON.stringify({ ok: true, command: 'status', data }) }
}

function activityFixture(extra: string) {
  const scope = createHash('sha256').update(vault).digest('hex').slice(0, 16)
  seed(`ALTER TABLE audit ADD COLUMN agent TEXT;
    ALTER TABLE audit ADD COLUMN batch_id TEXT;
    ALTER TABLE audit ADD COLUMN reason TEXT;
    ALTER TABLE audit ADD COLUMN incident_id TEXT;
    ALTER TABLE audit ADD COLUMN outcome TEXT;
    ALTER TABLE audit ADD COLUMN scope_id TEXT DEFAULT '${scope}';
    ALTER TABLE audit ADD COLUMN operation_id TEXT DEFAULT 'operation';
    ALTER TABLE audit ADD COLUMN object_id TEXT DEFAULT 'target';
    ALTER TABLE audit ADD COLUMN event_id TEXT;
    ALTER TABLE audit ADD COLUMN attempt_id TEXT;
    ALTER TABLE audit ADD COLUMN occurred_at TEXT;
    CREATE TRIGGER event_fixture AFTER INSERT ON audit BEGIN
      UPDATE audit SET event_id = coalesce(new.event_id, 'event-' || new.id),
        batch_id = CASE WHEN new.incident_id IS NOT NULL THEN 'repair-run' ELSE new.batch_id END WHERE id = new.id;
    END;
    ${extra}`)
  vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, index: { path: indexPath } }))
  const { request, change } = boot()
  const page = async (query = '') => (await request(AUTONOMY_PATH, { url: `${AUTONOMY_PATH}?${query}` })).json
  return { page, change }
}

beforeEach(() => {
  host._resetStatsCacheForTesting()
  root = realpathSync(mkdtempSync(join(tmpdir(), 'uam-autonomy-')))
  vault = join(root, 'vault')
  mkdirSync(join(vault, '50-Agent-Context'), { recursive: true })
  vi.stubEnv('UNIFIED_MEMORY_INDEX_DB', join(root, 'index.db'))
  const vaultId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
  indexPath = join(root, `index-${vaultId}.db`)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
  host._resetStatsCacheForTesting()
  rmSync(root, { recursive: true, force: true })
})

describe('GET /autonomy', () => {
  it.each(['complete', 'partial', 'gap', 'unverified', 'foreign', 'missing', 'invalid', 'empty', 'unconfirmed'])(
    'B19 separates measured requests from window verification and vault isolation: %s', async kind => {
      seed()
      const info = statSync(indexPath, { bigint: true })
      const indexVersion = createHash('sha256').update(`${info.size}:${info.mtimeNs / 100n * 100n}|-`).digest('hex')
      const scopeId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
      const end = Date.now() - 1000
      const window = { scopeId: kind === 'foreign' ? 'f'.repeat(16) : kind === 'unverified' ? 'wrong' : scopeId,
        indexVersion, unit: 'requests',
        coverage: ['partial', 'gap'].includes(kind) ? 'partial' : 'complete',
        from: new Date(end - (kind === 'invalid' ? 10 : 86_400_000)).toISOString(),
        to: new Date(end).toISOString(), asOf: new Date(end).toISOString(), initiated: kind === 'empty' ? 0 : 3,
        injected: kind === 'empty' ? 0 : kind === 'unconfirmed' ? null : 1, degraded: kind === 'partial' }
      vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, index: { path: indexPath,
        recallWindow: kind === 'missing' ? undefined : window } }))
      const before = inventory()
      const { json } = await boot().request()
      const recall = parseAutonomy(json).recall
      expect(inventory()).toEqual(before)
      if (kind === 'missing' || kind === 'foreign') {
        const reason = kind === 'foreign' ? 'scope_mismatch' : 'no_attributed_recall_window'
        expect(json.recall).toEqual(unknownRecall)
        expect(recall).toMatchObject({ initiated: null, injected: null, degraded: null })
        expect(json.unknown).toMatchObject({ recall: reason, 'recall.window': reason, 'recall.initiated': reason,
          'recall.injected': reason, 'recall.degraded': reason })
        expect(json.sources).toMatchObject({ status: 'status', recallScope: null, recallIndexVersion: null })
        expect(json.health.effective).toBe(0)
        return
      }
      if (kind === 'invalid' || kind === 'unverified') {
        expect(json.recall).toMatchObject({ metadataVerified: false, window: null })
        expect(recall.metadataVerified).toBe(false)
        expect(recall.window).toBeUndefined()
        expect(json.unknown['recall.window']).toBe(kind === 'invalid' ? 'recall_metadata_unverified' : 'scope_unverified')
      } else {
        expect(recall.metadataVerified).toBe(true)
        expect(recall.window).toMatchObject({ from: window.from, to: window.to, unit: 'requests', coverage: window.coverage })
      }
      expect(recall).toMatchObject({ initiated: window.initiated, injected: window.injected,
        degraded: ['gap', 'empty'].includes(kind) ? null : window.degraded, adopted: null, feedbackCoverage: null })
      if (kind === 'unconfirmed') expect(json.unknown['recall.injected']).toBe('host_receipt_unavailable')
      if (kind === 'gap') expect(json.unknown['recall.degraded']).toBe('incomplete_recall_observation')
      if (kind === 'empty') expect(json.unknown['recall.degraded']).toBe('no_applicable_requests')
    })

  const bySource = [{ category: 'canonical', injected: 2 }, { category: 'knowledge', injected: 1 }]
  const invalidSource = { category: 'unlisted/path', injected: 1 }
  it.each([
    { kind: 'positive', report: {}, coverage: 0.5 },
    { kind: 'negative', report: { adopted: 0, feedbackRequests: 2, feedbackCoverage: 1 }, coverage: 1 },
    { kind: 'partial', report: { coverage: 'partial' }, coverage: null },
    { kind: 'invalid', report: { feedbackCoverage: 0.75, bySource: [invalidSource] }, coverage: null },
    { kind: 'mixed', report: { bySource: [bySource[0], invalidSource] }, coverage: 0.5 },
    { kind: 'duplicate', report: { bySource: [bySource[0], bySource[0]] }, coverage: 0.5 },
    { kind: 'unresolved', report: { injected: null }, coverage: null },
    { kind: 'missing', report: { feedbackRequests: null }, coverage: null },
    { kind: 'no-receipts', report: { adopted: null, feedbackRequests: 0, feedbackCoverage: 0 }, coverage: null },
    { kind: 'unreported', report: { feedbackCoverage: undefined }, coverage: null },
    { kind: 'unchecked', report: { metadataVerified: false }, coverage: null },
  ])(
    'B20 exposes only measured feedback and scoped injection categories: $kind', async ({ kind, report, coverage }) => {
      seed()
      const info = statSync(indexPath, { bigint: true })
      const indexVersion = createHash('sha256').update(`${info.size}:${info.mtimeNs / 100n * 100n}|-`).digest('hex')
      const scopeId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
      const end = Date.now() - 2000
      const recallWindow = { scopeId, indexVersion, unit: 'requests', coverage: 'complete',
        from: new Date(end - 86_400_000).toISOString(), to: new Date(end).toISOString(), asOf: new Date(end + 1000).toISOString(),
        initiated: 3, injected: 2, adopted: 1, feedbackRequests: 1, feedbackCoverage: 0.5, bySource, ...report }
      const run = vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, index: { path: indexPath, recallWindow } }))
      const before = inventory()
      const { json } = await boot().request()
      expect(run).toHaveBeenCalledOnce()
      expect(inventory()).toEqual(before)
      expect(json.recall).toMatchObject({ initiated: 3, injected: recallWindow.injected, adopted: recallWindow.adopted,
        feedbackRequests: recallWindow.feedbackRequests, feedbackCoverage: coverage,
        bySource: kind === 'invalid' || kind === 'duplicate' ? null : kind === 'mixed' ? [bySource[0]] : bySource })
      expect(json.unknown['recall.feedbackCoverage']).toBe(kind === 'unreported' ? 'feedback_coverage_unknown'
        : coverage === null ? 'feedback_coverage_unverified' : undefined)
      if (kind === 'unchecked') {
        expect(json.recall).toMatchObject({ metadataVerified: false, window: null })
        expect(json.unknown['recall.window']).toBe('recall_metadata_unverified')
      }
      if (kind === 'missing') expect(json.unknown['recall.feedbackRequests']).toBe('feedback_unconfirmed')
      if (kind === 'no-receipts') expect(json.unknown['recall.adopted']).toBe('adoption_unconfirmed')
      expect({ window: null, ...parseAutonomy(json).recall }).toEqual(json.recall)
      expect(JSON.stringify(json)).not.toContain('unlisted/path')
    })

  it('reads existing legacy counts and safe field reasons with recording off, without manufacturing a window', async () => {
    vi.stubEnv('UNIFIED_MEMORY_RECALL', 'off')
    const run = vi.spyOn(utils, 'runCore')
      .mockResolvedValueOnce(status({ vault,
        health: { effective: 3, effectiveFacts: 2, isolated: 0, disputed: -1, unknown: { dormant: 'inventory_time_unverified' } },
        recall: { initiated: 4, adopted: 1, unknown: { injected: 'hidden-path/detail', feedbackRequests: 'feedback_unconfirmed' } },
        unknown: { 'health.disputed': 'not_reported', 'recall.injected': 'incomplete_recall_observation',
          'recall.feedbackRequests': 'not_reported', 'recall.degraded': 'hidden-path/detail' },
      }))
      .mockResolvedValueOnce(status({ vault }))
    const { request } = boot()
    const { json } = await request()
    expect(json.sources).toMatchObject({ status: 'index_unavailable', effective: 'reported_health' })
    expect(json.health).toEqual({ ...unknownInventory, effective: 3, effectiveFacts: 2, isolated: 0 })
    expect(json.recall).toEqual({ ...unknownRecall, initiated: 4, adopted: 1 })
    expect(json.unknown).toMatchObject({ 'health.disputed': 'invalid_count', 'health.dormant': 'inventory_time_unverified',
      'recall.injected': 'incomplete_recall_observation', 'recall.feedbackRequests': 'feedback_unconfirmed',
      'recall.degraded': 'incomplete_recall_observation', 'recall.window': 'scope_unverified' })
    expect(json.unknown.recall).toBeUndefined()
    expect(parseAutonomy(json).unknown).toEqual(json.unknown)
    expect(JSON.stringify(json)).not.toContain('hidden-path')
    expect((await request()).json).toMatchObject({ recall: unknownRecall, unknown: {
      recall: 'recall_recording_disabled', 'recall.injected': 'recall_recording_disabled' } })
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('passes through missing group reasons without overriding more specific field reasons', async () => {
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, unknown: {
      'health.inventory': 'inventory_time_unverified', 'health.dormant': 'not_reported',
      recall: 'recall_recording_disabled', 'recall.injected': 'host_receipt_unavailable',
    } }))
    const { json } = await boot().request()
    expect(json.health).toEqual({ ...unknownInventory, effective: null })
    expect(json.recall).toEqual(unknownRecall)
    expect(json.unknown).toMatchObject({ 'health.inventory': 'inventory_time_unverified',
      'health.isolated': 'inventory_time_unverified', 'health.dormant': 'not_reported',
      recall: 'recall_recording_disabled', 'recall.initiated': 'recall_recording_disabled',
      'recall.injected': 'host_receipt_unavailable' })
  })

  it.each(['health', 'recall'])('isolates nested foreign %s without losing the same-vault group', async group => {
    const scopeId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
    const foreign = 'f'.repeat(16)
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault,
      health: { effective: 2, isolated: 1, scopeId, inventory: { scopeId: group === 'health' ? foreign : scopeId } },
      recall: { initiated: 3, injected: 1, scopeId, window: { scopeId: group === 'recall' ? foreign : scopeId },
        bySource: [{ category: 'canonical', injected: 1 }] },
      unknown: { 'health.isolated': 'not_reported', 'recall.injected': 'not_reported' },
    }))
    const { json } = await boot().request()
    expect(json.ok).toBe(true)
    if (group === 'health') {
      expect(json.health).toEqual({ ...unknownInventory, effective: null })
      expect(json.unknown['health.isolated']).toBe('scope_mismatch')
      expect(json.recall).toMatchObject({ initiated: 3, injected: 1, bySource: [{ category: 'canonical', injected: 1 }] })
    } else {
      expect(json.recall).toEqual(unknownRecall)
      expect(json.unknown['recall.injected']).toBe('scope_mismatch')
      expect(json.health).toMatchObject({ effective: 2, isolated: 1 })
    }
  })

  it('reads the actual core inventory without another core call or a vault write', async () => {
    const context = join(vault, '50-Agent-Context')
    mkdirSync(join(context, '情境信息'))
    mkdirSync(join(context, '记忆遗忘区'))
    writeFileSync(join(context, '情境信息', '事实冲突待裁决.md'), '# Queue\n')
    writeFileSync(join(context, 'UI审美准则.md'), '- violet\n- amber\n')
    vi.stubEnv('UNIFIED_MEMORY_STATE_DIR', join(root, 'retry'))
    vi.stubEnv('UNIFIED_MEMORY_HOOK_STATE', join(root, 'hooks'))
    execFileSync(process.env.UAM_TEST_PYTHON ?? 'python', ['-B', '-c', [
      'from pathlib import Path', 'import sys', 'from unified_memory.infra.store import update_index',
      'update_index(Path(sys.argv[1]))',
    ].join('\n'), vault], { cwd: join(process.cwd(), 'core') })
    const before = inventory()
    const run = vi.spyOn(utils, 'runCore')
    const { json } = await boot().request()
    expect(run).toHaveBeenCalledTimes(1)
    expect(inventory()).toEqual(before)
    expect(parseAutonomy(json).health).toMatchObject({ effective: 2, effectiveFacts: 2, isolated: 0, disputed: 0,
      dormant: 0, comparable: true, backlogState: 'empty', oldestBacklogHours: null })
  }, 15000)

  it.each(['matched', 'empty', 'partial', 'foreign', 'changed', 'unchecked', 'invalid', 'excess', 'missing'])(
    'N06–N09 isolates foreign inventory and requires matching evidence for comparison: %s', async kind => {
      const empty = kind === 'empty'
      seed(empty ? '' : "INSERT INTO memories VALUES ('active'), ('active');", !empty)
      const info = statSync(indexPath, { bigint: true })
      const indexVersion = createHash('sha256').update(`${info.size}:${info.mtimeNs / 100n * 100n}|-`).digest('hex')
      const scopeId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
      const counts = { identity: 'vault-fact-v1', definition: 'isolated>disputed>dormant>effective',
        ...(kind === 'unchecked' && { metadataVerified: false }),
        version: 'a'.repeat(64), indexVersion, scopeId: kind === 'foreign' ? 'f'.repeat(16) : scopeId,
        asOf: new Date(Date.now() - 500).toISOString(), queues: ['retry', 'digest'], comparable: true,
        isolated: empty ? 0 : 2, disputed: empty ? 0 : 3, dormant: kind === 'partial' ? null : empty ? 0 : 4,
        effectiveFacts: kind === 'invalid' ? -1 : kind === 'excess' ? 3 : empty ? 0 : 1, backlogState: empty ? 'empty' : 'pending',
        oldestBacklogHours: empty ? null : 1.25 }
      const size = empty ? 0 : 1
      vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, memories: { count: size * 2, vectors: 0 },
        index: { path: indexPath, files: size, indexedFiles: size, missingFiles: 0, staleFiles: 0, fts5: true,
          verifiedAt: empty ? null : Math.floor(Date.now() / 1000) }, inventory: kind === 'missing' ? undefined : counts }))
      if (kind === 'changed') {
        const db = new DatabaseSync(indexPath)
        db.exec("UPDATE docs SET digest = 'new-version'")
        db.close()
      }
      const before = inventory()
      const { json } = await boot().request()
      const health = parseAutonomy(json).health
      expect(inventory()).toEqual(before)
      expect(health.effective).toBe(size * 2)
      expect(json.sources.effective).toBe('index_active_rows')
      if (kind === 'foreign' || kind === 'missing') {
        const reason = kind === 'foreign' ? 'scope_mismatch' : 'not_reported'
        expect(json.health).toEqual({ ...unknownInventory, effective: size * 2 })
        expect(health).toMatchObject({ isolated: null, disputed: null, dormant: null, effectiveFacts: null,
          oldestBacklogHours: null, comparable: false, metadataVerified: false })
        expect(json.unknown).toMatchObject({ 'health.inventory': reason, 'health.effectiveFacts': reason,
          'health.isolated': reason, 'health.disputed': reason, 'health.dormant': reason })
        if (kind === 'foreign') expect(json.unknown).toMatchObject({ 'health.backlogState': reason,
          'health.oldestBacklogHours': reason, 'health.comparable': reason })
        return
      }
      expect(health).toMatchObject({ isolated: counts.isolated, disputed: counts.disputed, dormant: counts.dormant,
        comparable: kind === 'matched' || empty, oldestBacklogHours: counts.oldestBacklogHours })
      expect(json.unknown['health.oldestBacklogHours']).toBeUndefined()
      const invalid = kind === 'invalid' || kind === 'excess'
      expect(health.effectiveFacts).toBe(invalid ? null : counts.effectiveFacts)
      expect(json.unknown['health.effectiveFacts']).toBe(invalid ? 'invalid_count' : undefined)
      if (kind === 'partial') expect(json.unknown['health.dormant']).toBe('not_reported')
      if (kind === 'changed' || kind === 'unchecked') {
        expect(json.health).toMatchObject({ inventory: null, metadataVerified: false, comparable: false })
        expect(health.inventory).toBeUndefined()
        expect(json.unknown['health.inventory']).toBe(kind === 'changed' ? 'index_version_unverified' : 'inventory_metadata_unverified')
        if (kind === 'changed') expect(json.sources.inventoryIndexVersion).not.toBe(indexVersion)
      } else {
        expect(health).toMatchObject({ metadataVerified: true, backlogState: counts.backlogState })
        expect(health.inventory).toMatchObject({ scopeId, indexVersion, version: counts.version, asOf: counts.asOf })
      }
    })

  it.each([
    ['complete', '已闭环 2/2 个来源版本'], ['empty', '本期无适用项'], ['gap', '仅覆盖已接入来源／全局覆盖未知'],
    ['missing', '仅覆盖已接入来源／全局覆盖未知'], ['wrong-vault', null], ['expired', null], ['invalid', null],
  ])('N05 projects only matching measured capture coverage: %s', async (kind, expected) => {
    const scopeId = createHash('sha256').update(vault).digest('hex').slice(0, 16)
    const receipt = { producer: 'capture-reconcile', version: 1, scopeId: kind === 'wrong-vault' ? 'other' : scopeId,
      observedAt: new Date(Date.now() - (kind === 'expired' ? 90_000_000 : 1000)).toISOString(),
      from: '2020-01-01T00:00:00Z', to: '2020-01-02T00:00:00Z', complete: !['gap', 'missing'].includes(kind!),
      expected: kind === 'empty' ? 0 : kind === 'missing' ? null : 2,
      closed: kind === 'empty' ? 0 : kind === 'missing' ? null : kind === 'gap' || kind === 'invalid' ? 1 : 2,
      unresolved: kind === 'gap' ? ['source_unavailable'] : kind === 'missing' ? ['manifest_unavailable'] : [] }
    const { page } = activityFixture(`CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT);
      INSERT INTO index_meta VALUES ('capture_coverage_v1', '${JSON.stringify(receipt)}');`)
    const before = inventory()
    const json = await page()
    const value = parseAutonomy(json).system.coverage
    if (expected === null) expect(value).toBeNull()
    else expect(value).toContain(expected)
    expect(String(value)).not.toContain('100%')
    expect(json.unknown['system.coverage']).toBe(['complete', 'empty'].includes(kind!) ? undefined : 'capture_coverage_unknown')
    expect(inventory()).toEqual(before)
  })

  it('N15–N17/R06 shares one patrol without borrowing the index batch, old action or unrelated check', async () => {
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault }))
    const { request } = boot()
    const raw = JSON.parse(publishPatrol(root, vault, 'issue'))
    const before = inventory()
    const active = (await request()).json
    expect(active).toMatchObject({ anomalyCheckId: raw.data.runId, batchId: null, anomalies: [{
      code: 'unindexed-notes', scope: 'index-scope', since: raw.data.incidents[0].since, action: '已执行复核范围', verdict: '受限',
    }] })
    expect(inventory()).toEqual(before)
    publishPatrol(root, vault, 'clean')
    const clean = JSON.parse(publishPatrol(root, vault, 'clean'))
    expect((await request()).json).toMatchObject({ anomalies: [], anomalyCheckId: clean.data.runId,
      system: { lastCheckId: clean.data.runId, lastCheckAt: clean.generatedAt, lastCheckResult: '检查通过', reason: null } })
    const other = vi.spyOn(catchup, 'catchupObservation').mockReturnValue({ state: 'failed', mode: null, doing: null,
      source: 'plugin', lastDoing: null, reason: 'catchup_failed', startedAt: null, finishedAt: null, heartbeatAt: null,
      nextDueAt: null, taskDueAt: null, check: { runId: 'unrelated', scope: 'patrol', result: 'failed', finishedAt: clean.generatedAt } })
    expect((await request()).json).toMatchObject({ anomalies: null, anomalyCheckId: null, system: { lastCheckResult: '检查失败' } })
    other.mockRestore()
    publishPatrol(root, vault, 'partial')
    expect((await request()).json.anomalies).toBeNull()
  }, 15000)

  it('N01–N04/M02 reads the heartbeat outside the cached index and exposes only the completed check', async () => {
    seed()
    const run = vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, index: { path: indexPath } }))
    const check = { scope: 'patrol' as const, runId: 'patrol-a', finishedAt: '2026-12-28T09:45:00Z', result: 'partial' as const }
    const observation = { state: 'running', mode: 'check' as const, doing: 'catchup', lastDoing: null, reason: null,
      source: 'plugin', check, nextDueAt: '2026-12-28T10:30:00Z', taskDueAt: null, heartbeatAt: '2026-12-28T09:55:00Z',
      startedAt: '2026-12-28T09:55:00Z', finishedAt: null }
    const runtime = vi.spyOn(catchup, 'catchupObservation').mockReturnValue(observation)
    const { request } = boot()
    const first = (await request()).json
    expect(first.system).toMatchObject({ mode: 'check', doing: 'catchup', lastCheckId: 'patrol-a',
      lastCheckAt: check.finishedAt, lastCheckResult: '检查部分完成', inspectionModelCalls: null, nextDueAt: observation.nextDueAt })
    expect(first.anomalies).toBeNull()
    runtime.mockReturnValue({ ...observation, state: 'stale', mode: null, doing: null, nextDueAt: null, lastDoing: 'catchup' })
    const second = (await request()).json
    expect(second.batchId).toBe(first.batchId)
    expect(second.system).toMatchObject({ state: 'stale', doing: null, nextDueAt: null, lastCheckAt: check.finishedAt })
    expect(run).toHaveBeenCalledTimes(1)
  })

  it('M03/M04 reads committed evidence beyond 500 rows, never deriving it from a page or a check', async () => {
    const expected = JSON.parse(execFileSync(process.env.UAM_TEST_PYTHON ?? 'python3', ['-B', '-c', `
import json, sys
from pathlib import Path
from unified_memory.infra.store.audit import _append_audit_row, audit_rows, record_audit
from unified_memory.infra.store.readonly import index_snapshot
from unified_memory.infra.store.schema import get_conn
vault = Path(sys.argv[1])
assert record_audit(vault, 'worker', 'delete', 'note')
first = audit_rows(vault, 1)[0]
conn = get_conn(vault)
with conn:
    for number in range(501):
        event = str(number)
        receipt = (event, event, None, event, first['scope_id'], None, '2000-01-01T00:00:00+00:00', 'failed', None)
        _append_audit_row(conn, 'worker', 'repair', 'note', '', receipt)
conn.close()
assert record_audit(vault, 'worker', 'check', 'note')
print(json.dumps(dict(activityCoveredSince=index_snapshot(vault)['activity_covered_since'], lastChangeAt=first['occurred_at'])))
`, vault], { cwd: join(process.cwd(), 'core'), encoding: 'utf8', stdio: 'pipe' }))
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, index: { path: indexPath } }))
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    const { request } = boot()
    const before = inventory()
    const { json } = await request()
    expect(expected.activityCoveredSince).toEqual(expect.any(String))
    expect(json).toMatchObject({ ...expected, activityPage: { truncated: true, complete: false } })
    expect(json.activity[0].at).not.toEqual(expected.activityCoveredSince)
    const next = await request(AUTONOMY_PATH, { url: `${AUTONOMY_PATH}?cursor=${json.activityPage.nextCursor}` })
    expect(next.json).toMatchObject({ ...expected, batchId: json.batchId, activityPage: { complete: false } })
    expect(inventory()).toEqual(before)
    const db = new DatabaseSync(indexPath)
    try {
      db.exec("UPDATE activity_range SET scope_id='different-vault'")
    } finally {
      db.close()
    }
    clock.mockReturnValue(131_000)
    expect((await request()).json).toMatchObject({ activityCoveredSince: null, lastChangeAt: null })
  })

  it('M03/M04 keeps old rows readable without assigning either global watermark', async () => {
    const { page } = activityFixture(`INSERT INTO audit(id, action, occurred_at, outcome)
      VALUES (1, 'promote', '2026-01-01T00:00:00Z', 'executed')`)
    expect(await page()).toMatchObject({ activity: [{ id: '1' }], activityPage: { complete: true },
      activityCoveredSince: null, lastChangeAt: null, unknown: { activityCoveredSince: 'continuous_range_unavailable',
        lastChangeAt: 'committed_change_unknown' } })
  })

  it('reads the Python writer’s committed group and never discloses its private evidence', async () => {
    execFileSync(process.env.UAM_TEST_PYTHON ?? 'python3', ['-B', '-c', `
from pathlib import Path
import sys
from unified_memory.infra.store.audit import execution_batch, record_audit
@execution_batch
def commit(vault):
    for event in ('first', 'second', 'first'):
        assert record_audit(vault, 'tester', 'decide:并存', 'hidden-target', 'hidden-detail',
                            operation='stable', object_key='same', event_key=event, reason_code='decision')
commit(Path(sys.argv[1]))
`, vault], { cwd: join(process.cwd(), 'core'), stdio: 'pipe' })
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, index: { path: indexPath } }))
    const { request } = boot()
    const { json } = await request()
    expect(json.activity).toHaveLength(1)
    expect(json.activity[0]).toMatchObject({ count: 2, adjudicationCount: 2, countScope: 'group', reason: '已记录裁决' })
    expect(json.activity[0].batchId).not.toEqual(json.batchId)
    expect(json.activity[0].at).toMatch(/\+00:00$/)
    expect(JSON.stringify(json)).not.toMatch(/hidden-|stable/)
    const data = parseAutonomy(json)
    expect(activityFeed({ ...createPanelState().autonomy, data }).groups[0]).toMatchObject({ count: 2, adjudicationCount: 2 })
  })

  it('M05/A05 keeps execution identity across observations and groups only same-scope, same-object events once', async () => {
    const { page } = activityFixture(`ALTER TABLE audit ADD COLUMN reason_code TEXT;
      INSERT INTO audit(id, action, batch_id, object_id, operation_id, event_id, outcome, reason_code) VALUES
        (1,'promote','run-a','one','op','first','executed','accepted'),
        (2,'promote','run-a','one','op','second','executed','accepted'),
        (3,'promote','run-a','one','op','second','executed','accepted'),
        (4,'promote','run-b','one','op','third','executed','accepted'),
        (5,'promote','run-a','two','op','fourth','executed','accepted'),
        (6,'promote','run-a','one','other','fifth','executed','accepted'),
        (7,'promote','run-a','one',NULL,'sixth','executed','not-approved'),
        (8,'promote','run-a','one','op','foreign','executed','accepted');
      UPDATE audit SET scope_id='other-vault' WHERE id=8;
      UPDATE audit SET occurred_at='2026-12-29T08:00:00.123+00:00', detail='private material', reason='private reason';`)
    const first = await page()
    expect(first.activity.map((item: { id: string }) => item.id)).toEqual(['7', '6', '5', '4', '2'])
    expect(first.activity.at(-1)).toMatchObject({ batchId: 'run-a', count: 2, countScope: 'group', objectId: 'one',
      operationId: 'op', at: '2026-12-29T08:00:00.123+00:00', reason: '已通过晋升检查' })
    expect(first.activity[0]).toMatchObject({ countScope: null, reason: null })
    expect(JSON.stringify(first)).not.toMatch(/private|foreign|not-approved/)
    host._resetStatsCacheForTesting()
    const second = await page()
    expect(second.batchId).not.toBe(first.batchId)
    expect(second.activity).toEqual(first.activity)
    const projected = parseAutonomy(second)
    expect(projected.activity!.at(-1)).toMatchObject({ batchId: 'run-a', count: 2, countScope: 'group' })
  })

  it('O14 withholds totals when the first group extends beyond the bounded window', async () => {
    const { page } = activityFixture(`WITH RECURSIVE seq(num) AS (VALUES(1) UNION ALL SELECT num+1 FROM seq WHERE num < 501)
      INSERT INTO audit(id, action, batch_id, reason) SELECT num, 'promote', 'long-run', '同一来源' FROM seq;`)
    const data = await page('limit=1')
    expect(data.activityPage.truncated).toBe(true)
    expect(data.activity).toMatchObject([{ batchId: 'long-run', count: null, countScope: 'partial' }])
    expect(data.activity[0].resultText).not.toMatch(/\d/)
  })

  it('A14 confirms only executed rulings, not submissions or deferrals in their batch', async () => {
    const { page } = activityFixture(`ALTER TABLE audit ADD COLUMN reason_code TEXT;
      INSERT INTO audit(action, batch_id, outcome, reason_code) VALUES
        ('submit','mixed','executed','submitted'), ('decide:暂缓','mixed','deferred','postponed'),
        ('decide:保留旧','mixed','executed','decision'), ('decide:保留旧','mixed','executed','decision');`)
    expect((await page()).activity).toMatchObject([
      { kind: 'decide', count: 2, adjudicationCount: 2 }, { result: 'deferred', adjudicationCount: null },
      { kind: 'submit', adjudicationCount: null },
    ])
  })

  it('preserves adjacent SQLite integers through projection, parsing, grouping, paging and reload', async () => {
    const { page } = activityFixture(`INSERT INTO audit(id, at, action) VALUES
      (9223372036854775806, '2026-01-02T03:04:05', 'submit'),
      (9223372036854775807, '2026-01-02T03:04:05', 'submit');`)
    const first = await page('limit=1')
    expect(first.ok).toBe(true)
    const second = await page(`cursor=${first.activityPage.nextCursor}`)
    const ids = ['9223372036854775807', '9223372036854775806']
    expect([first, second].map(body => parseAutonomy(body).activity![0].id)).toEqual(ids)
    const data = parseAutonomy(await page())
    expect(data.health).toMatchObject({ effective: 0, effectiveFacts: null, comparable: false })
    expect(first.sources.effective).toBe('index_active_rows')
    expect(first.unknown['health.effectiveVerification']).toBe('coverage_unknown')
    const feed = activityFeed({ ...createPanelState().autonomy, data })
    expect(feed.groups.map(group => group.latest.id)).toEqual(ids)
    expect((await page(`cursor=${first.activityPage.resumeCursor}`)).activity).toEqual([])
    host._resetStatsCacheForTesting()
    expect(parseAutonomy(await page()).activity!.map(row => row.id)).toEqual(ids)
  })

  it('keeps invalid audit identities unknown without assigning positions or grouping them', async () => {
    const { page } = activityFixture(`INSERT INTO audit(id, action, batch_id, reason) VALUES
      (0, 'repair', 'same', '修复。'), (-1, 'repair', 'same', '修复。');`)
    const body = await page()
    expect(body.activity).toMatchObject([{ id: null, count: null }, { id: null, count: null }])
    expect(body.unknown['activity[].id']).toBe('invalid_audit_id')
    expect(body.activityPage.resumeCursor).toBeNull()
  })

  it('rejects late search results after switching away and back without another read', async () => {
    const pending = Promise.withResolvers<{ ok: boolean; output: string }>()
    const run = vi.spyOn(utils, 'runCore').mockReturnValueOnce(pending.promise)
    const { request, change } = boot()
    const old = request(SEARCH_PATH, { url: `${SEARCH_PATH}?q=note` })
    change({ vaultPath: join(root, 'other') })
    change({ vaultPath: vault })
    pending.resolve({ ok: true, output: JSON.stringify({ ok: true, data: { results: [] } }) })
    expect((await old).json).toMatchObject({ ok: false, count: null, results: null })
    expect(run).toHaveBeenCalledOnce()
  })

  it('shares a real read transaction with status and never exposes notes or modifies the vault or index', async () => {
    seed(`INSERT INTO memories VALUES ('active'), ('superseded');
      INSERT INTO audit VALUES (7, '2026-01-02T03:04:05', 'promote', 'hidden-file', 'hidden-content'),
        (8, '2026-01-02T03:04:06', 'decide:并存', 'hidden-file', 'hidden-content'),
        (9, 'hidden-time', 'hidden-action', 'hidden-file', 'hidden-content');`, true)
    const run = vi.spyOn(utils, 'runCore')
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    const { request } = boot()
    const before = inventory()
    const [first, second] = await Promise.all([request(), request(STATUS_PATH)])
    expect(first.code).toBe(200)
    const { batchId, generatedAt } = first.json
    expect(batchId).toMatch(/^[a-f0-9]{32}$/)
    expect(new Date(generatedAt).toISOString()).toBe(generatedAt)
    expect(second.json).toMatchObject({ batchId, generatedAt, stats: { memories: 2 } })
    expect(first.json.activity.every((row: { batchId: unknown }) => row.batchId === null)).toBe(true)
    expect(first.json.unknown['activity[].batchId']).toBe('execution_batch_unavailable')
    expect(first.json.activity).toMatchObject([
      { id: '8', groupId: '8', at: '2026-01-02T03:04:06', kind: 'decide', result: 'coexist', resultText: '裁决：两种说法并存',
        reason: null, reasonState: 'unrecorded', object: 'conflict', count: 1 },
      { id: '7', groupId: '7', at: '2026-01-02T03:04:05', kind: 'promote', result: 'promoted', resultText: '晋升 1 条',
        reason: null, reasonState: 'unrecorded', object: 'memory', count: 1 },
    ])
    expect(first.json.health).toEqual({ ...unknownInventory, backlogState: 'empty', effective: 1, metadataVerified: true,
      inventory: expect.objectContaining({ scopeId: first.json.sources.inventoryScope, identity: 'vault-fact-v1',
        indexVersion: first.json.sources.inventoryIndexVersion, version: first.json.sources.inventoryVersion }) })
    expect(first.json.sources.effective).toBe('index_active_rows')
    expect(first.json.recall).toEqual(unknownRecall)
    expect(first.json.system).toMatchObject({
      mode: null, state: null, doing: null, reason: null, lastCheckAt: null, nextDueAt: null,
      coverage: null, inspectionModelCalls: null,
    })
    expect(first.json.anomalies).toBeNull()
    expect(first.json.unknown).toMatchObject({
      'system.coverage': 'capture_coverage_unknown',
      'system.inspectionModelCalls': 'inspection_model_calls_unknown',
      'recall.degraded': 'no_attributed_recall_window',
      'recall.feedbackCoverage': 'no_attributed_recall_window',
    })
    expect(JSON.stringify(first.json)).not.toContain('hidden-')
    expect(JSON.stringify(first.json)).not.toContain(root)
    clock.mockReturnValue(129_999)
    expect((await request()).json).toEqual(first.json)
    expect(run).toHaveBeenCalledTimes(1)
    clock.mockReturnValue(130_001)
    const next = (await request(STATUS_PATH)).json
    expect(next.batchId).not.toEqual(batchId)
    expect((await request()).json).toMatchObject({ batchId: next.batchId, generatedAt: next.generatedAt })
    expect(run.mock.calls.map(call => call[1])).toEqual(Array(2).fill(['status', '--json', '--snapshot']))
    expect(inventory()).toEqual(before)
  }, 15_000)

  it('does not treat legacy audit details as a restricted reason category', async () => {
    seed(`ALTER TABLE audit ADD COLUMN agent TEXT;
      INSERT INTO audit (id, action, agent, detail) VALUES
        (1, 'promote', 'source', '不可展示的事实'),
        (2, 'demote', 'forgetter', '不可展示的正文'),
        (3, 'repair', 'maintenance', '5 lines removed'),
        (4, 'decide:保留旧', 'adjudicator', '新依据只适用于测试环境。 [decision:${'a'.repeat(32)}]'),
        (5, 'decide:用新', 'adjudicator', '  并非所有来源都失效。 '),
        (6, 'decide:跳过', 'adjudicator', ' [decision:${'b'.repeat(32)}]'),
        (7, 'decide:并存', 'adjudicator', '不可展示的路径 /vault/note.md'),
        (8, 'decide:并存', 'adjudicator', '${'过长'.repeat(100)}'),
        (9, 'decide:用新', 'other', '不可展示的来源');`)
    const { request } = boot()
    const before = inventory()
    const { json } = await request()
    expect(json.activity).toMatchObject([
      { reason: null }, { reason: null }, { reason: null },
      { result: 'skip', reason: null, reasonState: 'unrecorded' },
      { result: 'replace', reason: null },
      { result: 'keep', resultText: '裁决：保留旧说法', reason: null },
      { kind: 'repair', result: 'changed', reason: null },
      { kind: 'demote', result: 'demoted', reason: null },
      { kind: 'promote', result: 'promoted', reason: null },
    ])
    expect(JSON.stringify(json)).not.toMatch(/不可展示|过长|decision:|lines removed|新依据|来源都失效/)
    const shared = (await request(STATUS_PATH)).json
    expect(shared.batchId).toBe(json.batchId)
    expect(JSON.stringify(shared)).not.toMatch(/新依据|来源都失效|activity/)
    expect(inventory()).toEqual(before)
  })

  it('groups non-adjacent matching receipts, not neighboring timestamps, different decisions or absent evidence', async () => {
    const { page } = activityFixture(`INSERT INTO audit (id, action, batch_id, reason) VALUES
      (1, 'promote', 'batch-one', '来源已经核对。'), (2, 'demote', 'batch-one', '来源已经核对。'),
      (3, 'promote', 'batch-one', '来源已经核对。'), (4, 'promote', 'batch-two', '来源已经核对。'),
      (5, 'promote', 'batch-one', '来源已经变更。'), (6, 'decide:用新', 'batch-one', '版本不同。'),
      (7, 'decide:并存', 'batch-one', '版本不同。'), (8, 'decide:并存', 'batch-one', '范围不同。'),
      (9, 'repair', NULL, '重复行。'), (10, 'repair', NULL, '重复行。'),
      (11, 'promote', 'batch-one', NULL), (12, 'promote', 'batch-one', NULL);
      UPDATE audit SET at = '2026-01-02T03:04:05';`)
    const before = inventory()
    const result = await page()
    expect(result.activity.map(({ id }: { id: string }) => id)).toEqual(['12', '11', '10', '9', '8', '7', '6', '5', '4', '3', '2'])
    expect(result.activity.at(-2)).toMatchObject({ count: 2, resultText: '晋升 2 条', reason: '来源已经核对。' })
    expect(result.activity.at(-2).batchId).toBe('batch-one')
    expect(inventory()).toEqual(before)
  })

  it('folds only correlated failures and resolves them only on explicit verification', async () => {
    const { page } = activityFixture(`INSERT INTO audit (id, action, incident_id, outcome, reason) VALUES
      (1, 'repair', 'incident-one', 'failed', '写入中断。'), (2, 'repair', 'incident-two', 'failed', '写入中断。'),
      (3, 'repair', 'incident-one', 'failed', '写入中断。'), (4, 'repair', 'incident-one', 'failed', '写入中断。'),
      (5, 'recover', 'incident-one', 'executed', '已重新写入。'), (6, 'repair', 'incident-two', 'failed', '写入中断。'),
      (7, 'recover', 'incident-two', 'verified', '复查没有缺口。'), (8, 'repair', 'incident-two', 'failed', '写入中断。'),
      (9, 'repair', NULL, 'failed', '写入中断。'), (10, 'repair', NULL, 'failed', '写入中断。'),
      (11, 'repair', 'incident-one', 'dry_run', '试算不是执行。');
      UPDATE audit SET at = printf('2026-01-02T03:04:%02d', id);`)
    const result = await page()
    expect(result.activity).toMatchObject([
      { id: '10', result: 'failed' }, { id: '9', result: 'failed' }, { id: '8', result: 'failed' },
      { id: '7', kind: 'recover', result: 'recovered', reason: '复查没有缺口。',
        attemptTimes: ['2026-01-02T03:04:02', '2026-01-02T03:04:06'] },
      { id: '5', kind: 'recover', result: 'pending_verification' },
      { id: '4', result: 'failed', resultText: '仍未恢复 · 已尝试 3 次', reason: '写入中断。',
        attemptTimes: ['2026-01-02T03:04:01', '2026-01-02T03:04:03', '2026-01-02T03:04:04'] },
    ])
    expect(JSON.stringify(result)).not.toMatch(/incident-|试算/)
  })

  it('keeps a stable group reference across retries, verification and a later recurrence', async () => {
    const { page } = activityFixture(`INSERT INTO audit (id, action, incident_id, outcome, reason)
      VALUES (1, 'repair', 'retry', 'failed', '索引不可读。');`)
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    const initial = await page()
    expect(initial.activity).toMatchObject([{ id: '1', groupId: '1', resultText: '修复失败' }])
    const db = new DatabaseSync(indexPath)
    try {
      const append = db.prepare('INSERT INTO audit (action, incident_id, outcome, reason) VALUES (?, ?, ?, ?)')
      append.run('repair', 'retry', 'failed', '索引不可读。')
      clock.mockReturnValue(131_000)
      const retry = await page(`cursor=${initial.activityPage.resumeCursor}`)
      expect(retry.activity).toMatchObject([{ id: '2', groupId: '1', result: 'failed', count: 2 }])
      append.run('recover', 'retry', 'verified', '复查通过。')
      clock.mockReturnValue(162_000)
      const verified = await page(`cursor=${retry.activityPage.resumeCursor}`)
      expect(verified.activity).toMatchObject([{ id: '3', groupId: '1', result: 'recovered', reason: '复查通过。' }])
      append.run('repair', 'retry', 'failed', '索引不可读。')
      clock.mockReturnValue(193_000)
      expect((await page()).activity).toMatchObject([{ id: '4', groupId: '4' }, { id: '3', groupId: '1' }])
    } finally {
      db.close()
    }
  })

  it('separates failed batches from retries, withheld reasons, and successful results', async () => {
    const { page } = activityFixture(`INSERT INTO audit (id, action, batch_id, outcome, reason) VALUES
      (1, 'repair', 'batch', 'failed', '重复行。'), (2, 'repair', 'batch', 'failed', '重复行。'),
      (3, 'repair', 'batch', 'executed', '重复行。'), (4, 'repair', 'batch', 'executed', '重复行。 '),
      (5, 'repair', 'batch', 'executed', '/hidden/a'), (6, 'repair', 'batch', 'executed', '/hidden/b'),
      (7, 'recover', 'batch', 'suggested', '尚未执行。');`)
    const { activity } = await page()
    expect(activity).toMatchObject([
      { id: '6', reasonState: 'withheld' }, { id: '5', reasonState: 'withheld' },
      { id: '4', reason: '重复行。 ' }, { id: '3', result: 'changed' },
      { id: '2', count: 2, result: 'failed', resultText: '修复失败 · 2 次' },
    ])
    expect(activity.at(-1)).not.toHaveProperty('attemptTimes')
  })

  it('pages whole groups past the original 20 rows and resumes after refresh without mixing new results into history', async () => {
    const { page } = activityFixture(`WITH RECURSIVE seq(num) AS (VALUES(1) UNION ALL SELECT num+1 FROM seq WHERE num < 24)
      INSERT INTO audit (id, action) SELECT num, 'promote' FROM seq;
      UPDATE audit SET batch_id = 'first', reason = '依据一致。' WHERE id IN (1, 24);`)
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    const first = await page()
    expect(first.activity).toHaveLength(20)
    expect(first.activityPage.complete).toBe(false)
    expect(first.activity[0]).toMatchObject({ id: '24', count: 2 })
    const { nextCursor, resumeCursor } = first.activityPage
    expect(nextCursor).toEqual(expect.any(String))
    expect(resumeCursor).toEqual(expect.any(String))
    expect((await page(`cursor=${resumeCursor}`)).activity).toEqual([])
    const db = new DatabaseSync(indexPath)
    try {
      db.exec(`INSERT INTO audit (id, action, batch_id, reason) VALUES
        (25, 'promote', 'first', '依据一致。'), (26, 'repair', NULL, NULL);`)
    } finally {
      db.close()
    }
    clock.mockReturnValue(131_000)
    const rest = await page(`cursor=${nextCursor}`)
    expect(rest.activity.map(({ id }: { id: string }) => id)).toEqual(['4', '3', '2'])
    expect(rest.activityPage.nextCursor).toBeNull()
    expect(rest.activityPage.complete).toBe(false)
    const updates = await page(`cursor=${resumeCursor}&limit=1`)
    expect(updates.activity).toMatchObject([{ id: '26' }])
    const tail = await page(`cursor=${updates.activityPage.nextCursor}`)
    expect(tail.activity).toMatchObject([{ id: '25', count: 3 }])
    expect(tail.activityPage.nextCursor).toBeNull()
    expect((await page(`cursor=${tail.activityPage.resumeCursor}`)).activity).toEqual([])
    expect((await page()).activity[0].id).toBe('26')
  })

  it('reports a gap and a usable restart position for invalid, deleted and wrong-scope cursors', async () => {
    const { page, change } = activityFixture(`INSERT INTO audit (id, action) VALUES (1, 'promote'), (2, 'repair');`)
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    const { activityPage } = await page('limit=1')
    for (const query of ['cursor=bad', 'cursor=', 'cursor=%zz', `cursor=${activityPage.nextCursor}&cursor=bad`]) {
      const invalid = await page(query)
      expect(invalid).toMatchObject({ activity: null, activityPage: { gap: true }, unknown: { activity: 'cursor_gap' } })
      expect((await page(`cursor=${invalid.activityPage.restartCursor}`)).activity).toHaveLength(2)
    }
    change({ vaultPath: vault, agentName: 'other' })
    expect((await page(`cursor=${activityPage.nextCursor}`)).activityPage.gap).toBe(true)
    const { resumeCursor } = (await page()).activityPage
    const db = new DatabaseSync(indexPath)
    try {
      db.exec('DELETE FROM audit WHERE id = 2;')
    } finally {
      db.close()
    }
    clock.mockReturnValue(131_000)
    expect((await page(`cursor=${resumeCursor}`)).activityPage.gap).toBe(true)
  })

  it('signals lost history rather than silently resuming at the newest record', async () => {
    const { page } = activityFixture('')
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    const empty = await page()
    expect(empty.activity).toEqual([])
    const db = new DatabaseSync(indexPath)
    try {
      db.exec(`WITH RECURSIVE seq(num) AS (VALUES(1) UNION ALL SELECT num+1 FROM seq WHERE num < 501)
        INSERT INTO audit (id, action) SELECT num, 'promote' FROM seq;`)
    } finally {
      db.close()
    }
    clock.mockReturnValue(131_000)
    const gap = await page(`cursor=${empty.activityPage.resumeCursor}`)
    expect(gap).toMatchObject({ activity: null, activityPage: { gap: true, truncated: true } })
    const latest = await page(`cursor=${gap.activityPage.restartCursor}&limit=999`)
    expect(latest.activity).toHaveLength(100)
    expect(latest.activityPage).toMatchObject({ gap: false, truncated: true })
    expect((await page(`cursor=${latest.activityPage.resumeCursor}`)).activity).toEqual([])
  })

  it('distinguishes measured zero and an empty audit from missing sources', async () => {
    const { request } = boot()
    const before = inventory()
    const missing = (await request()).json
    expect(missing).toMatchObject({
      generatedAt: null, batchId: null, activity: null, anomalies: null, health: { effective: null },
      sources: { status: 'index_unavailable' }, unknown: { activity: 'audit_unavailable' },
    })
    expect(inventory()).toEqual(before)
    seed()
    expect((await request()).json).toMatchObject({ activity: [], health: { effective: 0 }, anomalies: null })
  })

  it('shares a readable audit and measured active rows when status counts are unavailable', async () => {
    seed(`INSERT INTO audit VALUES (1, '2026-01-02T03:04:05', 'submit', '', '');`)
    const run = vi.spyOn(utils, 'runCore').mockResolvedValue(status({
      vault, memories: null, index: { path: indexPath, fts5: true, missingFiles: 0, staleFiles: 0 },
    }))
    const { request } = boot()
    const { batchId, generatedAt, stats } = (await request(STATUS_PATH)).json
    expect(stats).toBeNull()
    expect(batchId).toEqual(expect.any(String))
    expect((await request()).json).toMatchObject({
      batchId, generatedAt, activity: [{ kind: 'submit' }], health: { ...unknownInventory, effective: 0 },
      sources: { effective: 'index_active_rows' }, unknown: { 'health.effectiveVerification': 'verification_unknown' },
    })
    expect(run).toHaveBeenCalledTimes(1)
  })

  it('keeps measured zero active rows distinct from verified facts in a nonempty index', async () => {
    seed(`INSERT INTO memories VALUES ('superseded');`)
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({
      vault, memories: { count: 1, vectors: 0 },
      index: { path: indexPath, fts5: true, files: 1, indexedFiles: 1, verifiedAt: null, missingFiles: 0, staleFiles: 0 },
    }))
    expect((await boot().request()).json).toMatchObject({
      health: { ...unknownInventory, effective: 0 }, sources: { effective: 'index_active_rows', indexCondition: 'verification_unknown' },
      unknown: { 'health.effectiveVerification': 'verification_unknown', 'health.effectiveFacts': 'not_reported' },
    })
  })

  it.each(['missing table', 'conflicting total'])('never substitutes zero for unreadable active rows: %s', async kind => {
    seed(kind === 'missing table' ? 'DROP TABLE memories;' : "INSERT INTO memories VALUES ('active');")
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault, memories: { count: 0, vectors: 0 },
      index: { path: indexPath, fts5: true, missingFiles: 0, staleFiles: 0 } }))
    const { json } = await boot().request()
    expect(json).toMatchObject({ activity: [], health: { ...unknownInventory, effective: null },
      sources: { effective: null }, unknown: { 'health.effective': 'active_count_unavailable' } })
    expect(json.unknown['health.effectiveVerification']).toBeUndefined()
  })

  it('preserves index findings independently of an unreadable audit, without claiming recovery', async () => {
    seed(`DROP TABLE audit; INSERT INTO docs VALUES ('hidden-old', 'old');`)
    writeFileSync(join(vault, '50-Agent-Context', 'added.md'), '# added')
    const { request } = boot()
    const before = inventory()
    const { json } = await request()
    expect(json.activity).toBeNull()
    expect(json.health).toMatchObject({ effective: 0, effectiveFacts: null, comparable: false })
    expect(json.sources).toMatchObject({ effective: 'index_active_rows', indexCondition: 'incomplete' })
    expect(json.unknown).toMatchObject({ activity: 'audit_unavailable', 'health.effectiveVerification': 'incomplete' })
    expect(json.anomalies).toEqual(expect.arrayContaining([
      { code: 'index-missing-files', impact: 'incomplete_retrieval', since: null, action: null, verdict: null },
      { code: 'index-stale-files', impact: 'stale_retrieval', since: null, action: null, verdict: null },
    ]))
    expect(inventory()).toEqual(before)
  })

  it('does not start the core when unconfigured or when the guard rejects a request', async () => {
    const run = vi.spyOn(utils, 'runCore')
    const { request } = boot()
    expect((await request(AUTONOMY_PATH, { method: 'POST' })).code).toBe(405)
    expect((await request(AUTONOMY_PATH, { headers: { host: 'example.invalid' } })).code).toBe(403)
    expect((await request(AUTONOMY_PATH, { socket: { remoteAddress: '192.0.2.1' } })).code).toBe(403)
    const empty = boot('')
    expect((await empty.request()).json).toMatchObject({
      generatedAt: null, batchId: null, system: { state: 'unconfigured', coverage: null },
      activity: null, anomalies: null, health: { effective: null }, recall: { degraded: null },
    })
    expect(run).not.toHaveBeenCalled()
  })

  it('does not relabel expired evidence as current on a new read', async () => {
    seed(`INSERT INTO audit VALUES (3, 'hidden-time', 'repair', 'hidden-file', 'hidden-content');`)
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({
      vault, memories: { count: 0, vectors: 0 },
      index: { path: indexPath, fts5: false, verifiedAt: 1, missingFiles: 0, staleFiles: 0 },
    }))
    const { json } = await boot().request()
    expect(json.health).toEqual({ ...unknownInventory, effective: 0 })
    expect(json.sources).toMatchObject({ effective: 'index_active_rows', indexCondition: 'verification_expired' })
    expect(json.sources.indexVerifiedAt).toBe(1)
    expect(json.unknown['health.effectiveVerification']).toBe('verification_expired')
    expect(json.unknown['health.effective']).toBeUndefined()
    expect(json.anomalies[0].code).toBe('fts5-unavailable')
    expect(json.activity[0].at).toBeNull()
    expect(json.system.lastCheckAt).toBeNull()
  })

  it('does not turn zero vectors into a false degradation or zero feedback', async () => {
    seed()
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({
      vault,
      memories: { count: 0, vectors: 0 },
      index: { path: indexPath, fts5: true, missingFiles: 0, staleFiles: 0 },
    }))
    const { json } = await boot().request()
    expect(json.recall).toEqual(unknownRecall)
    expect(json.system).toMatchObject({ inspectionModelCalls: null })
    expect(json.unknown).toMatchObject({
      recall: 'no_attributed_recall_window',
      'recall.degraded': 'no_attributed_recall_window',
      'recall.feedbackCoverage': 'no_attributed_recall_window',
      'system.inspectionModelCalls': 'inspection_model_calls_unknown',
    })
  })

  it('fails closed on corrupt, unsuccessful, and wrong-scope source responses', async () => {
    seed()
    const run = vi.spyOn(utils, 'runCore')
      .mockResolvedValueOnce({ ok: true, output: 'broken' })
      .mockResolvedValueOnce({ ok: false, output: '', error: 'hidden-error' })
      .mockResolvedValueOnce(status({ vault: join(root, 'other'), index: { path: indexPath }, health: { isolated: 1 } }))
      .mockResolvedValueOnce(status({ memories: { count: null, vectors: 1 }, index: { fts5: true, path: join(root, 'other.db') },
        recall: { initiated: 1 }, health: { effective: 1 } }))
      .mockResolvedValueOnce(status({ vault, scopeId: 'f'.repeat(16), index: { path: indexPath }, recall: { initiated: 1 } }))
    const { request } = boot()
    for (const source of ['invalid_snapshot', 'read_failed', 'scope_changed', 'scope_changed', 'scope_changed']) {
      const { json } = await request()
      expect(json.ok).toBe(false)
      expect(json).toMatchObject({
        generatedAt: null, batchId: null, activity: null, anomalies: null, health: { ...unknownInventory, effective: null },
        recall: unknownRecall, sources: { status: source, effective: null, snapshot: null }, system: { state: null },
        unknown: { 'health.effective': source, 'health.inventory': source, 'recall.initiated': source, 'recall.window': source },
      })
      expect(JSON.stringify(json)).not.toContain('hidden-')
    }
    expect(run).toHaveBeenCalledTimes(5)
  })

  it('discards a late batch for both endpoints even if settings switch away and back', async () => {
    seed(`INSERT INTO memories VALUES ('active');`, true)
    const pending = Promise.withResolvers<ReturnType<typeof status>>()
    const run = vi.spyOn(utils, 'runCore').mockReturnValueOnce(pending.promise)
    const { request, change } = boot()
    const old = Promise.all([request(), request(STATUS_PATH)])
    change({ vaultPath: join(root, 'other') })
    change({ vaultPath: vault, pythonPath: process.env.UAM_TEST_PYTHON ?? 'python' })
    pending.resolve(status({
      vault, memories: { count: 1, vectors: 0 }, health: { isolated: 1 }, recall: { initiated: 1 },
      index: { path: indexPath, fts5: true, missingFiles: 0, staleFiles: 0 },
    }))
    const [autonomy, previous] = await old
    expect(autonomy.json).toMatchObject({ ok: false, batchId: null, activity: null, sources: { status: 'scope_changed' },
      health: { ...unknownInventory, effective: null }, recall: unknownRecall,
      unknown: { 'health.isolated': 'scope_changed', 'recall.initiated': 'scope_changed' } })
    expect(previous.json).toMatchObject({ batchId: null, stats: null })
    expect((await request()).json.health.effective).toBe(1)
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('names check mode as the limit for patrol and recall observations', async () => {
    seed()
    vi.spyOn(utils, 'runCore').mockResolvedValue(status({ vault }))
    const { json } = await boot(vault, { catchupMode: 'check' }).request()
    expect(json.system.configuredMode).toBe('check')
    expect(json.anomalies).toBeNull()
    expect(json.unknown.anomalies).toBe('check_mode_no_patrol')
    expect(json.unknown.recall).toBe('recall_recording_check_mode')
    expect(json.unknown['recall.window']).toBe('recall_recording_check_mode')
    expect(json.unknown['recall.injected']).toBe('recall_recording_check_mode')
  })
})
