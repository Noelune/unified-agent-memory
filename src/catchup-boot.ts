/**
 * catchup-boot — missed-run recovery for the lifecycle schedules, run by dsh.
 *
 * The two OS schedules registered by `setup.py cron` — daily promotion at
 * 03:00 and weekly forgetting Monday 04:00 — fire whether or not an agent is
 * running. When they fire while dsh is offline (machine off/asleep, app
 * closed), the runs are missed and the vault silently stops receiving
 * promotions. dsh is this project's primary lifecycle owner, so the plugin
 * makes "catch up when the agent next comes online" concrete: on boot, and
 * then hourly (a desktop app stays open across schedule boundaries), it asks
 * the Python core what is overdue and lets it replay exactly what the missed
 * cron would have run.
 *
 * The run stamps live in the vault (`50-Agent-Context/调度状态.json`), written
 * by every successful lifecycle run from any entry point. A check with
 * nothing due reads one JSON file and runs nothing, a synced fleet cannot
 * double-run, and a failed catch-up leaves the job due so the next boot
 * retries it — the pass is safe to fire often and to lose.
 *
 * @module src/catchup-boot
 */

import { isTestProcess } from './test-env.ts'
import { runCore } from './utils.ts'
import type { PluginConfig } from './types.ts'

/** What the catch-up core invocation must look like, for tests. */
export type CatchupRunner = (
  cfg: PluginConfig,
) => Promise<{ ok: boolean; output: string; error?: string; kind?: string }>

/** Re-check cadence. The stamps make extra checks free; this only bounds how
 * long a missed run can go unnoticed on an app that never restarts. */
const RECHECK_MS = 60 * 60 * 1000

/** Promotion can legitimately take minutes on a big vault; the tool-path
 * 25s ceiling would kill almost every real catch-up. */
const CATCHUP_TIMEOUT_MS = 10 * 60 * 1000

/**
 * What the last catch-up pass found, as the status route and the panel need it.
 *
 * The pass itself was write-only until now: it ran on a timer, logged nothing,
 * and its result was reachable only through `catchupSummary()` — an export no
 * caller ever used. A user had no way to tell "promotion ran at boot" from
 * "promotion has been silently failing for a week", which is the one question a
 * lifecycle owner has to be able to answer.
 */
export interface CatchupState {
  /** True once a pass has produced a report (success or failure). */
  ran: boolean
  /** The pass's own verdict line, or the failure's first line. */
  detail: string | null
  /** ISO timestamp of the last pass, or null before the first one finishes. */
  at: string | null
  /** True when the last pass reported a job failure or could not run at all. */
  failed: boolean
}

let lastState: CatchupState = { ran: false, detail: null, at: null, failed: false }

let started = false
let owner: PluginConfig | undefined
let scope: string | undefined
let generation = 0
let timer: ReturnType<typeof setTimeout> | undefined
let launch: ReturnType<typeof setImmediate> | undefined
let watchdog: ReturnType<typeof setTimeout> | undefined
let nextWake: number | null = null
let wake: (() => void) | undefined
let activePass = false
let pendingScope = false

type Check = { runId: string; finishedAt: string; result: 'complete' | 'partial' | 'failed'; scope: 'due' | 'patrol' }
interface Runtime {
  state: 'running' | 'idle' | 'failed' | 'timeout'
  startedAt: number | null
  finishedAt: number | null
  mode: 'check' | 'write' | null
  taskDueAt: string | null
  check: Check | null
}
let runtime: Runtime | null = null

function scopeOf(cfg: PluginConfig) {
  const configPath = 'coreConfigPath' in cfg ? cfg.coreConfigPath : null
  return JSON.stringify([cfg.vaultPath, cfg.agentName, cfg.pythonPath, cfg.corePath, configPath,
    cfg.catchupMode, process.env.UNIFIED_MEMORY_INDEX_DB])
}

