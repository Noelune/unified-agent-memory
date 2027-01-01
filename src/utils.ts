/**
 * dsh-unified-agent-memory — shared utilities.
 *
 * Configuration resolution, Python core subprocess runner, output rendering,
 * and degraded-mode messaging. Zero external dependencies (Node stdlib only).
 *
 * @module src/utils
 */

import { execFile } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { NUMBER_LIMITS } from './settings-validation.ts'
import type { SettingSource } from './settings-fields.ts'
import type { NumberLimits, SettingsKey } from './settings-validation.ts'
import type { PluginConfig, CoreResult, RecallMode } from './types.ts'

// ── Paths and constants ──────────────────────────────────────────────

const HERE = dirname(fileURLToPath(import.meta.url))
export const DEFAULT_CORE_PATH = join(HERE, '..', 'core')

/** Max bytes the core subprocess can buffer (1 MB). */
export const MAX_OUTPUT = 1024 * 1024

/** Per-invocation timeout for the core subprocess (ms). */
export const TIMEOUT_MS = 25000

/** Defined built-in document short-ids for memory_show. */
const BUILTIN_DOCS = /^(index|prefs|env|rules|tools|ui|coord)$/

/**
 * Escape text that is about to travel inside a `<memory-data>` envelope.
 *
 * The Python core now does this for every field it renders (common.encode_untrusted);
 * the JS side needs the same rule for the text it composes itself — today that
 * is the echoed query in recall.ts, tomorrow any field assembled host-side.
 * `<` cannot terminate a tag once written as `\u003c`, and a model reading the
 * escaped form still sees the original character. Mirrors the core's rule:
 * NUL and the other C0 controls are dropped, `\n`/`\t` survive.
 */
export function encodeUntrusted(text: string): string {
  return (text ?? '')
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    // eslint-disable-next-line no-control-regex
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
}

/**
 * A single path segment with no suffix requirement.
 *
 * `*.md` is still the canonical spelling, but the vault links its own notes the
 * way Obsidian does — `[[我的偏好摘要]]`, no suffix — so a name copied out of
 * `上下文索引.md` has none. Refusing it here rejected the one spelling the vault
 * itself uses, before the core (which now adds the suffix) ever saw it. Path
 * separators and `..` are still refused: that is the traversal gate, not a
 * formatting preference.
 */
const NOTE_SEGMENT = /^[^/\\]+$/

/** True for a name the core may resolve as a note under 50-Agent-Context. */
function isNoteName(doc: string): boolean {
  if (!NOTE_SEGMENT.test(doc) || doc.includes('..')) return false
  const dot = doc.lastIndexOf('.')
  // No extension at all: the `[[名字]]` spelling the vault links with. A name
  // that does carry one must be `.md` — `notes.txt` is a different kind of
  // mistake and still deserves the local refusal.
  return dot < 0 || doc.toLowerCase().endsWith('.md')
}

/**
 * Coerce a config/env value to a boolean.
 *
 * `Boolean(value)` is wrong here: cordis config and environment variables are
 * commonly strings, and `Boolean('false')` is `true`. Accept the spellings that
 * actually appear in config files and env vars, and treat anything else as
 * "unset" rather than guessing.
 */
function toBool(value: unknown): boolean | undefined {
  if (value === undefined || value === null) return undefined
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'string') {
    const v = value.trim().toLowerCase()
    if (v === '') return undefined
    if (['1', 'true', 'yes', 'on'].includes(v)) return true
    if (['0', 'false', 'no', 'off'].includes(v)) return false
    return undefined
  }
  return undefined
}

/**
 * Coerce a config/env value to an integer within bounds.
 *
 * `Number('')` is `0` and `Number(null)` is `0`, so an absent or blank value is
 * rejected before coercion — otherwise "not set" would silently become the
 * minimum instead of the documented default.
 */
function toInt(value: unknown, { min, max }: NumberLimits): number | undefined {
  if (value === undefined || value === null || value === '') return undefined
  const n = Number(value)
  if (!Number.isFinite(n)) return undefined
  return Math.min(Math.max(min, Math.trunc(n)), max)
}

