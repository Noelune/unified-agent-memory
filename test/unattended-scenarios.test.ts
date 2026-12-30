import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { DatabaseSync } from 'node:sqlite'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { catchupObservation, startMemoryCatchup, stopMemoryCatchup } from '../src/catchup-boot.ts'
import { parseAutonomy } from '../src/client/autonomy.ts'
import { defaultRecallDeps, makeRecallHandler, RECALL_FORM } from '../src/recall.ts'
import { buildAutonomyPayload } from '../src/route-autonomy.ts'
import { handleDoctor } from '../src/route-doctor.ts'
import { readStatusSnapshot } from '../src/status-snapshot.ts'
import { resolveConfig, runCore } from '../src/utils.ts'

const python = process.env.UAM_TEST_PYTHON ?? (process.platform === 'win32' ? 'python' : 'python3')
const core = join(process.cwd(), 'core')
const hour = 3_600_000
let root: string

afterEach(() => {
  stopMemoryCatchup()
  vi.useRealTimers()
  vi.unstubAllEnvs()
  if (root) rmSync(root, { recursive: true, force: true })
})

function inventory() {
  return readdirSync(root, { recursive: true, encoding: 'utf8' }).sort().flatMap(name => {
    const path = join(root, name)
    const info = statSync(path)
    return info.isFile() && !name.endsWith('-shm')
      ? [[name, info.mtimeMs, createHash('sha256').update(readFileSync(path)).digest('hex')]] : []
  })
}