export function refreshCatchupScope(cfg: PluginConfig, immediate = false) {
  if (owner !== cfg || scope === scopeOf(cfg)) return
  scope = scopeOf(cfg)
  generation++
  clearTimeout(timer)
  timer = undefined
  runtime = null
  nextWake = null
  lastState = { ran: false, detail: null, at: null, failed: false }
  armWake()
  if (immediate && wake) {
    if (activePass) {
      pendingScope = true
      return
    }
    if (launch) clearImmediate(launch)
    launch = setImmediate(() => {
      launch = undefined
      wake?.()
    })
  }
}

function armWake(taskDueAt: string | null = null) {
  if (!wake) return
  clearTimeout(timer)
  const now = Date.now()
  const due = taskDueAt && validTime(taskDueAt) ? Date.parse(taskDueAt) : Number.NaN
  const fallback = now + RECHECK_MS
  const existing = nextWake !== null && nextWake > now ? nextWake : fallback
  const target = Number.isFinite(due) && due > now ? Math.min(due, existing) : existing
  nextWake = target
  timer = setTimeout(() => {
    timer = undefined
    // The timer has fired, so nextWake is now in the past. Move it to a
    // future slot before starting the pass; otherwise catchupObservation()
    // sees now >= nextWake and reports a live hourly pass as stale/expired.
    nextWake = Date.now() + RECHECK_MS
    wake?.()
  }, Math.max(0, target - now))
  timer.unref?.()
}

function iso(time: number | null) {
  return time === null ? null : new Date(time).toISOString()
}

function validTime(value: unknown): value is string {
  return typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
    && Number.isFinite(Date.parse(value))
}

function receipt(output: string, start: number, end: number) {
  try {
    const report = JSON.parse(output)
    if (report.source === 'lifecycle_once') return null
    const mode: Runtime['mode'] = report.effectiveMode === 'check' || report.effectiveMode === 'write'
      ? report.effectiveMode : null
    const check = report.check as Check | undefined
    const valid = mode && check && typeof check.runId === 'string' && /^[\w-]{1,80}$/.test(check.runId)
      && validTime(check.finishedAt) && Date.parse(check.finishedAt) >= start && Date.parse(check.finishedAt) <= end
      && check.scope === (mode === 'check' ? 'due' : 'patrol') && ['complete', 'partial', 'failed'].includes(check.result)
    return { mode, check: valid ? check : null, taskDueAt: validTime(report.taskDueAt) ? report.taskDueAt : null }
  } catch {
    return null
  }
}

export function catchupObservation(cfg: PluginConfig) {
  if (owner) refreshCatchupScope(owner)
  if ((!timer && !activePass) || !cfg.vaultPath || cfg.catchupMode === 'invalid' || scope !== scopeOf(cfg)) return null
  const now = Date.now()
  const heartbeat = runtime?.finishedAt ?? runtime?.startedAt ?? null
  const expired = heartbeat !== null && (now < heartbeat || now - heartbeat >= RECHECK_MS
    || (runtime?.startedAt != null && heartbeat < runtime.startedAt) || nextWake === null || now >= nextWake
    || (runtime?.state === 'running' && now - heartbeat >= CATCHUP_TIMEOUT_MS))
  const state = expired ? 'stale' : runtime?.state ?? null
  return {
    source: 'plugin', state, mode: expired ? null : runtime?.mode ?? null,
    doing: state === 'running' ? 'catchup' : null,
    lastDoing: expired && runtime?.state === 'running' ? 'catchup' : null,
    reason: expired ? 'heartbeat_expired' : state === 'failed' ? 'catchup_failed' : state === 'timeout' ? 'catchup_timeout' : null,
    startedAt: iso(runtime?.startedAt ?? null), finishedAt: iso(runtime?.finishedAt ?? null), heartbeatAt: iso(heartbeat),
    nextDueAt: !expired && nextWake !== null && nextWake > now ? iso(nextWake) : null,
    taskDueAt: expired ? null : runtime?.taskDueAt ?? null, check: runtime?.check ?? null,
  }
}