/** One of the three recall modes, or undefined for anything unrecognised. */
function toRecallMode(value: unknown): RecallMode | undefined {
  if (typeof value !== 'string') return undefined
  const v = value.trim().toLowerCase()
  return v === 'auto' || v === 'always' || v === 'off' ? v : undefined
}

// ── Configuration ───────────────────────────────────────────────────

/** Default Core config; an explicit UNIFIED_MEMORY_CONFIG is validated strictly. */
export const CORE_CONFIG_PATH = join(homedir(), '.unified-memory.yaml')

type ResolvedConfig = PluginConfig & {
  coreConfigPath?: string
}

export function readCoreConfigVault(path: string = CORE_CONFIG_PATH, strict = false): string {
  return readVaultSource(path, strict).value
}

function readVaultSource(path: string, strict: boolean): { value: string; source: SettingSource } {
  let bytes: Buffer
  try {
    bytes = readFileSync(path)
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (!strict) return { value: '', source: code === 'ENOENT' || code === 'ENOTDIR' ? '未命中' : '不可判别' }
    if (code === 'ENOENT' || code === 'ENOTDIR' || code === 'EISDIR') {
      throw new Error('config-missing: config file not found')
    }
    throw new Error('config-unreadable: cannot read config file')
  }
  let text: string
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    if (!strict) return { value: '', source: '不可判别' }
    throw new Error('config-invalid: config file is not UTF-8')
  }
  let vault: string | undefined
  let malformed = false
  for (const [index, raw] of text.split(/\r\n?|\n/).entries()) {
    const line = raw.split('#', 1)[0].trim()
    if (!line) continue
    const colon = line.indexOf(':')
    const key = colon < 0 ? '' : line.slice(0, colon).trim()
    if (!key) {
      if (strict) throw new Error(`config-invalid: invalid config line ${index + 1}`)
      malformed = true
    }
    if (key === 'vault') {
      vault = line.slice(colon + 1).trim().replace(/^"+|"+$/g, '').replace(/^'+|'+$/g, '')
    }
  }
  if (vault !== undefined && !vault.trim()) throw new Error('config-invalid: empty vault')
  if (vault === undefined) return { value: '', source: malformed ? '不可判别' : '未命中' }
  return { value: vault, source: '核心配置文件' }
}

/**
 * The host's profile name, or null.
 *
 * `DSH_PROFILE` is not readable here, and assuming it was is a bug this
 * function exists to undo: the host builds a `DSH_*` namespace afresh for every
 * model shell call and discards ambient values, so a plugin that reads
 * `process.env.DSH_PROFILE` always sees nothing and silently falls back to
 * "dsh" — every desktop, web and headless runtime writing facts under one
 * prefix, which is exactly what the prefix warning was trying to prevent.
 *
 * What the host does publish to plugins is the `profileContext` service
 * (`hostCtx.provide('profileContext', { name, dir, ... })`). Returns null on a
 * host that predates it, and on Cordis' throw-for-undeclared-service behaviour.
 */
export function profileNameOf(ctx: unknown): string | null {
  if (!ctx) return null
  try {
    const get = (ctx as { get?: (name: string) => unknown }).get
    if (typeof get !== 'function') return null
    const profile = get.call(ctx, 'profileContext')
    if (!profile || typeof profile !== 'object') return null
    const name = (profile as { name?: unknown }).name
    return typeof name === 'string' && name !== '' ? name : null
  } catch {
    return null
  }
}

/** Inputs that do not come from the cordis config object. */
export interface ResolveOptions {
  /** The profile name the host published, i.e. `profileNameOf(ctx)`. */
  profile?: string | null
  /** Environment to read. Defaults to `process.env`; tests pass a plain object. */
  env?: Record<string, string | undefined>
}

/**
 * Resolve plugin configuration from cordis config, then env vars.
 *
 * Resolution order for the vault mirrors the core's own precedence so the two
 * cannot disagree: cordis config → `UNIFIED_MEMORY_VAULT` → the core config
 * file's `vault:` key → '' (unconfigured).
 *
 * Every field has a valid fallback, so this never throws.
 */

/** DSH lifecycle catchup: `check` is the production cutover guard. */
export type CatchupMode = PluginConfig['catchupMode']

