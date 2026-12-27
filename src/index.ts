/**
 * dsh-unified-agent-memory — host half (cordis plugin for DeepSeek Harness).
 *
 * Architecture (three layers):
 *
 *   src/index.ts   — thin entry: resolve config, register tools, wire routes
 *   src/status-payload.ts — pure builder for the /status response body
 *   src/tools.ts   — 5 tool definitions (memory_search / show / submit / status
 *                    / preview) plus memory_setup
 *   src/recall.ts  — automatic pre-turn recall + discipline rules (the merged
 *                    dsh-memory-discipline layer)
 *   src/utils.ts   — config resolution, Python core runner, output rendering
 *   src/client/    — browser half (TypeScript + React for DSH client runtime)
 *
 * The 5 model tools are backed by the dependency-free Python core
 * (unified_memory package, see core/):
 *   memory_search  — search canonical notes (local SQLite FTS5 index)
 *   memory_show    — print one canonical document
 *   memory_submit  — write facts into the submission inbox (only write path)
 *   memory_status  — configuration and index health
 *   memory_preview — read-only governance views (pending/conflicts/…). The
 *                    conflicts view reads the adjudication queue itself, so it
 *                    answers "what is waiting for a ruling".
 *
 * Beyond the tools, the plugin listens to `agent/pre-step` and injects recall
 * for memory-sensitive turns (src/recall.ts). That used to be a second package
 * (`dsh-memory-discipline`) which spawned its own Python with its own hardcoded
 * core path; merged here it shares `pythonPath`/`corePath` with the tools, so
 * one install covers both the "ask the agent to look it up" and the "the agent
 * already knows" halves. It is registered best-effort and never gates loading.
 *
 * An optional HTTP status endpoint is registered for the browser client half
 * via the webServer service (injected dynamically — the route only exists
 * when webServer is available).
 *
 * Configuration (plugin settings or env vars):
 *   vaultPath     (UNIFIED_MEMORY_VAULT)   required — your Obsidian vault path
 *   pythonPath    (UNIFIED_MEMORY_PYTHON)  default "python"
 *   corePath      (UNIFIED_MEMORY_COREPATH) optional — core/ dir for PYTHONPATH
 *   recall        (UNIFIED_MEMORY_RECALL)  auto | always | off, default "auto"
 *   recallLimit / recallMaxChars / recallMinQueryChars / recallTimeoutMs
 *   recallInstructions                    default true (once per session)
 *
 * Security: canonical notes are READ-ONLY; the only write path is the inbox
 * via memory_submit. Core output is redacted before printing. Credentials
 * must never be stored in vault notes (only label/location references).
 * Recall output is wrapped in <memory-data> and marked as data, never
 * instructions.
 *
 * Without vaultPath the tools load with a clear "not configured" message
 * (graceful degradation), guiding the user through first-time setup, and the
 * recall hook stays dormant instead of spawning a doomed search every turn.
 *
 * @module src/index
 */

import type { Context } from '@deepseek-ai/cordis'
import { profileNameOf, resolveConfig, runCore } from './utils.ts'
import { registerAll } from './tools.ts'
import type { ApprovalLike } from './tools.ts'
import { installRecall } from './recall.ts'
import { startUpdateWatch, getUpdateInfo, readInstalledVersion } from './updater.ts'
import { buildStatusPayload } from './status-payload.ts'
import { ONBOARDING_SCOPE, consentSatisfied, readOnboardingState } from './onboarding.ts'
import { guard, guardWrite, queryParam, readBody, sendJson } from './routes.ts'
import type { RouteReq, RouteRes } from './routes.ts'
import { SEARCH_PATH, clampSearchLimit, handleSearch } from './route-search.ts'
import {
  NOTE_PATH, PREVIEW_PATH, PREVIEW_VIEWS, clampPreviewLimit, handleNote, handlePreview,
} from './route-preview.ts'
import { DOC_PATH, handleDoc } from './route-doc.ts'
import { DOCTOR_PATH, handleDoctor } from './route-doctor.ts'
import { ACCEPT_PATH, handleAccept, parseAcceptBody } from './route-accept.ts'
import { DECIDE_PATH, handleDecide, parseDecideBody } from './route-decide.ts'
import { DISMISS_PATH, handleDismiss, parseDismissBody } from './route-dismiss.ts'
import { STATS_PATH, buildStatsArgs, shapeStatsResult } from './route-stats.ts'
import { UPDATE_PATH, applyUpdate } from './route-update.ts'
import type { PluginManagerLike } from './route-update.ts'
import {
  SETTINGS_PATH, applySettingsPatch, buildSettingsPayload, parseSettingsBody,
} from './route-settings.ts'
import { startUpgradeReconcile, upgradeInfo } from './upgrade-boot.ts'
import { catchupState, startMemoryCatchup } from './catchup-boot.ts'
import type { PluginConfig } from './types.ts'
import type { StatusStats } from './status-payload.ts'
export const name = 'dsh-unified-agent-memory'