/**
 * What `startMemoryCatchup` decided. Only `started` schedules a pass; the
 * others are explicit so a caller (or a test) can tell a skip from a start.
 */
export type CatchupStart = 'started' | 'already-started' | 'no-vault' | 'skipped-test-process' | 'invalid-mode'

/** One-line summary of the last pass; null before the first one. */
export function catchupSummary(): string | null {
  return lastState.detail
}

/** The whole last-pass record, for the status payload. */
export function catchupState(cfg?: PluginConfig): CatchupState {
  if (cfg && scope !== scopeOf(cfg)) return { ran: false, detail: null, at: null, failed: false }
  return { ...lastState }
}

export function stopMemoryCatchup(cfg?: PluginConfig): void {
  if (cfg && owner !== cfg) return
  generation++
  clearTimeout(timer)
  if (launch) clearImmediate(launch)
  clearTimeout(watchdog)
  timer = launch = watchdog = undefined
  wake = undefined
  activePass = false
  pendingScope = false
  owner = scope = undefined
  runtime = null
  nextWake = null
  started = false
  lastState = { ran: false, detail: null, at: null, failed: false }
}

export function _resetCatchupForTesting(): void {
  stopMemoryCatchup()
}

/** Run `python -m unified_memory.catchup --json` via the real core. */
const defaultRunner = async (cfg: PluginConfig, onSpawn?: () => void) => {
  const env = cfg.catchupMode === 'check' ? { UNIFIED_MEMORY_CATCHUP_MODE: 'check' } : undefined
  return runCore(cfg, cfg.catchupMode === 'check' ? ['--check', '--json'] : ['--json'], {
    module: 'unified_memory.catchup',
    timeoutMs: CATCHUP_TIMEOUT_MS,
    onSpawn,
    env,
    keepOutputOnFailure: true,
  })
}

async function pass(cfg: PluginConfig, runner: CatchupRunner): Promise<void> {
  const passId = ++generation
  const start = Date.now()
  const current = () => passId === generation && scope === scopeOf(cfg)
  const previous = runtime?.check ?? null
  const onSpawn = () => {
    if (current()) runtime = { state: 'running', startedAt: Date.now(), finishedAt: null, mode: null, taskDueAt: null, check: previous }
  }
  const timeout = () => {
    if (!current()) return
    generation++
    const end = Date.now()
    runtime = { state: 'timeout', startedAt: runtime?.state === 'running' ? runtime.startedAt : null,
      finishedAt: end, mode: null, taskDueAt: null, check: null }
    lastState = { ran: true, failed: true, at: iso(end), detail: 'catch-up timed out' }
  }
  const expired = new Promise<undefined>(resolve => {
    watchdog = setTimeout(() => {
      timeout()
      resolve(undefined)
    }, CATCHUP_TIMEOUT_MS)
    watchdog.unref?.()
  })
  let result: Awaited<ReturnType<CatchupRunner>>
  try {
    if (runner !== defaultRunner) onSpawn()
    const running = runner === defaultRunner ? defaultRunner({ ...cfg }, onSpawn) : runner({ ...cfg })
    const outcome = await Promise.race([running, expired])
    if (outcome === undefined) return
    result = outcome
  } catch (err) {
    result = { ok: false, output: '', error: `catch-up failed: ${String(err).split('\n')[0]}` }
  }
  if (!current()) return
  clearTimeout(watchdog)
  const end = Date.now()
  if (result.kind === 'timeout' || end - start >= CATCHUP_TIMEOUT_MS) return timeout()
  const evidence = receipt(result.output, runtime?.state === 'running' ? runtime.startedAt ?? start : start, end)
  runtime = { state: result.ok ? 'idle' : 'failed', startedAt: runtime?.state === 'running' ? runtime.startedAt : null,
    finishedAt: end, mode: evidence?.mode ?? null, taskDueAt: evidence?.taskDueAt ?? null,
    check: result.ok ? (evidence?.check ?? previous) : (evidence?.check ?? null) }
  lastState = { ran: true, failed: !result.ok, at: iso(end), detail: result.ok || result.output.trim()
    ? summarize(result.output, !result.ok) : (result.error ?? 'catch-up failed').split('\n')[0] }
}