export function resolveCatchupMode(value: unknown): CatchupMode {
  if (value === undefined || value === 'write') return 'write'
  return value === 'check' ? 'check' : 'invalid'
}

/** Read a schemastery volatile field; plain values pass through unchanged. */
function plainConfigValue(value: unknown): unknown {
  if (value && typeof value === 'object' && typeof (value as { get?: unknown }).get === 'function') {
    try {
      return plainConfigValue((value as { get: () => unknown }).get())
    } catch {
      return value
    }
  }
  return value
}

export function createSourcedConfigResolver(opts: ResolveOptions = {}) {
  const env = opts.env ?? process.env
  const home = (process.platform === 'win32' ? env.USERPROFILE : env.HOME) || homedir()
  const custom = env.UNIFIED_MEMORY_CONFIG?.trim()
  const configPath = custom
    ? custom.replace(/^~(?=[/\\]|$)/, () => home)
    : join(home, '.unified-memory.yaml')
  let fileVault: ReturnType<typeof readVaultSource> | undefined
  return (input: Record<string, unknown> = {}) => {
    const config = Object.fromEntries(Object.entries(input).map(([key, value]) => [key, plainConfigValue(value)]))
    fileVault ??= readVaultSource(configPath, Boolean(custom))
    const sources = {} as Record<SettingsKey, SettingSource>
    function take<Value>(key: SettingsKey, source: SettingSource, value: Value): Value {
      sources[key] = source
      return value
    }
    function pathValue(key: 'corePath' | 'pythonPath', variable: string | undefined, fallback: string) {
      if (config[key] != null) return take(key, '宿主配置', String(config[key]))
      return variable !== undefined ? take(key, '环境变量', variable) : take(key, '内置默认', fallback)
    }
    function numberValue(key: keyof typeof NUMBER_LIMITS) {
      const limits = NUMBER_LIMITS[key]
      const parsed = toInt(config[key], limits)
      return parsed === undefined ? take(key, '内置默认', limits.fallback) : take(key, '宿主配置', parsed)
    }
    // The agent name is the submission file prefix, i.e. the attribution of every
    // fact this runtime writes. Several DSH runtimes can share one vault (desktop,
    // web, tui, headless…), so the name follows the host's profile instead of
    // collapsing them all into "dsh".
    //
    // The host profile is the real source; `env.DSH_PROFILE` is kept only as a
    // manual escape hatch for launching by hand (`DSH_PROFILE=web dsh`), because
    // the host itself never sets it in this process.
    const profile = opts.profile || env.DSH_PROFILE || ''
    const agentNameSource: PluginConfig['agentNameSource'] = config.agentName ? 'config'
      : env.UNIFIED_MEMORY_AGENT ? 'env' : profile ? 'profile' : 'fallback'
    const agentSources = { config: '宿主配置', env: '环境变量', profile: 'profile', fallback: '内置默认' } as const
    const recall = toRecallMode(config.recall ?? env.UNIFIED_MEMORY_RECALL)
    const instructions = toBool(config.recallInstructions)
    const value: ResolvedConfig = {
      vaultPath: config.vaultPath ? take('vaultPath', '宿主配置', String(config.vaultPath))
        : env.UNIFIED_MEMORY_VAULT ? take('vaultPath', '环境变量', env.UNIFIED_MEMORY_VAULT)
        : take('vaultPath', fileVault.source, fileVault.value),
      ...(custom ? { coreConfigPath: configPath } : {}),
      agentName: take('agentName', agentSources[agentNameSource],
        String(config.agentName || env.UNIFIED_MEMORY_AGENT || (profile ? `dsh-${profile}` : 'dsh'))),
      agentNameSource,
      pythonPath: pathValue('pythonPath', env.UNIFIED_MEMORY_PYTHON, 'python'),
      corePath: pathValue('corePath', env.UNIFIED_MEMORY_COREPATH, DEFAULT_CORE_PATH),
      catchupMode: config.catchupMode !== undefined ? take('catchupMode', '宿主配置', resolveCatchupMode(config.catchupMode))
        : env.UNIFIED_MEMORY_CATCHUP_MODE !== undefined ? take('catchupMode', '环境变量', resolveCatchupMode(env.UNIFIED_MEMORY_CATCHUP_MODE))
        : take('catchupMode', '内置默认', resolveCatchupMode(undefined)),
      // Automatic recall (the merged discipline layer). Defaults mirror the
      // standalone plugin so an existing user's behaviour does not change when
      // they drop the second package: sensitive-topic gate, 5 entries, 1600
      // chars, 6-character floor, 8s cap, instructions once per session.
      recall: recall === undefined ? take('recall', '内置默认', 'auto' as const)
        : take('recall', config.recall == null ? '环境变量' : '宿主配置', recall),
      recallLimit: numberValue('recallLimit'),
      recallMaxChars: numberValue('recallMaxChars'),
      recallMinQueryChars: numberValue('recallMinQueryChars'),
      recallTimeoutMs: numberValue('recallTimeoutMs'),
      recallInstructions: instructions === undefined ? take('recallInstructions', '内置默认', true)
        : take('recallInstructions', '宿主配置', instructions),
    }
    return { value, sources }
  }
}