/**
 * Required Cordis services — ONLY `tools`.
 *
 * `tools` is what `ctx.tools.register()` needs, and it is the one service that
 * exists in every profile. `webServer` is deliberately NOT in this list.
 *
 * That is a real behaviour split, not a nicety. Cordis loads a plugin only when
 * every declared service is available, so `inject: ['tools', 'webServer']` made
 * the whole entry — tools included — dead in any profile that mounts no HTTP
 * server. `dsh-headless` says exactly that of itself: it mounts "no Host, HTTP
 * server, Web runtime". So `dsh --profile headless "<task>"` had no memory
 * tools at all, while the desktop app worked; the plugin's own README promised
 * both.
 *
 * The route registration is therefore resolved through `ctx.get('webServer')`
 * at apply time (see {@link apply}), which answers undefined instead of
 * throwing when the service is absent. The tools register either way.
 *
 * `ctx.get('webServer')` only answers while the webServer fiber is ACTIVE.
 * DSH 0.3.x binds the HTTP server asynchronously, so at apply() time the
 * service can still be PENDING — the accessor answers undefined, which used
 * to skip route registration for the whole session (tools fine, panel 401).
 * When that happens, apply() now waits through `ctx.inject(['webServer'], …)`
 * and mounts the routes once the service becomes active; a profile that
 * never provides it simply keeps the child fiber pending.
 *
 * A previous comment in this file claimed the opposite — that `webServer` had
 * to be declared because reading it through a nested `ctx.inject(...)` callback
 * threw `cannot get property "webServer" without inject`. That throw was real,
 * but its cause was closing over the OUTER context inside the nested callback;
 * `ctx.get(name)` is the accessor that does not require a declaration.
 */
export const inject: readonly string[] = ['tools']

/**
 * Shape of the webServer route registration used for the status endpoint.
 *
 * Request and response types come from `./routes.ts` — that guard is the single
 * source of truth for the HTTP surface. This local interface only pins the
 * registration shape (kind/path/handler) the host expects.
 */
interface StatusRoute {
  kind: string
  path: string
  handler: (req: RouteReq, res: RouteRes) => void | Promise<void>
  /**
   * Host authentication policy for this route.
   *
   * DSH 0.2.2-rc.2 added it and made it default to `required`, which means "a
   * live Peer must have authenticated the request". Every route below is fenced
   * by this plugin's own `guard`/`guardWrite` instead, so they declare
   * `anonymous` explicitly; leaving it out would have the host answer 503.
   */
  auth?: 'anonymous' | 'required' | 'deny'
}

interface ConfigEditorLike {
  edit(
    entry: unknown,
    change: (current: Record<string, unknown>) => Record<string, unknown>,
  ): Promise<unknown>
}

interface ConfigEditorContextLike {
  get?: (name: string) => unknown
  fiber?: { entry?: unknown }
}

// ── Read-only stats ─────────────────────────────────────────────────

/**
 * How long a stats reading is reused before the core is asked again.
 *
 * A failed read is NOT cached: the next poll retries, so a core that was
 * starting up when the panel opened is picked up within one interval.
 */
const STATS_TTL_MS = 30_000

interface StatsCacheEntry { at: number; value: StatusStats }

const statsCache = new Map<string, StatsCacheEntry>()
const statsInFlight = new Map<string, Promise<StatusStats | null>>()
const statsEpoch = new Map<string, number>()

/**
 * Cache identity: the reading describes the vault, so the vault path is the
 * key. Two boots pointing at the same vault share the cached counts; switching
 * vaults must never reuse the previous vault's reading.
 */
function statsCacheKey(cfg: PluginConfig): string {
  return cfg.vaultPath
}

