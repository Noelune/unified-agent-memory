/**
 * The test-isolation layer itself (test/support/isolation.mjs).
 *
 * Each case runs a child Node process against a stand-in developer machine: a
 * "real" home whose `~/.unified-memory.yaml` names a "production" vault holding
 * one note, plus an environment that points at that vault. All of it lives in
 * this process's isolation root, so a failing case damages nothing real — the
 * outer guard still covers the actual machine.
 *
 * The child loads the same preload `npm run test:node` uses, but without the
 * parent's marker, so it isolates itself from the stand-in exactly as the
 * runner isolates itself from the real machine.
 */

import test from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const isolation = globalThis.__uamTestIsolation
if (!isolation?.guarded || !homedir().startsWith(isolation.info.home)) {
  throw new Error('test isolation is not active: run `npm run test:node` (node --import ./test/support/node-preload.mjs --test ...)')
}

const fileUrl = (rel) => pathToFileURL(fileURLToPath(new URL(rel, import.meta.url))).href
const PRELOAD = fileUrl('./support/node-preload.mjs')
const PLUGIN = fileUrl('../lib/index.js')
const UTILS = fileUrl('../lib/utils.js')
const ADAPTER_TEST = fileURLToPath(new URL('./dsh-host-adapter.test.mjs', import.meta.url))

function fakeMachine() {
  const base = mkdtempSync(join(isolation.info.root, 'machine-'))
  const home = join(base, 'home')
  const vault = join(base, 'ProdVault')
  mkdirSync(join(vault, '50-Agent-Context'), { recursive: true })
  mkdirSync(join(home, 'AppData', 'Local'), { recursive: true })
  writeFileSync(join(vault, '50-Agent-Context', 'note.md'), '- a production fact\n')
  const config = join(home, '.unified-memory.yaml')
  writeFileSync(config, `vault: ${vault}\n`)
  return { base, home, vault, config }
}

/** Every file under `dir` with its bytes, for before/after comparison. */
function snapshot(dir) {
  return readdirSync(dir, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => {
      const file = join(entry.parentPath, entry.name)
      return [file, readFileSync(file).toString('base64')]
    })
    .sort()
}

/** Shared child prologue: a minimal host context and a JSON reporter. */
const PROLOGUE = `
  const st = globalThis.__uamTestIsolation
  const plugin = await import(${JSON.stringify(PLUGIN)})
  const utils = await import(${JSON.stringify(UTILS)})
  const os = await import('node:os')
  const fs = await import('node:fs')
  const services = { tools: { register: () => () => {} }, webServer: { register: () => () => {} } }
  const ctx = { ...services, get: (name) => services[name] }
  const settle = () => new Promise((resolve) => setTimeout(resolve, 300))
  const catchupSpawns = () => st.spawns.filter((s) => s.module === 'unified_memory.catchup').length
`

function runChild(machine, body, env = {}) {
  const childEnv = { ...process.env }
  delete childEnv.UAM_TEST_ISOLATION
  delete childEnv.NODE_TEST_CONTEXT
  Object.assign(childEnv, {
    HOME: machine.home,
    USERPROFILE: machine.home,
    LOCALAPPDATA: join(machine.home, 'AppData', 'Local'),
    APPDATA: join(machine.home, 'AppData', 'Roaming'),
  }, env)
  const result = spawnSync(
    process.execPath,
    ['--import', PRELOAD, '--input-type=module', '-e', PROLOGUE + body],
    { env: childEnv, encoding: 'utf8', timeout: 30_000 },
  )
  const last = String(result.stdout ?? '').trim().split('\n').pop()
  return { status: result.status, stderr: String(result.stderr ?? ''), out: last ? JSON.parse(last) : null }
}