export function createConfigResolver(opts: ResolveOptions = {}) {
  const resolve = createSourcedConfigResolver(opts)
  return (input: Record<string, unknown> = {}) => resolve(input).value
}

export function resolveConfig(
  config: Record<string, unknown> = {},
  opts: ResolveOptions = {},
): ResolvedConfig {
  return createConfigResolver(opts)(config)
}

/**
 * Quick sanity check for the vault path.
 *
 * Returns null when everything looks fine, or a human-readable warning
 * string when the path is empty or the 50-Agent-Context directory is missing.
 */
export function checkVaultHealth(cfg: PluginConfig): string | null {
  if (!cfg.vaultPath) {
    return 'vaultPath not set — tools will answer with a setup guide'
  }
  const ctxDir = join(cfg.vaultPath, '50-Agent-Context')
  if (!existsSync(ctxDir)) {
    return `50-Agent-Context not found under "${cfg.vaultPath}" — check your vault path`
  }
  return null
}

// ── Document validation ──────────────────────────────────────────────

/**
 * Validate a memory_show document identifier.
 *
 * Accepts built-in short ids (index, prefs, env, rules, tools, ui, coord) or a
 * single note name (no path separators), with or without the `.md` suffix.
 *
 * This is a cheap pre-filter, not the authority: the core resolves the name
 * against the real vault and answers `invalid-name` / `not-found` itself. Its
 * job is to keep an obviously hostile shape (`../../etc/passwd`) from spawning
 * a process, and to turn a typo into a sentence that lists the valid ids.
 */
export function validateDocId(doc: string): { valid: true } | { valid: false; error: string } {
  if (BUILTIN_DOCS.test(doc) || isNoteName(doc)) {
    return { valid: true }
  }
  return {
    valid: false,
    error:
      `unknown document "${doc}" — choose from index, prefs, env, rules, ` +
      'tools, ui, coord, or a note name under 50-Agent-Context',
  }
}


/**
 * Turn a caller-supplied value into one argv token that argparse can only read
 * as a VALUE, never as a flag.
 *
 * Every core subcommand takes a free-text positional (`search QUERY`,
 * `show DOC`, `submit FACT` …). argparse scans the whole argv for options, so a
 * token that begins with `-` is consumed as a flag no matter where it sits in
 * the command line: `memory show -x` dies with "the following arguments are
 * required: doc", and `memory search -- --json` is the only spelling that
 * works. Both of those were live bugs — the tool reported an empty failure for
 * a perfectly ordinary query beginning with a dash.
 *
 * The `--` terminator is the fix, but it has to be emitted by the caller right
 * before the positional (argparse treats every token AFTER `--` as positional,
 * so flags must precede it). These helpers exist so no call site can forget:
 * `positional()` for the token itself, and the argv builders below place it.
 */
export function positional(value: string): string {
  return String(value ?? '')
}

// ── Search limit helper ──────────────────────────────────────────────

/**
 * Clamp a search limit into the valid range [1, 50].
 *
 * `Number('')` is 0 and `Number(null)` is 0, so an absent value is rejected
 * before coercion; `Math.trunc` is applied because argparse's `type=int`
 * refuses `--limit 8.5` outright (exit 2, empty stdout, indistinguishable from
 * a dead core). The old version passed the float straight through.
 */