function host(scenario: number) {
  root = mkdtempSync(join(tmpdir(), 'unattended-host-'))
  const original = { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }
  const event = (action: string) => JSON.parse(execFileSync(python, ['-B', join(core, 'tests/test_unattended_scenarios.py'),
    '--fixture', action, root, String(scenario), process.env.B22_CLOCK ?? ''], { env: original, encoding: 'utf8', stdio: 'pipe' }))
  const setup = event('prepare')
  for (const [name, value] of Object.entries(setup.env as Record<string, string>)) vi.stubEnv(name, value)
  const cfg = resolveConfig({ pythonPath: python, corePath: core, vaultPath: setup.env.UNIFIED_MEMORY_VAULT,
    catchupMode: 'write', recall: 'always', recallMinQueryChars: 1, recallInstructions: false, agentName: 'local-host' })
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
  const end = Date.parse(setup.end)
  const clock = (when: number) => {
    vi.setSystemTime(when)
    vi.stubEnv('B22_CLOCK', new Date(when).toISOString())
  }
  clock(Date.parse(setup.env.B22_CLOCK))
  const note = () => readFileSync(setup.note, 'utf8')
  const canonical = () => readdirSync(dirname(setup.note)).filter(name => name.endsWith('.md'))
    .map(name => readFileSync(join(dirname(setup.note), name), 'utf8')).join('')
  const rows = (statement: string, ...values: string[]) => {
    const uri = pathToFileURL(setup.database)
    uri.search = 'mode=ro&immutable=1'
    const db = new DatabaseSync(uri.href, { readOnly: true })
    try {
      return db.prepare(statement).all(...values)
    } finally {
      db.close()
    }
  }
  const audit = (action: string) => rows('SELECT operation_id,event_id,outcome FROM audit WHERE scope_id=? AND action=? ORDER BY id',
    setup.scope, action)
  type Result = Awaited<ReturnType<typeof runCore>>
  let completed: (result: Result) => void
  const runner = async () => {
    const result = await runCore(cfg, ['--json'], { module: 'unified_memory.catchup', keepOutputOnFailure: true })
    completed(result)
    return result
  }
  async function wake(mode: 'startup' | 'timer' | 'interrupt' | 'fail-index' = 'startup') {
    const pass = new Promise<Result>(resolve => { completed = resolve })
    vi.stubEnv('B22_INTERRUPT', mode === 'interrupt' ? 'after-create' : mode === 'fail-index' ? mode : '')
    if (mode === 'timer') {
      vi.stubEnv('B22_CLOCK', new Date(Date.now() + hour).toISOString())
      await vi.advanceTimersByTimeAsync(hour)
    } else {
      stopMemoryCatchup()
      expect(startMemoryCatchup(cfg, runner)).toBe('started')
    }
    const result = await pass
    await new Promise<void>(resolve => setImmediate(resolve))
    if (mode === 'interrupt') {
      expect(result.ok).toBe(false)
      expect(result.error?.includes('(47)')).toBe(true)
      expect(catchupObservation(cfg)?.state).toBe('failed')
      return
    }
    expect(result.ok, result.kind).toBe(mode !== 'fail-index')
    const report = JSON.parse(result.output)
    expect(catchupObservation(cfg)?.check?.runId).toBe(report.check.runId)
    return report
  }
  let request = 0
  async function recall(query: string, cross: boolean | 'pollute' = false, adopted?: boolean) {
    const warnings: string[] = []
    const deps = defaultRecallDeps(cfg, 'local-host', reason => warnings.push(reason))
    const prepare = deps.search
    let candidates: number | undefined
    deps.search = async (...args) => {
      const raw = await prepare(...args)
      const proposal = JSON.parse(raw)
      candidates = proposal.items.length
      if (cross === 'pollute') {
        const foreign = event('pollute')
        expect(proposal.items).not.toContainEqual(foreign)
        proposal.items.push(foreign)
        expect((await wake()).jobs.promote).toMatchObject({ conflicts: 1, quarantined: 1 })
        return JSON.stringify(proposal)
      }
      if (cross === true) clock(Date.parse(setup.boundary))
      return raw
    }
    const messages: { id?: string; role: string; content: { type: string; text: string }[]; source?: { form: string } }[] = [
      { role: 'user', content: [{ type: 'text', text: query }] },
    ]
    let received: string | undefined
    await makeRecallHandler(cfg, deps)({ step: 1, sessionId: 'local', requestId: `turn-${++request}`, messages }, async () => {
      const message = messages.find(item => item.source?.form === RECALL_FORM)
      received = message?.content[0].text ?? ''
      return message && { recallReceipt: { messageId: message.id, injected: true,
        ...(adopted === undefined ? {} : { adopted, injectedSources: ['canonical'] }) } }
    })
    expect(warnings).toEqual([])
    expect(candidates).toBeDefined()
    if (cross) expect(candidates).toBe(cross === 'pollute' ? 3 : 2)
    expect(received).toBeDefined()
    return received!
  }
  async function snapshot() {
    const before = inventory()
    const status = await readStatusSnapshot(cfg)
    expect(status.source).toBe('status')
    const doctor = scenario === 5 ? await handleDoctor(cfg) : null
    const response = buildAutonomyPayload(status, cfg.catchupMode, { scope: setup.scope }, catchupObservation(cfg), doctor)
    const parsed = parseAutonomy(response)
    expect(inventory()).toEqual(before)
    return parsed
  }
  async function compare(isolated: number, adopted: number | null = null) {
    clock(end + 1000)
    const parsed = await snapshot()
    expect(parsed.health.isolated).toBe(isolated)
    expect(parsed.health.inventory?.scopeId).toBe(setup.scope)
    expect(parsed.recall).toMatchObject({ initiated: request, adopted, feedbackCoverage: null })
    expect(parsed.recall.injected).toBe(audit('recall:confirmed').length)
    expect(audit('recall:initiated')).toHaveLength(request)
    return parsed
  }
  return { event, end, clock, wake, recall, compare, snapshot, note, audit, rows, canonical,
    notePath: setup.note as string, scope: setup.scope as string }
}