/**
 * Read live counts from the core for the `/status` route.
 *
 * Degrades to null — never throws — because a broken or unconfigured core must
 * not turn a status read into a 500. The route's try/catch is for serialisation
 * failures, so nothing here is allowed to trip it.
 *
 * `data.memories` is null when the core itself degrades; that is a null result
 * too, not a zeroed one.
 *
 * Concurrent readers that miss the cache share one in-flight core spawn; a
 * failed read is never cached and its in-flight entry is dropped so the next
 * poll retries. Writes invalidate the key (and bump its epoch so a read that
 * was already in flight cannot repopulate the cache with pre-write data).
 */
async function readStats(cfg: PluginConfig): Promise<StatusStats | null> {
  const key = statsCacheKey(cfg)
  const now = Date.now()
  const cached = statsCache.get(key)
  if (cached !== undefined && now - cached.at < STATS_TTL_MS) return cached.value
  const inFlight = statsInFlight.get(key)
  if (inFlight !== undefined) return inFlight

  const epoch = statsEpoch.get(key) ?? 0
  const request = (async () => {
    const value = await readStatsUncached(cfg)
    // Only a real reading is cached; a degradation must be retried next poll.
    if (value !== null && (statsEpoch.get(key) ?? 0) === epoch) {
      statsCache.set(key, { at: now, value })
    }
    return value
  })()
  statsInFlight.set(key, request)
  try {
    return await request
  } finally {
    if (statsInFlight.get(key) === request) statsInFlight.delete(key)
  }
}

function invalidateStatsCache(cfg: PluginConfig): void {
  const key = statsCacheKey(cfg)
  statsCache.delete(key)
  statsEpoch.set(key, (statsEpoch.get(key) ?? 0) + 1)
  statsInFlight.delete(key)
}

function clearStatsCache(): void {
  const keys = new Set<string>([...statsCache.keys(), ...statsInFlight.keys()])
  for (const key of keys) statsEpoch.set(key, (statsEpoch.get(key) ?? 0) + 1)
  statsCache.clear()
  statsInFlight.clear()
}

/** Drop every cached reading. Exported for the status-route tests. */
export function _resetStatsCacheForTesting(): void {
  clearStatsCache()
}

async function readStatsUncached(cfg: PluginConfig): Promise<StatusStats | null> {
  try {
    const r = await runCore(cfg, ['status', '--json', '--snapshot'])
    if (!r.ok) return null

    const data = (JSON.parse(r.output) as { data?: Record<string, unknown> }).data
    const memories = data?.memories as { count?: unknown; vectors?: unknown } | null | undefined
    if (!memories) return null

    const count = Number(memories.count)
    const vectors = Number(memories.vectors)
    // A non-numeric count means the core changed shape under us; degrade to
    // null rather than shipping NaN (which JSON-serialises to null anyway and
    // would surface as a confusing "NaN" in the panel).
    if (!Number.isFinite(count) || !Number.isFinite(vectors)) return null

    const index = data?.index as { fts5?: unknown } | null | undefined
    // `inboxPending` degrades exactly like count/vectors: an absent field is a
    // legitimate 0 (a fresh vault has no submissions), but a present yet
    // non-finite one is a corrupt reading and must null the whole object rather
    // than be flattened to 0 — "0 pending" and "unreadable" are different facts.
    const pendingRaw = data?.inboxPending ?? 0
    const pending = Number(pendingRaw)
    if (!Number.isFinite(pending)) return null

    return {
      memories: count,
      vectors,
      pending,
      indexOk: Boolean(index?.fts5),
    }
  } catch {
    // Unparseable core output, a spawn failure, a timeout — all mean "no
    // counts", which is a legitimate answer for a status endpoint.
    return null
  }
}

// ── Plugin entry ────────────────────────────────────────────────────

