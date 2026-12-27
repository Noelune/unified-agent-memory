/**
 * Test-process isolation shared by every JS test runner in this repo.
 *
 * Loaded only by test entry points — `node --import ./test/support/node-preload.mjs
 * --test …` (npm run test:node) and vitest's `globalSetup` + `setupFiles` — so it
 * never runs inside the plugin itself.
 *
 * Why it exists: on 2026-12-22 a node test called `plugin.apply(ctx, {})` with
 * no vault; the plugin fell back to the developer's real
 * `~/.unified-memory.yaml` and started a write-mode catch-up against the live
 * vault. Fixing that one call is not enough: anything that reaches `homedir()`,
 * an inherited `UNIFIED_MEMORY_*` variable, or the `python` on PATH can do it
 * again. So isolation does not depend on each test passing temp paths:
 *
 *   1. Environment: HOME / USERPROFILE / APPDATA / LOCALAPPDATA / XDG_* point at
 *      a fresh temp directory; `UNIFIED_MEMORY_*`, Hermes/DSH/TDAI variables,
 *      proxies and anything shaped like a credential are removed;
 *      `UNIFIED_MEMORY_PYTHON` names an interpreter that does not exist; PATH
 *      entries inside protected directories (e.g. Hermes' own venv) are dropped.
 *   2. Fail-closed guard: every `fs` and `child_process` entry point refuses a
 *      protected path (production vault and its real target, the real
 *      `~/.unified-memory.yaml` and `~/.unified-memory/`, Hermes and agent homes,
 *      and every path the original environment named). A refusal throws before
 *      the operation runs, is recorded, and fails the run even when the caller
 *      swallows the error (the catch-up pass does).
 *   3. Network: `fetch` rejects (the update watch would otherwise call the npm
 *      registry from every `apply()`).
 *
 * Protected paths come from the *original* environment and from the OS account
 * (`os.userInfo().homedir`), so they stay right even when an outer shell has
 * already pointed HOME somewhere else. The real config file is read once, for
 * its `vault:` key only, before any test code runs; nothing is printed from it.
 */

import fs from 'node:fs'
import childProcess from 'node:child_process'
import os from 'node:os'
import path from 'node:path'
import { syncBuiltinESMExports } from 'node:module'
import { fileURLToPath } from 'node:url'

const MARK = 'UAM_TEST_ISOLATION'
const PROTECTED_ENV = 'UAM_TEST_PROTECTED'
const PREFIX = '[uam-test-isolation]'
const WIN = process.platform === 'win32'

/** Environment variables a test process must not inherit. */
const SCRUB = new RegExp(
  [
    '^(UNIFIED_MEMORY_|HERMES_|TDAI_|DSH_|OPENCLAW_|SILICONFLOW|OPENAI|ANTHROPIC|DEEPSEEK|GEMINI|XAI_|GROK)',
    '(^|_)(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|COOKIE|CREDENTIALS?|AUTH)(_|$)',
    '^(HTTPS?|ALL|NO|FTP|SOCKS)_PROXY$',
  ].join('|'),
  'i',
)
/** Variables whose values are search lists, scanned per entry instead. */
const LIST_VARS = /^(path|pathext|psmodulepath)$/i

// Originals, captured before any patching (builtin ESM bindings are rewritten
// by syncBuiltinESMExports, including this module's own).
const real = {
  existsSync: fs.existsSync.bind(fs),
  mkdtempSync: fs.mkdtempSync.bind(fs),
  mkdirSync: fs.mkdirSync.bind(fs),
  readFileSync: fs.readFileSync.bind(fs),
  realpathSync: fs.realpathSync.native.bind(fs),
  rmSync: fs.rmSync.bind(fs),
  writeSync: fs.writeSync.bind(fs),
}

const state = (globalThis.__uamTestIsolation ??= {
  info: null,
  guarded: false,
  currentTest: null,
  violations: [],
  spawns: [],
  blockedFetches: 0,
})

// ── Paths ────────────────────────────────────────────────────────────

function norm(p) {
  const resolved = path.resolve(String(p)).replace(/[\\/]+$/, '')
  return WIN ? resolved.toLowerCase() : resolved
}

function withRealpath(list) {
  const out = new Set()
  for (const p of list) {
    if (!p) continue
    out.add(norm(p))
    try {
      out.add(norm(real.realpathSync(p)))
    } catch {
      // Missing paths are still protected by name.
    }
  }
  return out
}