/**
 * Turn the catch-up report into one sentence.
 *
 * `{"jobs":{"promote":{"status":"ran"},"forget":{"status":"skipped",…}}}`
 * becomes `promote ran · forget skipped`; anything unparseable keeps its first
 * line, because a report we cannot read is still better than silence.
 */
function summarize(stdout: string, includeRetry = false): string {
  const text = String(stdout ?? '').trim()
  if (text === '') return 'no report'
  try {
    const report = JSON.parse(text) as {
      jobs?: Record<string, { status?: string; stamped?: boolean }>
      promote?: boolean
      forget?: boolean
      drift?: { status?: string }
      error?: string
      check?: { result?: string }
    }
    if (typeof report.error === 'string' && report.error) return 'catch-up failed: ' + report.error
    if (report.check?.result === 'failed' && !report.jobs) return 'check failed'
    if (typeof report.promote === 'boolean' && !report.jobs) {
      return 'read-only check: ' + ([report.promote && 'promote due', report.forget && 'forget due']
        .filter(Boolean).join(' · ') || 'nothing due')
    }
    const parts: string[] = []
    const jobs = Object.entries(report.jobs ?? {})
    for (const [job, outcome] of jobs) {
      parts.push(`${job} ${outcome?.status ?? 'unknown'}`)
    }
    if (report.drift?.status) parts.push(`drift ${report.drift.status}`)
    if (includeRetry && jobs.length > 0) {
      const retry = jobs.some(([, outcome]) => outcome.status === 'failed' || outcome.stamped === false)
      parts.push(`retry ${retry ? 'yes' : 'no'}`)
    }
    return parts.length > 0 ? parts.join(' · ') : 'nothing due'
  } catch {
    return text.split('\n').pop() ?? text
  }
}

/**
 * Start the catch-up pass: once immediately, then hourly. Never awaited, so
 * boot stays as fast as it was; a failure here cannot cost the user their
 * tools. Skipped when the vault is not configured yet (the setup flow is the
 * user's explicit next step) and, for the default runner, under a test runner
 * (`isTestProcess`, shared with `startUpgradeReconcile`). An injected runner
 * is the caller's own and always runs.
 */
export function startMemoryCatchup(cfg: PluginConfig, runner: CatchupRunner = defaultRunner): CatchupStart {
  if (started) return 'already-started'
  owner = cfg
  scope = scopeOf(cfg)
  const blocked = () => {
    if (!cfg.vaultPath) return 'no-vault'
    if (cfg.catchupMode !== 'invalid') return
    lastState = { ran: false, failed: true, detail: 'catchupMode must be write or check', at: null }
    return 'invalid-mode'
  }
  const reason = blocked()
  if (reason) {
    owner = scope = undefined
    return reason
  }
  if (runner === defaultRunner && isTestProcess()) {
    owner = scope = undefined
    return 'skipped-test-process'
  }
  started = true
  const finish = (due: string | null) => {
    if (wake !== tick) return
    activePass = false
    if (pendingScope) {
      pendingScope = false
      tick()
    } else if (owner === cfg && scope === scopeOf(cfg)) armWake(due)
  }
  const tick = (): void => {
    refreshCatchupScope(cfg)
    if (blocked()) return
    if (activePass) return
    activePass = true
    void pass(cfg, runner).then(() => finish(runtime?.taskDueAt ?? null), () => finish(null))
  }
  wake = tick
  launch = setImmediate(tick)
  armWake()
  return 'started'
}