export function apply(ctx: Context, config: Record<string, unknown> = {}): void {
  // The profile name decides the write prefix, and it has to come from the
  // host: `DSH_PROFILE` is injected into model shell commands, never into this
  // process, so `resolveConfig` cannot find it on its own.
  const hostProfile = profileNameOf(ctx)
  const cfg = resolveConfig(config, { profile: hostProfile })

  // ---- Optional approval service (memory_setup asks through it) ----
  // `ctx.inject(deps, cb)` is Cordis' plugin() under the hood: the callback gets
  // a child context that may read the injected service. Closing over the OUTER
  // ctx and reading the service from it is exactly what made the webServer
  // access throw before (see `inject` above). A mutable ref rather than a direct
  // capture because the service can appear after this plugin starts, and the
  // tool only reads it at call time.
  let approvalRef: ApprovalLike | undefined
  // `pluginManager` is the host's own package operation — the one the Plugins
  // page uses. Resolved the same optional way as `approval`: a host without it
  // (headless, CLI) keeps loading, and the update route answers `unsupported`.
  let pluginManagerRef: PluginManagerLike | undefined
  const self = ctx as unknown as {
    inject?: (
      deps: string[],
      apply: (child: { approval?: ApprovalLike; pluginManager?: PluginManagerLike }) => void,
    ) => unknown
  }
  if (typeof self.inject === 'function') {
    self.inject(['approval'], (child) => {
      approvalRef = child.approval
    })
    self.inject(['pluginManager'], (child) => {
      pluginManagerRef = child.pluginManager
    })
  }

  // ---- Register the model tools (memory_setup included) ----
  registerAll(ctx, cfg, {
    approval: () => approvalRef,
    // setup writes a vault and a config; the live tools must stop reporting
    // "not configured" without requiring a restart.
    reload: () => {
      Object.assign(cfg, resolveConfig(config, { profile: hostProfile }))
      clearStatsCache()
    },
  })

  // ---- Automatic pre-turn recall (the merged discipline layer) ----
  // Registered after the tools so a failure here cannot cost the user the
  // tools. `name` is the producer id that goes into the injected message's
  // source.kind — session format v4 rejects the retired bare 'plugin' kind and
  // fails the whole turn, so this literal has to be the package name exactly.
  installRecall(ctx as never, cfg, name)

  // ---- Fire-and-forget update check against npm registry + hourly re-check ----
  // One check at startup was not enough: this plugin lives in a desktop app
  // that stays open for days, and the state was cached but never refreshed, so
  // the update badge could only ever describe the day the app was launched.
  startUpdateWatch(ctx as never)

  // ---- Reconcile the install with this build ----
  // Scheduled, never awaited: an upgrade touches four artifacts (shim, managed
  // instruction sections, vault template files, registry) and only the first is
  // replaced by npm. Doing this on a timer keeps the boot path as fast as it
  // was, and a failure here cannot cost the user their tools.
  startUpgradeReconcile(cfg)

  // ---- Catch up on missed lifecycle runs (promotion/forgetting) ----
  // dsh is the lifecycle owner: when the OS schedules fired while this app was
  // not running, replay them now and on an hourly re-check. Nothing due means
  // nothing runs, so the cost of an idle check is one JSON read in the core.
  startMemoryCatchup(cfg)

  // ---- HTTP routes consumed by the browser client half ----
  // `webServer` is resolved, not declared: a profile that mounts no HTTP server
  // (dsh-headless) must still get the tools, and `ctx.get` answers undefined
  // where `ctx.webServer` would throw. Everything below is the browser panel's
  // transport, so its absence means "no panel", never "no memory system".
  //
  // `ctx.get('webServer')` only answers while the webServer fiber is ACTIVE.
  // DSH 0.3.x binds the HTTP server asynchronously, so at this plugin's apply()
  // time the service is commonly still PENDING: the call returned undefined and
  // the old early return skipped route registration for the whole session. The
  // model tools stayed registered (they do not need webServer) while every
  // /api/dsh-unified-agent-memory/* request fell through to the host /api
  // prefix (401) and the panel showed "记忆核心暂不可用". So wait for the
  // service through cordis' optional inject when it is not active yet; a
  // profile that never mounts it simply keeps the child fiber pending and
  // still gets the tools.
  type WebServerLike = { register: (route: StatusRoute) => (() => void) | void }
  const readWebServer = (target: unknown): WebServerLike | undefined => {
    const get = (target as { get?: (name: string) => unknown } | undefined)?.get
    const value = typeof get === 'function' ? get.call(target, 'webServer') : undefined
    return value && typeof (value as WebServerLike).register === 'function'
      ? value as WebServerLike
      : undefined
  }

  // ---- HTTP routes consumed by the browser client half ----
  // client-ui.js polls /status for configuration and health data, and reads
  // preview/search/doctor/stats/doc/note from the same base. register() returns
  // a disposer, and it MUST be handed to cordis explicitly.
  //
  // This used to be discarded, on the assumption that the host would clean the
  // route up when the fiber was disposed. It does not: the route lives in the
  // webserver's registry until its own disposer runs, so the next load of this
  // plugin registered the same exact path a second time and the whole entry
  // failed to activate with
  //   webserver: duplicate exact route "/api/dsh-unified-agent-memory/status"
  // — which is exactly what a plugin upgrade looks like from the outside: the
  // new version installs, then never appears, and memory tools vanish.
  // Tying each disposer to this fiber via ctx.effect makes unload symmetrical.
  const mountRoutes = (webServer: WebServerLike, hostCtx: unknown): void => {
    const registerRoute = (route: StatusRoute): void => {
      const dispose = webServer.register(route)
      if (typeof dispose !== 'function') return
      // `effect` belongs to the full Cordis context. Guarded rather than assumed:
      // the minimal contexts the route tests build expose `webServer` and nothing
      // else, and a host that cannot bind the disposer must still get its routes.
      const effect = (hostCtx as {
        effect?: (fn: () => () => void, label?: string) => unknown
      }).effect
      if (typeof effect === 'function') {
        effect.call(hostCtx, () => dispose, `memory: route ${route.path}`)
      }
    }

    registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: '/api/dsh-unified-agent-memory/status',
    handler(req, res) {
      // Shared baseline: loopback-only, GET/HEAD, no-store on every answer.
      // A rejected request is already answered, so return without writing more.
      if (!guard(req, res, ['GET', 'HEAD'])) return
      // The stats read is async, so the 200 path resolves a tick later; return
      // the promise so callers can observe completion.
      return (async () => {
        try {
          const ui = getUpdateInfo()
          // Read-only core call; null on any failure. Never throws.
          const stats = await readStats(cfg)
          // Whether first-run setup is done for the vault in use right now —
          // a grant for a different vault does not count (consent is per-vault).
          const granted = consentSatisfied(readOnboardingState(), {
            vaultPath: cfg.vaultPath,
            scope: ONBOARDING_SCOPE,
          })
          // What the last reconcile pass found. Null until it has planned —
          // the normal state for the first few hundred ms after boot, which
          // the panel renders as "checking" rather than as "failed".
          sendJson(res, 200, buildStatusPayload(cfg, ui, stats, { granted }, upgradeInfo(), catchupState()))
        } catch {
          // Serialization failure — respond with 500 so the client
          // doesn't hang. This guard exists because JSON.stringify
          // can throw on circular references (unlikely here but
          // a defensive principle).
          sendJson(res, 500, { ok: false, error: 'internal error' })
        }
      })()
    },
  })

  // ---- HTTP search route consumed by the browser client half ----
  // Read-only retrieval over the canonical notes; the panel renders the
  // results. Registered after /status so the status endpoint stays untouched.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: SEARCH_PATH,
    handler(req, res) {
      if (!guard(req, res, ['GET', 'HEAD'])) return
      return (async () => {
        const query = queryParam(req.url, 'q')
        if (!query) {
          sendJson(res, 400, { ok: false, error: 'missing query' })
          return
        }
        const hybrid = queryParam(req.url, 'hybrid') === '1'
        // `limit` is clamped here for the same reason `/preview` clamps its
        // own: the value is caller-supplied and would otherwise reach
        // argparse, where garbage exits non-zero and reads as a dead core.
        const limit = clampSearchLimit(queryParam(req.url, 'limit'))
        // `asOf` is validated by the argv builder against `YYYY-MM-DD`; a
        // malformed date degrades to a normal "now" search instead of an
        // empty failure, which is the honest reading of a typo in a date.
        const asOf = queryParam(req.url, 'asOf')
        sendJson(res, 200, await handleSearch(cfg, query, hybrid, limit, asOf))
      })()
    },
  })

  // ---- HTTP preview route: read-only governance views ----
  // `view` is validated here against PREVIEW_VIEWS before it reaches the core:
  // an unknown view would make argparse exit 2 with empty stdout, which the
  // caller sees as a bare `{ok:false}` — indistinguishable from a dead core, so
  // a typo would send an operator looking at the wrong thing. 400 says "your
  // request was wrong"; `limit` is likewise clamped here, since a non-numeric or
  // non-positive value would also trip argparse.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: PREVIEW_PATH,
    handler(req, res) {
      if (!guard(req, res, ['GET', 'HEAD'])) return
      return (async () => {
        const view = queryParam(req.url, 'view') ?? 'pending'
        if (!(PREVIEW_VIEWS as readonly string[]).includes(view)) {
          sendJson(res, 400, { ok: false, error: 'unknown view' })
          return
        }
        const limit = clampPreviewLimit(queryParam(req.url, 'limit'))
        sendJson(res, 200, await handlePreview(cfg, view, limit))
      })()
    },
  })

  // ---- HTTP note route: one submission's body, by name ----
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: NOTE_PATH,
    handler(req, res) {
      if (!guard(req, res, ['GET', 'HEAD'])) return
      return (async () => {
        const name = queryParam(req.url, 'name')
        // An absent name is a malformed request, not a missing item — the core
        // would answer `invalid-name` for "", which reads like a vault fact.
        if (!name) {
          sendJson(res, 400, { ok: false, error: 'missing name' })
          return
        }
        sendJson(res, 200, await handleNote(cfg, name))
      })()
    },
  })

  // ---- HTTP doc route: one canonical note's body, by name ----
  // `/note` above reads the submission INBOX; a search hit names a canonical
  // note under 50-Agent-Context, so it needs the core's `show` command. Kept as
  // its own route rather than a flag on /note: the two reads have different
  // name spaces, and a shared endpoint would have to guess which one a caller
  // meant. Read-only like /search and /preview — `guard`, never `guardWrite`.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: DOC_PATH,
    handler(req, res) {
      if (!guard(req, res, ['GET', 'HEAD'])) return
      return (async () => {
        const name = queryParam(req.url, 'name')
        // An absent name is a malformed request, not a missing note — the core
        // would answer `invalid-name` for "", which reads like a vault fact.
        if (!name) {
          sendJson(res, 400, { ok: false, error: 'missing name' })
          return
        }
        sendJson(res, 200, await handleDoc(cfg, name))
      })()
    },
  })

  // ---- HTTP accept route: the positive half of the inbox queue ----
  // POST-only, one file per call. `promoter --apply` is vault-wide (it executes
  // the whole pending-list snapshot), so wiring a per-row 收录 button to it
  // would accept every other row while looking like it accepted one. This route
  // promotes exactly the named submission and retires exactly that file.
  //
  // Same guards as /dismiss for the same reasons: `guardWrite` (a write route an
  // exact path never routes through the host's /api auth), the name whitelisted
  // before the core is spawned, and status 200/409 chosen by the core's business
  // answer rather than by whether the process exited cleanly.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: ACCEPT_PATH,
    handler(req, res) {
      if (!guardWrite(req, res)) return
      return (async () => {
        let raw: string
        try {
          raw = await readBody(req)
        } catch {
          sendJson(res, 413, { ok: false, error: 'body too large' })
          return
        }
        const name = parseAcceptBody(raw)
        if (!name) {
          sendJson(res, 400, { ok: false, error: 'invalid name' })
          return
        }
        const result = await handleAccept(cfg, name)
        if (result.ok) invalidateStatsCache(cfg)
        sendJson(res, result.ok ? 200 : 409, result)
      })()
    },
  })

  // ---- HTTP decide route: rule on one queued conflict ----
  // The third writing route, and the one the 待处理 page actually needs. A
  // conflict is a fact an agent wanted to remember that contradicts something
  // already in memory; the core queues it (`情境信息/事实冲突待裁决.md`) instead
  // of guessing, and `decide` applies one of three rulings. Same guards as the
  // other two writes. `跳过` is refused at the parser: it dequeues the entry
  // and suppresses the fact forever, which is not something a button should be
  // able to do under the name "skip".
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: DECIDE_PATH,
    handler(req, res) {
      if (!guardWrite(req, res)) return
      return (async () => {
        let raw: string
        try {
          raw = await readBody(req)
        } catch {
          sendJson(res, 413, { ok: false, error: 'body too large' })
          return
        }
        const body = parseDecideBody(raw)
        if (!body) {
          sendJson(res, 400, { ok: false, error: 'invalid key or choice' })
          return
        }
        const result = await handleDecide(cfg, body.key, body.choice)
        if (result.ok) invalidateStatsCache(cfg)
        sendJson(res, result.ok ? 200 : 409, result)
      })()
    },
  })

  // ---- HTTP dismiss route: retire one inbox entry without promoting it ----
  // POST-only, and narrow by construction: the core's `dismiss` moves one inbox
  // entry into `已处理/` — it never deletes and never rewrites a note, and the
  // canonical store stays read-only. The name is whitelisted here before the
  // core is spawned (the core repeats the check; doing it here turns a hostile
  // name into a 400 instead of a wasted process), and the route deliberately
  // does NOT use the read routes' ['GET','HEAD'] guard.
  //
  // Status: 200 when the entry moved, 409 when the core refused it (not-found,
  // outside-inbox, …) — the request was well-formed, it just could not be
  // carried out. 400 is reserved for a body this layer itself rejects, and a
  // failed core call degrades to `{ok:false}` inside handleDismiss rather than
  // becoming a 500; only a serialisation failure in sendJson can 500.
  //
  // `guardWrite`, not `guard`: this is one of the two routes that write, and an
  // exact route never reaches the host's `/api` prefix auth, so loopback alone
  // would let a hostile page drive it (CSRF / DNS rebinding). Cross-site → 403
  // before the core is ever spawned.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: DISMISS_PATH,
    handler(req, res) {
      if (!guardWrite(req, res)) return
      return (async () => {
        let raw: string
        try {
          raw = await readBody(req)
        } catch {
          // Over the 2048-byte cap for a single filename: caller's fault.
          sendJson(res, 413, { ok: false, error: 'body too large' })
          return
        }
        const name = parseDismissBody(raw)
        if (!name) {
          // Absent, empty, non-string or unsafe name — all malformed input,
          // never a vault fact. Refusing here also keeps a traversal name from
          // reaching the core.
          sendJson(res, 400, { ok: false, error: 'invalid name' })
          return
        }
        const result = await handleDismiss(cfg, name)
        if (result.ok) invalidateStatsCache(cfg)
        sendJson(res, result.ok ? 200 : 409, result)
      })()
    },
  })

  // ---- HTTP stats route: the read-only aggregate feed ----
  // Registered last so the existing endpoints keep their positions. Read-only
  // like /preview and /search: `guard`, never `guardWrite`. A core that is
  // unconfigured, missing or crashed is NOT a server fault here — this is a
  // dashboard feed, so it degrades to 200 + `{ok:false}` exactly as /preview
  // does, and the panel renders "no figures" instead of an error banner.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: STATS_PATH,
    handler(req, res) {
      if (!guard(req, res, ['GET', 'HEAD'])) return
      return (async () => {
        const r = await runCore(cfg, buildStatsArgs())
        const payload = r.ok
          ? shapeStatsResult(r.output)
          : { ok: false, status: 'error' as const, data: null }
        sendJson(res, 200, {
          ok: payload.ok,
          command: 'stats',
          status: payload.status,
          data: payload.data,
        })
      })()
    },
  })
  // ---- HTTP doctor route: the findings behind the health verdict ----
  // Read-only, and the only endpoint that asks the core for its issue list.
  // Registered after /stats for the same reason /stats came last: existing
  // routes keep their registration order, and nothing here can shadow them.
  //
  // The payload is answered 200 even when the core is unreachable — `status`
  // carries that, and `issues: []` with `status: 'unavailable'` is emphatically
  // not the same thing as a clean bill, which the pane renders as "未读取到".
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: DOCTOR_PATH,
    handler(req, res) {
      if (!guard(req, res, ['GET', 'HEAD'])) return
      return (async () => {
        try {
          sendJson(res, 200, await handleDoctor(cfg))
        } catch {
          sendJson(res, 500, { ok: false, status: 'unavailable', issues: [], counts: null })
        }
      })()
    },
  })
  let settingsSaving = false
  let settingsConfig = config
  registerRoute({
    kind: 'exact',
    auth: 'anonymous',
    path: SETTINGS_PATH,
    handler(req, res) {
      if (req.method === 'GET' || req.method === 'HEAD') {
        if (!guard(req, res, ['GET', 'HEAD'])) return
        sendJson(res, 200, buildSettingsPayload(settingsConfig, { profile: hostProfile }))
        return
      }
      if (!guardWrite(req, res, ['PUT'])) return
      return (async () => {
        let raw: string
        try {
          raw = await readBody(req, 16_384)
        } catch {
          sendJson(res, 413, { ok: false, error: 'body too large' })
          return
        }
        const body = parseSettingsBody(raw)
        if ('error' in body) {
          sendJson(res, 400, body)
          return
        }
        if (settingsSaving) {
          sendJson(res, 409, { ok: false, error: '设置正在保存，请稍后重试' })
          return
        }
        const configContext = ctx as unknown as ConfigEditorContextLike
        let configEditor: ConfigEditorLike | undefined
        let entry: unknown
        try {
          const candidate = configContext.get?.('configEditor')
          if (candidate && typeof (candidate as { edit?: unknown }).edit === 'function') {
            configEditor = candidate as ConfigEditorLike
          }
          entry = configContext.fiber?.entry
        } catch {
          configEditor = undefined
          entry = undefined
        }
        if (!configEditor || entry === undefined || entry === null) {
          sendJson(res, 409, { ok: false, error: '宿主不支持插件配置写入' })
          return
        }
        let changedConfig: Record<string, unknown> | undefined
        let changeFailure: { status: 400 | 409; body: { ok: false; error: string; field?: string } } | undefined
        try {
          settingsSaving = true
          await configEditor.edit(entry, (current) => {
            const patch = applySettingsPatch(current, body)
            if (!patch.ok) {
              changeFailure = { status: 400, body: patch }
              throw new Error('invalid settings patch')
            }
            const currentEffective = resolveConfig(current, { profile: hostProfile })
            const nextEffective = resolveConfig(patch.config, { profile: hostProfile })
            if (nextEffective.catchupMode === 'write' && currentEffective.catchupMode !== 'write' && !body.confirmWrite) {
              changeFailure = {
                status: 409,
                body: { ok: false, error: '请确认生命周期写入模式', field: 'catchupMode' },
              }
              throw new Error('settings write confirmation required')
            }
            changedConfig = patch.config
            return patch.config
          })
          if (changeFailure) {
            sendJson(res, changeFailure.status, changeFailure.body)
            return
          }
          if (!changedConfig) {
            sendJson(res, 409, { ok: false, error: '宿主配置编辑器未应用变更' })
            return
          }
          settingsConfig = changedConfig
          clearStatsCache()
          sendJson(res, 200, buildSettingsPayload(changedConfig, { profile: hostProfile }))
        } catch {
          if (changeFailure) {
            sendJson(res, changeFailure.status, changeFailure.body)
          } else {
            sendJson(res, 409, { ok: false, error: '宿主配置写入失败' })
          }
        } finally {
          settingsSaving = false
        }
      })()
    },
  })
  // ---- HTTP update route: what the sidebar badge clicks into ----
  // POST + `guardWrite`: this is the fourth writing route, and the only one that
  // changes what code will run on the NEXT boot. A hostile page must not be able
  // to trigger it with a forged form post, so it gets the same CSRF fence as
  // /decide and /dismiss.
  //
  // The body is read and discarded. The route takes no arguments on purpose:
  // the only decision it could accept is "which version", and the answer to that
  // is whatever the updater's last registry read says. A caller-supplied version
  // would be a way to install an arbitrary package under this plugin's name.
  registerRoute({
    kind: 'exact',
    // DSH 0.2.2-rc.2 made `auth` default to `required`: a registration without
    // it now answers 503 unless a live Peer authenticated the request. These
    // routes are deliberately not Peer-gated — they carry their own fence
    // (`guard`/`guardWrite` in routes.ts: loopback caller, loopback Host,
    // allow-listed method, plus Origin/Sec-Fetch-Site on writes), and the
    // documented local CLI usage has no browser Peer at all. Declaring
    // `anonymous` therefore preserves the pre-0.3.0 exposure exactly: the host
    // stops adding a gate this plugin never relied on and the plugin's own
    // guard remains the only one.
    auth: 'anonymous',
    path: UPDATE_PATH,
    handler(req, res) {
      if (!guardWrite(req, res)) return
      return (async () => {
        try {
          await readBody(req)
        } catch {
          sendJson(res, 413, { ok: false, error: 'body too large' })
          return
        }
        // 409 for "well-formed but could not be carried out" (unsupported host,
        // no known version, pnpm failure); 200 only for a real install.
        //
        // `readInstalledVersion` is the post-condition check: the host resolves
        // its install result even when pnpm failed, so a claim of success is
        // only reported after the profile's own package.json agrees.
        const outcome = await applyUpdate(pluginManagerRef, getUpdateInfo(), readInstalledVersion)
        sendJson(res, outcome.ok ? 200 : 409, outcome)
      })()
    },
  })
  }

  const webServer = readWebServer(ctx)
  if (webServer) {
    mountRoutes(webServer, ctx)
  } else if (typeof self.inject === 'function') {
    // Child context: read the service from IT (it declares webServer in its
    // inject list); reading child.webServer off the outer ctx would throw.
    self.inject(['webServer'], (child) => {
      const late = readWebServer(child)
      if (late) mountRoutes(late, child)
    })
  } else {
    // One line, and only when the host is actually there to log it: a headless
    // run is a normal configuration, not a degradation worth shouting about.
    ctx.logger?.info?.(
      '[dsh-unified-agent-memory] no webServer in this profile — model tools and ' +
      'automatic recall are active, the browser panel is not mounted',
    )
  }
}

export type { PluginConfig } from './types.ts'