/** `vault:` from a core config file, the same tiny subset the core parses. */
function configVault(file) {
  try {
    for (const raw of real.readFileSync(file, 'utf-8').split('\n')) {
      const line = raw.split('#', 1)[0].trim()
      const idx = line.indexOf(':')
      if (idx > 0 && line.slice(0, idx).trim() === 'vault') {
        return line.slice(idx + 1).trim().replace(/^["']|["']$/g, '')
      }
    }
  } catch {
    // Absent or unreadable: nothing to protect from it.
  }
  return ''
}

function homesOf(env) {
  const homes = new Set([env.USERPROFILE, env.HOME].filter(Boolean))
  try {
    homes.add(os.userInfo().homedir)
  } catch {
    // No account record (containers): env is all there is.
  }
  return [...homes]
}

/** Everything a test must never touch, derived from the original environment. */
export function collectProtected(env) {
  const list = []
  for (const home of homesOf(env)) {
    list.push(
      path.join(home, '.unified-memory.yaml'),
      path.join(home, '.unified-memory'),
      path.join(home, '.hermes'),
      path.join(home, '.dsh'),
      path.join(home, '.codex'),
      path.join(home, '.claude'),
      path.join(home, '.agents'),
      path.join(home, 'ObsidianVault'),
      path.join(home, 'AppData', 'Local', 'hermes'),
      configVault(path.join(home, '.unified-memory.yaml')),
    )
  }
  if (env.LOCALAPPDATA) list.push(path.join(env.LOCALAPPDATA, 'hermes'))
  for (const key of [
    'UNIFIED_MEMORY_VAULT', 'UNIFIED_MEMORY_COREPATH', 'UNIFIED_MEMORY_CONFIG',
    'UNIFIED_MEMORY_JOURNAL_DIR', 'UNIFIED_MEMORY_STATE_DIR', 'UNIFIED_MEMORY_INDEX_DB',
    'UNIFIED_MEMORY_HOOK_STATE', 'HERMES_HOME',
  ]) {
    if (env[key]) list.push(env[key])
  }
  if (env.UNIFIED_MEMORY_CONFIG) list.push(configVault(env.UNIFIED_MEMORY_CONFIG))
  for (const extra of String(env.UAM_TEST_PROTECTED_PATHS ?? '').split(path.delimiter)) list.push(extra)
  try {
    for (const inherited of JSON.parse(env[PROTECTED_ENV] ?? '[]')) list.push(inherited)
  } catch {
    // A corrupt inherited list only loses what this process can recompute.
  }
  return [...withRealpath(list)]
}

function isProtected(p) {
  if (!state.info || p === undefined || p === null || typeof p === 'number') return null
  let s = p
  if (p instanceof URL) s = fileURLToPath(p)
  else if (Buffer.isBuffer(p)) s = p.toString()
  const n = norm(s)
  const sep = WIN ? '\\' : '/'
  return state.info.protected.find((prot) => n === prot || n.startsWith(prot + sep)) ?? null
}

/** Does a free-form string (argv entry, env value) name a protected path? */
function mentions(value) {
  if (!state.info || typeof value !== 'string' || value === '') return null
  const hay = WIN ? value.replace(/\//g, '\\').toLowerCase() : value
  for (const prot of state.info.protected) {
    let idx = hay.indexOf(prot)
    while (idx !== -1) {
      const next = hay[idx + prot.length]
      if (next === undefined || /[\\/"'\s;:,=]/.test(next)) return prot
      idx = hay.indexOf(prot, idx + 1)
    }
  }
  return null
}

// ── Environment ──────────────────────────────────────────────────────

function applyEnv(info) {
  const env = process.env
  // Tests that run a stub core need a real interpreter; the plugin's default
  // (`UNIFIED_MEMORY_PYTHON`) must not be one. Keep the caller's choice under a
  // test-only name, unless it lives in a protected directory.
  if (env.UAM_TEST_PYTHON === undefined) {
    const chosen = env.UNIFIED_MEMORY_PYTHON
    if (chosen && !isProtected(chosen)) env.UAM_TEST_PYTHON = chosen
  }
  let scrubbed = 0
  for (const key of Object.keys(env)) {
    if (key === MARK || key === PROTECTED_ENV || key.startsWith('UAM_TEST_')) continue
    if (SCRUB.test(key) || (!LIST_VARS.test(key) && mentions(String(env[key] ?? '')))) {
      delete env[key]
      scrubbed += 1
    }
  }
  env.HOME = info.home
  env.USERPROFILE = info.home
  env.APPDATA = path.join(info.home, 'AppData', 'Roaming')
  env.LOCALAPPDATA = path.join(info.home, 'AppData', 'Local')
  env.XDG_CONFIG_HOME = path.join(info.home, '.config')
  env.XDG_DATA_HOME = path.join(info.home, '.local', 'share')
  env.XDG_STATE_HOME = path.join(info.home, '.local', 'state')
  env.UNIFIED_MEMORY_PYTHON = path.join(info.root, 'no-such-python', WIN ? 'python.exe' : 'python')
  const entries = String(env.PATH ?? '').split(path.delimiter)
  const kept = entries.filter((entry) => !entry || !isProtected(entry))
  env.PATH = kept.join(path.delimiter)
  env.UAM_TEST_PYTHON ??= !WIN && kept.some((entry) => entry && real.existsSync(path.join(entry, 'python3')))
    ? 'python3'
    : 'python'
  env[MARK] = JSON.stringify({ root: info.root, home: info.home })
  env[PROTECTED_ENV] = JSON.stringify(info.protected)
  return { scrubbed, pathDropped: entries.length - kept.length }
}

function freshInfo() {
  const protectedPaths = collectProtected(process.env)
  const root = real.mkdtempSync(path.join(os.tmpdir(), 'uam-test-'))
  const home = path.join(root, 'home')
  for (const dir of [home, path.join(home, 'AppData', 'Roaming'), path.join(home, 'AppData', 'Local')]) {
    real.mkdirSync(dir, { recursive: true })
  }
  return { root, home, protected: protectedPaths, owner: true }
}

function inheritedInfo() {
  try {
    const mark = JSON.parse(process.env[MARK] ?? '')
    const protectedPaths = JSON.parse(process.env[PROTECTED_ENV] ?? '')
    if (mark?.root && mark?.home && Array.isArray(protectedPaths) && real.existsSync(mark.home)) {
      return { root: mark.root, home: mark.home, protected: protectedPaths, owner: false }
    }
  } catch {
    // No usable marker: this process isolates itself.
  }
  return null
}

/**
 * Isolate this process (idempotent). A child of an isolated process reuses its
 * temp home and protected list; anything else creates its own and removes it on
 * exit. Throws if a vault is still reachable afterwards — the run must not start.
 */
export function ensureIsolation({ announce = false } = {}) {
  if (state.info) return state.info
  const info = inheritedInfo() ?? freshInfo()
  state.info = info
  const { scrubbed, pathDropped } = applyEnv(info)
  if (info.owner) {
    process.on('exit', () => {
      try {
        real.rmSync(info.root, { recursive: true, force: true, maxRetries: 5 })
      } catch (err) {
        real.writeSync(2, `${PREFIX} temp root not removed (${err.code ?? err.message}): ${info.root}\n`)
      }
    })
  }
  const vaultReachable = Boolean(process.env.UNIFIED_MEMORY_VAULT)
    || real.existsSync(path.join(info.home, '.unified-memory.yaml'))
  const credentialsLeft = Object.keys(process.env)
    .some((k) => !k.startsWith('UAM_TEST_') && k !== 'UNIFIED_MEMORY_PYTHON' && SCRUB.test(k))
  if (vaultReachable || credentialsLeft) {
    throw new Error(`${PREFIX} isolation incomplete: vault_reachable=${vaultReachable} credentials_left=${credentialsLeft}`)
  }
  info.summary = [
    `test_home=<tmp>${path.sep}${path.relative(os.tmpdir(), info.home)}`,
    'test_vault=unset',
    'production_vault_detected=false',
    'network_credentials_inherited=false',
    `protected_paths=${info.protected.length} scrubbed_env_vars=${scrubbed} path_entries_dropped=${pathDropped}`,
  ]
  if (announce && info.owner) {
    for (const line of info.summary) real.writeSync(2, `${PREFIX} ${line}\n`)
  }
  return info
}

// ── Guards ───────────────────────────────────────────────────────────

function block(op, target) {
  const test = state.currentTest ?? path.basename(process.argv[1] ?? 'unknown')
  const violation = { test, op, path: target }
  state.violations.push(violation)
  const message = `${PREFIX} production path blocked in test "${test}": ${op} ${target}`
  real.writeSync(2, `${message}\n`)
  return new Error(message)
}

function checkPaths(op, ...paths) {
  for (const p of paths) {
    const hit = isProtected(p)
    if (hit) throw block(op, hit)
  }
}

const FS_ONE_PATH = [
  'readFile', 'writeFile', 'appendFile', 'mkdir', 'mkdtemp', 'rm', 'rmdir', 'unlink', 'open',
  'opendir', 'readdir', 'stat', 'lstat', 'access', 'realpath', 'truncate', 'utimes', 'chmod',
  'readlink', 'watch', 'createReadStream', 'createWriteStream', 'exists',
]
const FS_TWO_PATHS = ['rename', 'copyFile', 'cp', 'symlink', 'link']

function wrapFs(target, name, count) {
  const orig = target[name]
  if (typeof orig !== 'function' || orig.__uamGuarded) return
  const wrapped = function (...args) {
    checkPaths(`fs.${name}`, ...args.slice(0, count))
    return orig.apply(this, args)
  }
  Object.defineProperties(wrapped, Object.getOwnPropertyDescriptors(orig))
  wrapped.__uamGuarded = true
  target[name] = wrapped
}

function guardFs() {
  for (const base of FS_ONE_PATH) {
    wrapFs(fs, base, 1)
    wrapFs(fs, `${base}Sync`, 1)
    wrapFs(fs.promises, base, 1)
  }
  for (const base of FS_TWO_PATHS) {
    wrapFs(fs, base, 2)
    wrapFs(fs, `${base}Sync`, 2)
    wrapFs(fs.promises, base, 2)
  }
}

function spawnArgs(name, a1, a2) {
  if (name === 'exec' || name === 'execSync') return { args: [], options: a1 }
  if (Array.isArray(a1)) return { args: a1, options: a2 }
  return { args: [], options: a1 }
}

function checkSpawn(name, file, a1, a2) {
  const { args, options } = spawnArgs(name, a1, a2)
  const opts = options && typeof options === 'object' ? options : {}
  const env = opts.env ?? process.env
  const values = [String(file), ...args.map(String)]
  if (opts.cwd) values.push(String(opts.cwd))
  for (const [key, value] of Object.entries(env)) {
    if (key.startsWith('UAM_TEST_')) continue
    if (LIST_VARS.test(key)) values.push(...String(value ?? '').split(path.delimiter))
    else values.push(String(value ?? ''))
  }
  for (const value of values) {
    const hit = mentions(value)
    if (hit) throw block(`child_process.${name}`, hit)
  }
  const moduleIdx = args.indexOf('-m')
  const module = moduleIdx >= 0 ? String(args[moduleIdx + 1] ?? '') : ''
  state.spawns.push({ op: name, file: path.basename(String(file)), module, vault: env.UNIFIED_MEMORY_VAULT ?? '' })
}

function guardChildProcess() {
  for (const name of ['spawn', 'spawnSync', 'execFile', 'execFileSync', 'exec', 'execSync', 'fork']) {
    const orig = childProcess[name]
    if (typeof orig !== 'function' || orig.__uamGuarded) continue
    const wrapped = function (file, a1, a2, ...rest) {
      checkSpawn(name, file, a1, a2)
      return orig.call(this, file, a1, a2, ...rest)
    }
    Object.defineProperties(wrapped, Object.getOwnPropertyDescriptors(orig))
    wrapped.__uamGuarded = true
    childProcess[name] = wrapped
  }
}

function guardNetwork() {
  globalThis.fetch = async () => {
    state.blockedFetches += 1
    throw new TypeError(`${PREFIX} network is disabled in tests`)
  }
}

/** Install the fs / child_process / fetch guards (idempotent). */
export function installGuards() {
  if (state.guarded) return
  if (!state.info) throw new Error(`${PREFIX} installGuards() before ensureIsolation()`)
  state.guarded = true
  guardFs()
  guardChildProcess()
  guardNetwork()
  syncBuiltinESMExports()
  process.on('exit', () => {
    if (state.violations.length === 0) return
    real.writeSync(2, `${PREFIX} ${state.violations.length} production-path violation(s); failing the run\n`)
    process.exitCode = 1
  })
}

/** Remember which test is running, for violation messages. */
export function setCurrentTest(name) {
  state.currentTest = name
}

/** Violations so far, cleared — the per-test hook turns them into a failure. */
export function takeViolations() {
  return state.violations.splice(0)
}

/** Fail if any variable still names a protected path (a test set it). */
export function checkEnvironment() {
  for (const [key, value] of Object.entries(process.env)) {
    if (key.startsWith('UAM_TEST_') || LIST_VARS.test(key)) continue
    const hit = mentions(String(value ?? ''))
    if (hit) throw block(`env ${key}`, hit)
  }
}

export function formatViolations(list) {
  return `${PREFIX} ${list.length} production-path violation(s):\n`
    + list.map((v) => `  - ${v.test}: ${v.op} ${v.path}`).join('\n')
}

export { state as isolationState }