export function clampLimit(raw: unknown, fallback = 8): number {
  if (raw === undefined || raw === null || raw === '') return fallback
  const n = Number(raw)
  if (!Number.isFinite(n)) return fallback
  return Math.min(Math.max(1, Math.trunc(n)), 50)
}

// ── Search argv builder ──────────────────────────────────────────────

export interface SearchOptions {
  limit?: number
  hybrid?: boolean
  format?: string
  budget?: number
  /** Route the query to the optional remote index instead of the local one. */
  remote?: boolean
  /** `YYYY-MM-DD`: query the Claim Ledger for what memory believed then. */
  asOf?: string
}

/** Valid hybrid `--format` values (mirrors core search.py FORMATS). */
const HYBRID_FORMATS = new Set(['full', 'compact', 'narrative'])

/** The only date shape `--as-of` accepts. */
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/

/**
 * Build the argv for `memory search` from structured options.
 *
 * Every flag is emitted BEFORE the `--` terminator and the query goes after it.
 * That ordering is not cosmetic: argparse treats every token following `--` as
 * positional, so `['search', q, '--limit', '8']` worked only because the query
 * happened to come first and not start with a dash. A query of `--json` was
 * consumed as the flag itself and the call failed with no output at all.
 *
 * Values are filtered rather than forwarded blind — `--limit 8.5` and
 * `--as-of nonsense` both make argparse exit 2, which the plugin cannot tell
 * apart from a crashed core.
 */
export function buildSearchArgv(query: string, opts: SearchOptions = {}): string[] {
  const argv = ['search']
  if (opts.asOf && ISO_DATE.test(opts.asOf)) argv.push('--as-of', opts.asOf)
  if (opts.hybrid) argv.push('--hybrid')
  if (opts.format && HYBRID_FORMATS.has(opts.format)) argv.push('--format', opts.format)
  if (typeof opts.budget === 'number' && Number.isFinite(opts.budget) && opts.budget > 0) {
    argv.push('--budget', String(Math.trunc(opts.budget)))
  }
  if (opts.remote) argv.push('--remote')
  argv.push('--limit', String(clampLimit(opts.limit)))
  argv.push('--', positional(query))
  return argv
}

// ── Submit argv builder ─────────────────────────────────────────────

/**
 * Build the argv for `memory submit`.
 *
 * The fact is free text and, in this project's own documented format, starts
 * with `- ` on every line — which argparse reads as an option and rejects.
 * Emitting it after `--` is what makes the documented fact shape usable at all.
 * `--agent` is the submission's file prefix, so it decides who the facts are
 * attributed to and must come from config, never be hardcoded.
 */
export function buildSubmitArgv(cfg: PluginConfig, fact: string): string[] {
  return ['submit', '--agent', cfg.agentName || 'dsh', '--', positional(fact)]
}

// ── Show / note argv builders ───────────────────────────────────────

/**
 * `memory show DOC`.
 *
 * A document id is a caller-supplied positional; a bare `-x` made argparse
 * answer "the following arguments are required: doc" and exit 2 with empty
 * stdout. Placed after `--` so any name shape reaches the core and is judged
 * there, against a real note, instead of being judged by argparse.
 *
 * `json` is the tool's path: without it the core prints a miss on stderr and
 * exits 1, which reaches the model as an empty failure. With it the miss is an
 * exit-0 envelope carrying `reason`, so the model learns what went wrong.
 */
export function buildShowArgv(doc: string, opts: { json?: boolean } = {}): string[] {
  const argv = ['show']
  if (opts.json) argv.push('--json')
  argv.push('--', positional(doc))
  return argv
}

/**
 * `memory note NAME`.
 *
 * Submission names are file names written by other agents; none should be able
 * to change what this call means. `--json` goes first for the same reason every
 * other builder puts flags before `--`.
 */
export function buildNoteArgv(name: string): string[] {
  return ['note', '--json', '--', positional(name)]
}

// ── Preview argv builder ─────────────────────────────────────────────