test('without vaultPath the plugin never falls back to the real config, even when it names a vault', () => {
  const machine = fakeMachine()
  const before = snapshot(machine.base)
  const child = runChild(machine, `
    plugin.apply(ctx, {})
    await settle()
    console.log(JSON.stringify({
      vault: utils.resolveConfig({}).vaultPath,
      configPath: utils.CORE_CONFIG_PATH,
      home: os.homedir(),
      catchup: catchupSpawns(),
      violations: st.violations.length,
      inherited: ['SILICONFLOW_API_KEY', 'HTTPS_PROXY', 'HERMES_HOME', 'UNIFIED_MEMORY_VAULT']
        .filter((k) => process.env[k] !== undefined),
    }))
  `, {
    UNIFIED_MEMORY_VAULT: machine.vault,
    SILICONFLOW_API_KEY: 'dummy-not-a-real-key',
    HTTPS_PROXY: 'http://127.0.0.1:9',
    HERMES_HOME: join(machine.base, 'hermes'),
  })

  assert.equal(child.status, 0, child.stderr)
  assert.equal(child.out.vault, '', 'no vault may be resolved')
  assert.ok(!child.out.configPath.startsWith(machine.home), 'the core config path must not be the real one')
  assert.ok(!child.out.home.startsWith(machine.home), 'homedir() must be the temp home')
  assert.equal(child.out.catchup, 0)
  assert.equal(child.out.violations, 0)
  assert.deepEqual(child.out.inherited, [], 'credentials, proxies, Hermes and vault variables must not be inherited')
  assert.match(child.stderr, /test_home=/)
  assert.match(child.stderr, /production_vault_detected=false/)
  assert.match(child.stderr, /network_credentials_inherited=false/)
  assert.deepEqual(snapshot(machine.base), before, 'the stand-in machine must be byte-identical')
})

test('a production path that reaches a test fails the run and starts no write-mode catch-up', () => {
  const machine = fakeMachine()
  const before = snapshot(machine.base)
  // No NODE_TEST_CONTEXT here: the plugin's own test-runner guard is off, so
  // only the isolation layer stands between the catch-up and the vault.
  const child = runChild(machine, `
    process.env.UNIFIED_MEMORY_VAULT = ${JSON.stringify(machine.vault)}
    let read = 'allowed'
    try { fs.readFileSync(${JSON.stringify(machine.config)}) } catch (err) {
      read = String(err.message).includes('uam-test-isolation') ? 'blocked' : 'error'
    }
    plugin.apply(ctx, {})
    await settle()
    console.log(JSON.stringify({
      vault: utils.resolveConfig({}).vaultPath,
      read,
      catchup: catchupSpawns(),
      ops: st.violations.map((v) => v.op),
    }))
  `, { UNIFIED_MEMORY_VAULT: machine.vault })

  assert.notEqual(child.status, 0, 'a violation must fail the process')
  assert.match(child.stderr, /production path blocked in test/)
  assert.ok(child.stderr.toLowerCase().includes('prodvault'), 'the message must name the path')
  assert.equal(child.out.vault, machine.vault, 'the leaked path did reach the plugin')
  assert.equal(child.out.read, 'blocked', 'reading the real config must be refused')
  assert.equal(child.out.catchup, 0, 'the catch-up must be refused before the process starts')
  assert.ok(child.out.ops.some((op) => op.startsWith('child_process.')), child.stderr)
  assert.deepEqual(snapshot(machine.base), before, 'the stand-in machine must be byte-identical')
})

test('under node --test (NODE_TEST_CONTEXT only) apply() does not start the catch-up, even for a valid vault', () => {
  const machine = fakeMachine()
  const tempVault = mkdtempSync(join(isolation.info.root, 'vault-'))
  const child = runChild(machine, `
    plugin.apply(ctx, { vaultPath: ${JSON.stringify(tempVault)} })
    await settle()
    console.log(JSON.stringify({ catchup: catchupSpawns(), violations: st.violations.length }))
  `, { NODE_TEST_CONTEXT: 'child-v8' })

  assert.equal(child.status, 0, child.stderr)
  assert.equal(child.out.catchup, 0, 'the default catch-up runner must not start under node --test')
  assert.equal(child.out.violations, 0)
  assert.deepEqual(readdirSync(tempVault), [], 'no journal, state or vault file may appear')
})

test('a node test file refuses to run when the isolation preload is missing', () => {
  const env = { ...process.env }
  delete env.NODE_TEST_CONTEXT
  const result = spawnSync(process.execPath, ['--test', ADAPTER_TEST], { env, encoding: 'utf8', timeout: 60_000 })
  assert.notEqual(result.status, 0)
  assert.match(`${result.stdout}${result.stderr}`, /test isolation is not active/)
})
