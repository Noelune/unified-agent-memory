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
) => Promise<{ ok: boolean; output: string; error?: string }>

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
export function catchupState(): CatchupState {
  return { ...lastState }
}

export function _resetCatchupForTesting(): void {
  started = false
  lastState = { ran: false, detail: null, at: null, failed: false }
}

/** Run `python -m unified_memory.catchup --json` via the real core. */
const defaultRunner: CatchupRunner = async (cfg) => {
  const env = cfg.catchupMode === 'check' ? { UNIFIED_MEMORY_CATCHUP_MODE: 'check' } : undefined
  return runCore(cfg, cfg.catchupMode === 'check' ? ['--check', '--json'] : ['--json'], {
    module: 'unified_memory.catchup',
    timeoutMs: CATCHUP_TIMEOUT_MS,
    env,
    keepOutputOnFailure: true,
  })
}

async function pass(cfg: PluginConfig, runner: CatchupRunner): Promise<void> {
  const at = new Date().toISOString()
  try {
    const result = await runner(cfg)
    if (result.ok) {
      // The report is JSON (`{"promote":{...},"forget":{...},...}`), so the
      // "last line" this used to keep was the whole document rendered as one
      // unreadable line. Summarise the parts a reader asks about instead.
      lastState = { ran: true, detail: summarize(result.output), at, failed: false }
      return
    }
    lastState = {
      ran: true,
      detail: result.output.trim()
        ? summarize(result.output, true)
        : (result.error ?? 'catch-up failed').split('\n')[0],
      at,
      failed: true,
    }
  } catch (err) {
    lastState = { ran: true, detail: `catch-up failed: ${String(err).split('\n')[0]}`, at, failed: true }
  }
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
    }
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
  started = true
  if (!cfg.vaultPath) return 'no-vault'
  if (cfg.catchupMode === 'invalid') {
    lastState = { ran: false, failed: true, detail: 'catchupMode must be write or check', at: null }
    return 'invalid-mode'
  }
  if (runner === defaultRunner && isTestProcess()) return 'skipped-test-process'
  const tick = (): void => {
    void pass(cfg, runner)
  }
  setImmediate(tick)
  const timer = setInterval(tick, RECHECK_MS)
  const handle = timer as unknown as { unref?: () => void }
  if (typeof handle.unref === 'function') handle.unref()
  return 'started'
}