/** Valid memory_preview views (mirrors core app/query/preview.py VIEWS). */
const PREVIEW_VIEWS = new Set(['pending', 'conflicts', 'forgetting', 'recent'])

/**
 * Build the argv for `memory preview` from a view name.
 *
 * Pure and side-effect free, mirroring buildSearchArgv, so the CLI contract is
 * unit-testable without spawning the Python core. An unknown view throws here
 * rather than reaching argparse, which would exit 2 with empty stdout and make
 * a typo look like a dead core.
 */
export function buildPreviewArgv(view: string, opts: { limit?: number; json?: boolean } = {}): string[] {
  if (!PREVIEW_VIEWS.has(view)) {
    throw new Error(
      `unknown view "${view}" — choose from ${[...PREVIEW_VIEWS].join(', ')}`,
    )
  }
  const limit = clampLimit(opts.limit ?? 20, 20)
  const argv = ['preview', view, '--limit', String(limit)]
  if (opts.json) argv.push('--json')
  return argv
}

// ── Core execution ───────────────────────────────────────────────────

/**
 * Path to the agent-driven deploy task book (relative to the plugin root).
 * Defined here rather than inlined so it can be tested.
 */
export const DEPLOY_TASKBOOK = join(HERE, '..', 'docs', 'AGENT-DEPLOY.md')

/** Per-invocation overrides for `runCore`. */
export interface RunCoreOptions {
  onSpawn?: () => void
  /** Wall-clock cap. Defaults to `TIMEOUT_MS`. */
  timeoutMs?: number
  /**
   * Abort signal from the turn. Without it a cancelled turn leaves the core
   * running until its own timeout expires.
   */
  signal?: AbortSignal
  /**
   * Keep stdout even when the child exits non-zero.
   *
   * Only `doctor` needs this: it prints its report and then exits 1 when it
   * found an error-severity issue, so discarding stdout would throw away the
   * findings precisely when they matter. Every other caller treats a non-zero
   * exit as "there is no answer", which stays the default — a partial write is
   * worse than no answer for a command whose output is a result rather than a
   * report.
   */
  keepOutputOnFailure?: boolean
  /**
   * The `python -m` module to invoke. Defaults to the `memory` CLI, which is
   * what every tool call wants; the catch-up boot pass targets its sibling
   * `unified_memory.catchup` entry point instead.
   */
  module?: string
  /** Extra environment overrides for a specific core invocation. */
  env?: Record<string, string>
}

/**
 * Run one core CLI invocation via subprocess.
 *
 * Never uses a shell — argv is passed directly to the Python executable.
 * PYTHONPATH is augmented with corePath so the unified_memory package is
 * importable even when not pip-installed.
 *
 * `opts.timeoutMs` exists because the two callers have incompatible budgets: a
 * tool call may reasonably take 25s (it is the user's explicit request), while
 * automatic recall runs before every turn and must not. A single module constant
 * forced the recall path to inherit the tool path's ceiling.
 */