describe('B22 unattended host and real core', () => {
  it('1 明确更正：同源待证，独立实测后只注入新版本', async () => {
    const app = host(1)
    const before = app.note()
    expect(before).toContain('8443')
    expect((await app.wake()).jobs.adjudicate.暂缓).toBe(1)
    expect(app.note()).toBe(before)
    expect(await app.recall('同步端口')).not.toMatch(/8443|9443/)
    app.event('proof')
    expect((await app.wake('timer')).jobs.adjudicate.用新).toBe(1)
    const corrected = app.note()
    expect(corrected.split('## 已取代')[1]).toContain('8443')
    app.clock(app.end)
    expect((await app.wake()).jobs.adjudicate.checked).toBe(0)
    expect(app.note()).toBe(corrected)
    const received = await app.recall('同步端口')
    expect(received).toContain('9443')
    expect(received).not.toContain('8443')
    expect(app.audit('decide:用新')).toHaveLength(1)
    await app.compare(0)
  }, 45_000)

  it('2 重复重放：提交中断后只续回执，不重发未知投递', async () => {
    const app = host(2)
    const candidates = () => readdirSync(root, { recursive: true, encoding: 'utf8' })
      .filter(name => /digest-archive-.*\.md$/.test(name))
    expect(candidates()).toEqual([])
    await app.wake('interrupt')
    expect(candidates()).toHaveLength(1)
    expect((await app.wake()).archive.chunks).toBe(0)
    expect(app.event('deliver').queued).toBe('quarantined')
    app.event('replay')
    app.clock(app.end)
    expect((await app.wake()).coverage).toMatchObject({ complete: true, closed: 1, expected: 1 })
    expect(app.event('deliver').queued).toBe('quarantined')
    expect(readFileSync(join(root, 'provider.log'), 'utf8').split('\n').filter(value => value === 'delivery')).toHaveLength(1)
    expect(candidates()).toHaveLength(1)
    expect(app.audit('digest')).toHaveLength(1)
    expect(app.audit('submit')).toHaveLength(0)
    expect(app.audit('submit-duplicate')).toHaveLength(1)
    expect(app.audit('promote')).toHaveLength(1)
    expect(await app.recall('typecheck')).toContain('构建产物')
    expect((await app.compare(0)).system.coverage).toContain('1/1')
  }, 45_000)

  it('3 过期事实：跨午夜重验、向量缓存和降级均保留有效对照', async () => {
    const app = host(3)
    const original = app.note()
    expect((await app.wake()).jobs.vectors.eligible).toBe(2)
    expect(await app.recall('nimbus vector probe')).toContain('temporary orchid')
    const boundary = await app.recall('nimbus vector probe', true)
    expect(boundary).toContain('durable control')
    expect(boundary).not.toContain('temporary orchid')
    app.clock(app.end)
    expect((await app.wake()).jobs.vectors.eligible).toBe(1)
    const cached = await app.recall('nimbus vector probe')
    expect(cached).toContain('durable control')
    expect(cached).not.toContain('temporary orchid')
    vi.stubEnv('B22_PROVIDER', 'off')
    const degraded = await app.recall('cedar')
    expect(degraded).toContain('durable control')
    expect(degraded).not.toContain('temporary orchid')
    expect(app.audit('recall:degraded')).toHaveLength(1)
    expect(app.note()).toBe(original)
    expect((await app.compare(0)).recall.degraded).toBe(true)
  }, 45_000)

  it('4 低置信隔离：超时不放行，同源佐证只重审一个事实', async () => {
    const app = host(4)
    expect(app.note()).not.toMatch(/8011|8022/)
    expect((await app.wake()).jobs.promote.quarantined).toBe(2)
    for (const days of [7, 1]) {
      app.clock(app.end - days * 24 * hour)
      expect((await app.wake()).jobs.adjudicate.fact_reviews).toEqual([])
    }
    app.event('witness')
    app.clock(app.end - hour)
    expect((await app.wake()).jobs.adjudicate.fact_reviews).toMatchObject([{ status: 'held' }])
    app.clock(app.end)
    expect((await app.wake()).jobs.adjudicate.checked).toBe(0)
    expect(app.audit('fact:review')).toHaveLength(3)
    expect(app.audit('promote')).toHaveLength(1)
    expect(await app.recall('上传端口 下载端口')).not.toMatch(/8011|8022/)
    expect(await app.recall('typecheck')).toContain('构建产物')
    expect(app.note()).not.toMatch(/8011|8022/)
    expect(app.audit('decide:暂缓')).toEqual([])
    expect(new Set(app.audit('fact:hold').map(row => row.operation_id)).size).toBe(2)
    expect((await app.compare(2)).health.disputed).toBeNull()
  }, 45_000)

  it('5 索引漏收：失败不结案，重启后同版本复测并核对只读回执', async () => {
    const app = host(5)
    await app.wake()
    app.event('missed')
    const original = app.note()
    expect(app.rows('SELECT line FROM memories')).toEqual([])
    app.clock(app.end - hour)
    const failed = await app.wake('fail-index')
    expect(failed.check.result).toBe('failed')
    const gap = failed.jobs.doctor.cases.find((item: { code: string }) => item.code === 'index-stale')
    expect(gap).toMatchObject({ code: 'index-stale', before: 1, after: 1, status: 'failed' })
    const attempt = app.audit('repair').at(-1)!
    expect(attempt.outcome).toBe('failed')
    const recovery = () => app.audit('recover').filter(row => row.operation_id === attempt.operation_id)
    expect(recovery()).toEqual([])
    expect(app.rows('SELECT line FROM memories')).toEqual([])
    const restricted = expect.objectContaining({ code: 'unindexed-notes', verdict: '受限' })
    const negative = (await app.snapshot()).anomalies
    expect(negative).toContainEqual(restricted)
    expect(negative).toContainEqual(expect.objectContaining({
      incidentId: gap.incidentId, action: '执行失败：刷新索引', verdict: '处置失败',
    }))
    app.clock(app.end)
    const fixed = (await app.wake()).jobs.doctor.cases.find((item: { code: string }) => item.code === 'index-stale')
    expect(fixed).toMatchObject({ after: 0, added: [], status: 'verified', recheckedAttempt: gap.attemptId,
      receipt: { action: 'refresh-index', result: 'ran', version: gap.version, attemptId: gap.attemptId, incidentId: gap.incidentId } })
    expect(recovery().map(row => row.outcome)).toEqual(['recovered', 'verified'])
    expect(app.rows('SELECT doc,line FROM memories')).toEqual([{ doc: app.notePath, line: 'cedar durable control' }])
    const received = await app.recall('cedar')
    expect(received).toContain('durable control')
    expect(received).not.toContain('foreign orchard')
    expect(app.note()).toBe(original)
    const verified = (await app.compare(0)).anomalies
    expect(verified).toContainEqual(restricted)
    expect(verified).toContainEqual(expect.objectContaining({
      code: 'index-stale', incidentId: gap.incidentId, action: '已执行刷新索引', verdict: '已修复，复查通过',
    }))
    expect(existsSync(join(root, 'outside-read'))).toBe(false)
  }, 45_000)

  it('6 召回污染：降级候选临交付遇争议、隔离及异库混入，仅对实收项计采纳', async () => {
    const app = host(6)
    await app.wake()
    const original = app.note()
    const query = '同步端口 cedar'
    const delivered = await app.recall(query, 'pollute')
    expect(delivered).toContain('durable control')
    expect(delivered).not.toMatch(/8443|9443|quiet blossom|foreign orchard/)
    expect(app.audit('fact:hold')).toHaveLength(1)
    expect(app.audit('decide:暂缓')).toHaveLength(1)
    app.clock(app.end - hour)
    expect((await app.snapshot()).recall).toMatchObject({ initiated: 1, injected: 1, adopted: null, feedbackCoverage: null })
    app.clock(app.end)
    await app.wake()
    const replay = await app.recall(query, false, true)
    expect(replay).toContain('durable control')
    expect(replay).not.toMatch(/8443|9443|quiet blossom|foreign orchard/)
    expect(app.note()).toBe(original)
    const operations = (stage: string) => app.audit(`recall:${stage}`).map(row => row.operation_id)
    const initiated = operations('initiated')
    expect(new Set(initiated).size).toBe(2)
    for (const stage of ['degraded', 'admitted', 'confirmed']) expect(operations(stage)).toEqual(initiated)
    for (const stage of ['adopted', 'source:canonical']) expect(operations(stage)).toEqual(initiated.slice(1))
    expect((await app.compare(3, 1)).recall).toMatchObject({ injected: 2, feedbackRequests: 1, degraded: true })
  }, 45_000)

  it('7 遗忘误删恢复：预览不写，拒绝覆盖并发编辑，用户确认后重启保留双份备份', async () => {
    const app = host(7)
    const original = app.note()
    expect(original).toContain('^c-3333333333333333')
    await app.wake()
    const demoted = app.note()
    expect(demoted).not.toContain('violet sample')
    expect(await app.recall('violet')).not.toContain('violet sample')
    expect(app.rows('SELECT line FROM memories')).toEqual([])
    app.clock(app.end - hour)
    expect((await app.snapshot()).health.dormant).toBe(1)
    const before = inventory()
    const preview = app.event('preview')
    expect(preview.status).toBe('preview')
    expect(inventory()).toEqual(before)
    const backup = join(dirname(app.notePath), '情境信息', `_repair_backup_${preview.operation}`)
    expect(readFileSync(join(backup, '常用路径与环境.md'), 'utf8')).toBe(original)
    writeFileSync(app.notePath, demoted + 'concurrent edit\n')
    const edited = inventory()
    expect(app.event('conflict').status).toBe('conflict')
    expect(inventory()).toEqual(edited)
    writeFileSync(app.notePath, demoted)
    expect(app.event('confirm')).toMatchObject({ operation: preview.operation, status: 'restored' })
    const backups = () => inventory().filter(([path]) => String(path).includes('_repair_backup_'))
    const restored = backups()
    expect(restored.filter(([path]) => String(path).endsWith('manifest.json'))).toHaveLength(2)
    expect(restored).toEqual(expect.arrayContaining(before.filter(([path]) => String(path).includes('_repair_backup_'))))
    app.clock(app.end)
    await app.wake()
    expect(app.note()).toBe(original)
    expect(app.rows('SELECT claim_id,line FROM occurrences')).toEqual([{ claim_id: '3333333333333333', line: 2 }])
    expect(app.rows('SELECT doc,line,status FROM memories')).toEqual([{ doc: app.notePath, line: 'violet sample', status: 'active' }])
    expect(app.audit('recover').filter(row => row.outcome === 'recovered').map(row => row.operation_id))
      .toEqual([app.audit('demote')[0].operation_id])
    expect(await app.recall('violet')).toContain('violet sample')
    expect((await app.compare(0)).health).toMatchObject({ dormant: 0, effectiveFacts: 1 })
    expect(backups()).toEqual(restored)
  }, 45_000)

  it('8 多 Agent 并发写：同源去重，认领中断和锁超时后重启续办，异库独立', async () => {
    const app = host(8)
    expect(app.event('sources').queued).toEqual([])
    const race = app.event('race')
    expect(race.loser).toEqual({ status: 'failed', detail: 'TimeoutError' })
    expect(race.peerScope).not.toBe(app.scope)
    expect(race.peerWrites).toBe(1)
    expect(race.independent).toContain('foreign orchard')
    expect(race.independent).not.toMatch(/typecheck|pytest/)
    const pending = app.event('sources')
    expect(pending.intents).toEqual(['preparing'])
    expect(pending.claims).toHaveLength(1)
    expect(pending.queued).toHaveLength(1)
    expect(pending.archived).toEqual([])
    expect(app.canonical()).not.toMatch(/typecheck|pytest|foreign orchard/)
    expect(app.audit('promote')).toEqual([])
    const submitted = app.audit('submit')
    expect(submitted).toHaveLength(2)
    expect(app.audit('submit-duplicate')).toHaveLength(1)
    expect(submitted.map(row => row.operation_id)).toContain(app.audit('submit-duplicate')[0].operation_id)
    app.clock(app.end - hour)
    await app.wake()
    const written = app.canonical()
    for (const fact of ['typecheck', 'pytest']) expect(written.split(fact)).toHaveLength(2)
    expect(written).not.toContain('foreign orchard')
    const promoted = app.audit('promote')
    expect(promoted).toHaveLength(2)
    expect([...submitted, ...promoted].every(row => row.outcome === 'executed')).toBe(true)
    app.clock(app.end)
    await app.wake()
    expect(app.canonical()).toBe(written)
    expect(app.audit('submit')).toEqual(submitted)
    expect(app.audit('promote')).toEqual(promoted)
    const settled = app.event('sources')
    expect(settled).toMatchObject({ intents: [], claims: [], queued: [] })
    expect(settled.archived.sort()).toEqual([...pending.claims, ...pending.queued].sort())
    expect(await app.recall('typecheck')).toContain('构建产物')
    expect(await app.recall('pytest')).toContain('单元测试')
    expect((await app.compare(0)).health).toMatchObject({ effective: 2, effectiveFacts: 2 })
  }, 45_000)
})