export function runCore(
  cfg: ResolvedConfig,
  args: string[],
  opts: RunCoreOptions = {},
): Promise<CoreResult> {
  const timeoutMs = opts.timeoutMs ?? TIMEOUT_MS
  return new Promise((resolvePromise) => {
    const env: Record<string, string> = { ...process.env, ...(opts.env ?? {}) } as Record<string, string>
    if (cfg.coreConfigPath && opts.env?.UNIFIED_MEMORY_CONFIG === undefined) {
      env.UNIFIED_MEMORY_CONFIG = cfg.coreConfigPath
    }
    if (cfg.vaultPath) env.UNIFIED_MEMORY_VAULT = cfg.vaultPath
    if (cfg.corePath) {
      const sep = process.platform === 'win32' ? ';' : ':'
      env.PYTHONPATH = [cfg.corePath, env.PYTHONPATH].filter(Boolean).join(sep)
    }

    const child = execFile(
      cfg.pythonPath,
      ['-m', opts.module ?? 'unified_memory.memory', ...args],
      { env, timeout: timeoutMs, maxBuffer: MAX_OUTPUT, windowsHide: true, signal: opts.signal },
      (err, stdout, stderr) => {
        if (err) {
          const stderrTail = String(stderr ?? '')
            .trim()
            .split('\n')
            .slice(-3)
            .join('\n')

          let kind: CoreResult['kind'] = 'crash'
          let hint =
            'The Python core ships with this plugin package (corePath ' +
            'defaults to <plugin>/core, auto-added to PYTHONPATH). If it is ' +
            'missing, install it from the repo: pip install -e ./core'

          if (err.code === 'ENOENT') {
            kind = 'missing'
            hint =
              `Python interpreter not found: "${cfg.pythonPath}". ` +
              'Set pythonPath (or UNIFIED_MEMORY_PYTHON env) to your Python 3 executable.'
          } else if (opts.signal?.aborted) {
            // The turn was cancelled before the core answered. Distinct from a
            // timeout: nothing is wrong with the vault or the query.
            kind = 'aborted'
            hint = 'The turn was cancelled while the core was still running; nothing to fix.'
          } else if (err.killed && (err.signal === 'SIGTERM' || err.code === 'ABORT_ERR')) {
            kind = 'timeout'
            hint =
              `Core subprocess timed out after ${timeoutMs}ms. ` +
              'Try a more specific query, or check whether the vault index needs rebuilding.'
          }

          resolvePromise({
            ok: false,
            output: opts.keepOutputOnFailure ? String(stdout ?? '') : '',
            kind,
            error:
              `memory core failed (${err.code ?? 'error'}): ${stderrTail || err.message}\n${hint}`,
          })
          return
        }
        resolvePromise({ ok: true, output: String(stdout ?? '') })
      },
    )

    // Unref so the child doesn't keep the process alive if the parent exits
    // before the subprocess finishes (edge case during harness shutdown).
    if (opts.onSpawn) child.once('spawn', opts.onSpawn)
    child.unref()
  })
}

// ── Output rendering ─────────────────────────────────────────────────

/**
 * Render a tool result as DSH text content block.
 *
 * `error` is the fallback, and it is the whole reason this function is not a
 * one-liner. `runCore` answers a failed subprocess with `output: ''` plus the
 * diagnostics in `error`; reading `output` alone rendered that as an empty text
 * block, so every core failure reached the model as *nothing at all* — "no such
 * memory" and "the Python core crashed" looked identical. The fallback fires
 * only when `output` carries nothing: a result that has both (the doctor route
 * keeps stdout on failure) must still render the payload, because the panel
 * parses it as JSON.
 */
export function renderText(
  _args: unknown,
  value: { output?: string; error?: string } | string,
): Array<{ type: 'text'; text: string }> {
  if (typeof value !== 'object' || value === null) {
    return [{ type: 'text', text: String(value) }]
  }
  const output = typeof value.output === 'string' ? value.output : undefined
  if (output !== undefined && output.trim() !== '') {
    return [{ type: 'text', text: output }]
  }
  const error = typeof value.error === 'string' ? value.error : undefined
  if (error !== undefined && error.trim() !== '') {
    return [{ type: 'text', text: error }]
  }
  return [{ type: 'text', text: output ?? String(value) }]
}

// ── Degraded mode ───────────────────────────────────────────────────

/**
 * Build a standard "not configured" response for any tool.
 */
export function notConfigured(action: string): { ok: false; output: string } {
  return {
    ok: false,
    output: [
      `dsh-unified-agent-memory not configured: set vaultPath (${action}).`,
      'Env: UNIFIED_MEMORY_VAULT=<path-to-your-obsidian-vault>',
      '',
      'The Python core ships inside this plugin package (core/ is auto-added',
      'to PYTHONPATH via corePath), so no pip install is needed for the tools.',
      '',
      '[deploy] This looks like a fresh install — complete it now:',
      '1. Call the memory_setup tool. Without apply it only returns the plan (vault path,',
      '   instruction files it would touch, files it would write) — show that to the user;',
      '   with apply=true it provisions everything in one step and needs no restart.',
      `2. Prefer doing it by hand? The deploy task book is ${DEPLOY_TASKBOOK}`,
      '3. Either way, set vaultPath (or UNIFIED_MEMORY_VAULT), then run memory_status.',
    ].join('\n'),
  }
}
