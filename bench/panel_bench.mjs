#!/usr/bin/env node
/**
 * panel_bench — drive the real plugin entry (src/index.ts) and count core spawns.
 *
 * M08 verification harness. It bundles src/index.ts with esbuild, replacing
 * `node:child_process` with a thin wrapper that records every execFile call and
 * then calls the real implementation. The bundle is imported as the plugin's
 * real `apply()` entry, routes are invoked through their HTTP handlers with
 * loopback requests, and the Python core is actually spawned.
 *
 * Coverage:
 *   - cache TTL expiry + 8 concurrent /status requests for one vault
 *   - sequential cache hits within the TTL
 *   - switching vaults (cache must be keyed per config, not one global slot)
 *   - /dismiss write followed by /status refresh (write invalidates cache)
 *   - core failure + concurrent failure + retry after recovery
 *
 * Every scenario produces >= 30 raw samples by default. Output is a JSON
 * report; no threshold is applied here.
 */
import { build } from 'esbuild'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { performance } from 'node:perf_hooks'

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const STATUS_PATH = '/api/dsh-unified-agent-memory/status'
const DISMISS_PATH = '/api/dsh-unified-agent-memory/dismiss'
const LOCAL_HOST = '127.0.0.1:3081'

function parseArgs(argv) {
  const out = { samples: 30, out: null }
  for (let i = 2; i < argv.length; i += 1) {
    const a = argv[i]
    if (a === '--samples') out.samples = Number(argv[++i])
    else if (a === '--out') out.out = argv[++i]
    else if (a === '--help') {
      process.stdout.write('usage: node bench/panel_bench.mjs [--samples 30] [--out file.json]\n')
      process.exit(0)
    }
  }
  if (!Number.isFinite(out.samples) || out.samples < 30) out.samples = 30
  return out
}

const pct = (values, p) => {
  const s = [...values].sort((a, b) => a - b)
  if (s.length === 0) return 0
  const idx = Math.min(s.length - 1, Math.max(0, Math.ceil((p / 100) * s.length) - 1))
  return Number(s[idx].toFixed(3))
}
const summary = (values) => ({
  n: values.length,
  p50_ms: pct(values, 50),
  p95_ms: pct(values, 95),
  mean_ms: Number((values.reduce((a, b) => a + b, 0) / Math.max(1, values.length)).toFixed(3)),
  min_ms: Number(Math.min(...values).toFixed(3)),
  max_ms: Number(Math.max(...values).toFixed(3)),
})
const round = (n) => Number(n.toFixed(3))

function makeVault(dir, notes, inbox = []) {
  const ctxDir = join(dir, '50-Agent-Context')
  mkdirSync(join(ctxDir, 'Agent提交区', '已处理'), { recursive: true })
  mkdirSync(join(ctxDir, '情境信息'), { recursive: true })
  for (const [name, facts] of Object.entries(notes)) {
    const lines = facts.map((f) => `- ${f}（写入 2026-01-01｜来源：Agent提交区/bench.md）`)
    writeFileSync(join(ctxDir, name), `# ${name.replace(/\.md$/, '')}\n\n${lines.join('\n')}\n`, 'utf8')
  }
  for (const file of inbox) {
    writeFileSync(join(ctxDir, 'Agent提交区', file.name), file.body, 'utf8')
  }
  return dir
}

function makeFlakyCore(dir) {
  const pkg = join(dir, 'unified_memory')
  mkdirSync(pkg, { recursive: true })
  writeFileSync(join(pkg, '__init__.py'), '', 'utf8')
  writeFileSync(
    join(pkg, 'memory.py'),
    [
      'import json, pathlib, sys',
      'here = pathlib.Path(__file__).resolve().parent',
      'if (here / "fail.flag").exists():',
      '    sys.stderr.write("injected benchmark failure\\n")',
      '    sys.exit(1)',
      'data = {"memories": {"count": 7, "vectors": 2}, "index": {"fts5": True}, "inboxPending": 0}',
      'sys.stdout.write(json.dumps({"ok": True, "command": "status", "data": data}) + "\\n")',
      '',
    ].join('\n'),
    'utf8',
  )
  return { corePath: dir, flag: join(pkg, 'fail.flag') }
}

async function bundleEntry(root) {
  const wrapperPath = join(root, 'child_process_wrapper.mjs')
  writeFileSync(
    wrapperPath,
    [
      "import { execFile as realExecFile } from 'child_process'",
      'export function execFile(...args) {',
      '  const log = globalThis.__umPanelSpawns',
      '  if (Array.isArray(log)) {',
      '    const [file, argv] = args',
      '    log.push({ file, argv: Array.isArray(argv) ? [...argv] : argv, at: Date.now() })',
      '  }',
      '  return realExecFile(...args)',
      '}',
      '',
    ].join('\n'),
    'utf8',
  )
  const bundleDir = join(root, 'bundle')
  mkdirSync(bundleDir, { recursive: true })
  // Bundled modules resolve `../package.json` relative to the bundle's
  // directory (the real updater does this); place one at the parent level.
  writeFileSync(join(root, 'package.json'), readFileSync(join(REPO, 'package.json'), 'utf8'), 'utf8')
  const outfile = join(bundleDir, 'panel-entry.mjs')
  await build({
    absWorkingDir: REPO,
    entryPoints: [join(REPO, 'src', 'index.ts')],
    bundle: true,
    format: 'esm',
    platform: 'node',
    outfile,
    logLevel: 'silent',
    plugins: [
      {
        name: 'spawn-probe',
        setup(b) {
          b.onResolve({ filter: /^node:child_process$/ }, () => ({ path: wrapperPath }))
        },
      },
    ],
  })
  return await import(pathToFileURL(outfile).href)
}

function makeCtx() {
  const routes = new Map()
  const services = {
    tools: { register: () => () => {} },
    webServer: {
      register: (route) => {
        routes.set(route.path, route)
        return () => { routes.delete(route.path) }
      },
    },
  }
  const ctx = new Proxy({}, {
    get(_target, prop) {
      if (prop === 'then') return undefined
      if (prop === 'on') return () => () => {}
      if (prop === 'effect') return (fn) => { const d = fn(); return typeof d === 'function' ? d : () => {} }
      if (prop === 'logger') return { info() {}, warn() {}, error() {} }
      if (prop === 'get') {
        return (name) => name === 'profileContext'
          ? { name: 'bench', dir: join(tmpdir(), 'um-profile-bench') }
          : services[name]
      }
      if (prop === 'inject') return () => () => {}
      if (prop in services) return services[prop]
      return undefined
    },
  })
  return { ctx, routes }
}

function boot(plugin, config) {
  const { ctx, routes } = makeCtx()
  plugin.apply(ctx, config)
  for (const path of [STATUS_PATH, DISMISS_PATH]) {
    if (!routes.has(path)) throw new Error(`route not registered: ${path}`)
  }
  return routes
}

async function callRoute(route, opts = {}) {
  const method = opts.method ?? 'GET'
  const url = opts.url ?? STATUS_PATH
  const body = opts.body ?? null
  const out = { code: 0, headers: {}, body: '' }
  const res = {
    writeHead(code, headers) { out.code = code; out.headers = headers; return res },
    end(text) { out.body = String(text ?? '') },
  }
  const req = {
    socket: { remoteAddress: opts.remoteAddress ?? '127.0.0.1' },
    method,
    url,
    headers: { host: LOCAL_HOST, ...(opts.headers ?? {}) },
  }
  if (body !== null) {
    const listeners = {}
    req.on = (event, cb) => {
      listeners[event] = cb
      if (event === 'end' && !req._scheduled) {
        req._scheduled = true
        queueMicrotask(() => {
          listeners.data?.(body)
          listeners.end?.()
        })
      }
    }
  }
  await Promise.resolve(route.handler(req, res))
  let json = null
  try { json = JSON.parse(out.body) } catch { json = null }
  return { code: out.code, body: out.body, json }
}

async function main() {
  const args = parseArgs(process.argv)
  const samples = args.samples
  const root = mkdtempSync(join(tmpdir(), 'um-panel-bench-'))
  const spawnLog = []
  globalThis.__umPanelSpawns = spawnLog
  // Background update checks must not touch the network in a benchmark.
  globalThis.fetch = async () => { throw new Error('offline panel bench') }
  process.env.NODE_ENV = 'test'
  const realNow = Date.now.bind(Date)
  let clockOffset = 0
  Date.now = () => realNow() + clockOffset
  try {
    mkdirSync(join(root, 'profile'), { recursive: true })
    const python = process.env.UNIFIED_MEMORY_PYTHON || 'python'
    const corePath = join(REPO, 'core')
    const vaultA = makeVault(join(root, 'vault-a'), {
      '常用路径与环境.md': ['同步端口为 9443', '生产服务器地址是 203.0.113.10'],
    })
    const vaultB = makeVault(join(root, 'vault-b'), {
      '我的偏好摘要.md': ['偏好简短回答', '偏好中文输出', '不喜欢术语堆砌'],
    })
    const vaultC = makeVault(join(root, 'vault-c'), {
      '写后刷新测试.md': ['写后刷新事实端口为 9555'],
    })
    const flaky = makeFlakyCore(join(root, 'flaky-core'))
    const plugin = await bundleEntry(root)
    plugin._resetStatsCacheForTesting()

    const cfgA = { vaultPath: vaultA, pythonPath: python, corePath, recall: 'off' }
    const cfgB = { vaultPath: vaultB, pythonPath: python, corePath, recall: 'off' }
    const cfgC = { vaultPath: vaultC, pythonPath: python, corePath, recall: 'off' }
    const cfgD = { vaultPath: vaultA, pythonPath: python, corePath: flaky.corePath, recall: 'off' }

    // ---- 1. TTL expiry + concurrent /status for one vault ----------------
    plugin._resetStatsCacheForTesting()
    const routesA = boot(plugin, cfgA)
    const statusA = routesA.get(STATUS_PATH)
    spawnLog.length = 0
    const warm = await callRoute(statusA)
    const warmSpawns = spawnLog.length
    const expectedStats = warm.json?.stats ?? null
    const warmStatsOk = warm.json?.ok === true && expectedStats !== null
      && typeof expectedStats.memories === 'number'

    const hitMs = []
    const hitSpawns = []
    const hitStatsOk = []
    for (let i = 0; i < samples; i += 1) {
      spawnLog.length = 0
      const t0 = performance.now()
      const r = await callRoute(statusA)
      hitMs.push(round(performance.now() - t0))
      hitSpawns.push(spawnLog.length)
      hitStatsOk.push(r.code === 200 && JSON.stringify(r.json?.stats) === JSON.stringify(expectedStats))
    }

    const concMs = []
    const concSpawns = []
    const concStatsOk = []
    for (let i = 0; i < samples; i += 1) {
      clockOffset += 31_000 // expire the 30s stats TTL without sleeping
      spawnLog.length = 0
      const t0 = performance.now()
      const responses = await Promise.all(
        Array.from({ length: 8 }, () => callRoute(statusA)),
      )
      concMs.push(round(performance.now() - t0))
      concSpawns.push(spawnLog.length)
      concStatsOk.push(responses.every(
        (r) => r.code === 200 && JSON.stringify(r.json?.stats) === JSON.stringify(expectedStats),
      ))
    }

    // ---- 2. Vault switch: cache must be keyed per vault/config -----------
    plugin._resetStatsCacheForTesting()
    const routesB = boot(plugin, cfgB)
    const statusB = routesB.get(STATUS_PATH)
    const routesA2 = boot(plugin, cfgA)
    const statusA2 = routesA2.get(STATUS_PATH)
    // Truth values: read each vault after clearing the shared cache.
    plugin._resetStatsCacheForTesting()
    spawnLog.length = 0
    clockOffset += 31_000
    const truthAResp = await callRoute(statusA2)
    const truthA = truthAResp.json?.stats ?? null
    plugin._resetStatsCacheForTesting()
    clockOffset += 31_000
    const truthBResp = await callRoute(statusB)
    const truthB = truthBResp.json?.stats ?? null
    const truthDistinct = Boolean(truthA && truthB && truthA.memories !== truthB.memories)
    const matches = (resp, truth) => resp.code === 200 && JSON.stringify(resp.json?.stats) === JSON.stringify(truth)

    plugin._resetStatsCacheForTesting()
    const switchMs = []
    const switchSpawns = []
    const switchWrong = []
    for (let i = 0; i < samples; i += 1) {
      clockOffset += 31_000
      spawnLog.length = 0
      const t0 = performance.now()
      const rB = await callRoute(statusB)
      const rA = await callRoute(statusA2)
      switchMs.push(round(performance.now() - t0))
      switchSpawns.push(spawnLog.length)
      switchWrong.push((matches(rB, truthB) ? 0 : 1) + (matches(rA, truthA) ? 0 : 1))
    }
    const withinTtlMs = []
    const withinTtlSpawns = []
    const withinTtlWrong = []
    for (let i = 0; i < samples; i += 1) {
      spawnLog.length = 0
      const t0 = performance.now()
      const rB = await callRoute(statusB)
      const rA = await callRoute(statusA2)
      withinTtlMs.push(round(performance.now() - t0))
      withinTtlSpawns.push(spawnLog.length)
      withinTtlWrong.push((matches(rB, truthB) ? 0 : 1) + (matches(rA, truthA) ? 0 : 1))
    }

    // ---- 3. Write route refreshes /status without waiting for the TTL ----
    plugin._resetStatsCacheForTesting()
    const routesC = boot(plugin, cfgC)
    const statusC = routesC.get(STATUS_PATH)
    const dismissC = routesC.get(DISMISS_PATH)
    const inboxDir = join(vaultC, '50-Agent-Context', 'Agent提交区')
    const writeMs = []
    const writeBeforePending = []
    const writeAfterPending = []
    const writeAfterSpawns = []
    const writeDismissOk = []
    const writeRefreshed = []
    for (let i = 0; i < samples; i += 1) {
      clockOffset += 31_000
      const name = `bench_write_${String(i).padStart(2, '0')}.md`
      writeFileSync(join(inboxDir, name), `- 写后刷新新增事实 ${i}\n`, 'utf8')
      spawnLog.length = 0
      const before = await callRoute(statusC)
      writeBeforePending.push(before.json?.stats?.pending ?? null)
      const dismissed = await callRoute(dismissC, {
        method: 'POST',
        url: DISMISS_PATH,
        headers: { origin: `http://${LOCAL_HOST}`, 'content-type': 'application/json' },
        body: JSON.stringify({ name }),
      })
      writeDismissOk.push(dismissed.json?.ok === true)
      spawnLog.length = 0
      const t0 = performance.now()
      const after = await callRoute(statusC)
      writeMs.push(round(performance.now() - t0))
      writeAfterSpawns.push(spawnLog.length)
      const pendingAfter = after.json?.stats?.pending ?? null
      writeAfterPending.push(pendingAfter)
      writeRefreshed.push(
        before.json?.stats?.pending === 1 && after.code === 200 && pendingAfter === 0,
      )
    }

    // ---- 4. Failure retry: failed concurrent batch, then recovery --------
    plugin._resetStatsCacheForTesting()
    const routesD = boot(plugin, cfgD)
    const statusD = routesD.get(STATUS_PATH)
    const failMs = []
    const failSpawns = []
    const failAllNull = []
    const retryMs = []
    const retrySpawns = []
    const retryOk = []
    for (let i = 0; i < samples; i += 1) {
      writeFileSync(flaky.flag, 'fail\n', 'utf8')
      clockOffset += 31_000
      spawnLog.length = 0
      const t0 = performance.now()
      const failed = await Promise.all(
        Array.from({ length: 8 }, () => callRoute(statusD)),
      )
      failMs.push(round(performance.now() - t0))
      failSpawns.push(spawnLog.length)
      failAllNull.push(failed.every((r) => r.code === 200 && r.json?.stats === null))
      rmSync(flaky.flag, { force: true })
      spawnLog.length = 0
      const t1 = performance.now()
      const retried = await callRoute(statusD)
      retryMs.push(round(performance.now() - t1))
      retrySpawns.push(spawnLog.length)
      const stats = retried.json?.stats
      retryOk.push(
        retried.code === 200
        && stats?.memories === 7 && stats?.vectors === 2 && stats?.pending === 0,
      )
    }

    const report = {
      generated_at: new Date().toISOString(),
      node: process.version,
      platform: process.platform,
      samples,
      concurrency: 8,
      source_entry: 'src/index.ts',
      spawn_instrumentation: 'esbuild bundle replaces node:child_process.execFile with a counting wrapper that calls the real execFile',
      core: { python, corePath },
      cache_expired_concurrent_status: {
        warm_spawns: warmSpawns,
        warm_stats_ok: warmStatsOk,
        expected_stats: expectedStats,
        samples_ms: concMs,
        spawns_per_batch: concSpawns,
        all_stats_ok: concStatsOk,
        summary: summary(concMs),
      },
      cache_hit_sequential: {
        samples_ms: hitMs,
        spawns_per_request: hitSpawns,
        all_stats_ok: hitStatsOk,
        summary: summary(hitMs),
      },
      vault_switch: {
        expected: { a: truthA, b: truthB },
        distinct_stats: truthDistinct,
        expired_switch: {
          samples_ms: switchMs,
          spawns_per_batch: switchSpawns,
          wrong_stats: switchWrong,
          summary: summary(switchMs),
        },
        within_ttl: {
          samples_ms: withinTtlMs,
          spawns_per_batch: withinTtlSpawns,
          wrong_stats: withinTtlWrong,
          summary: summary(withinTtlMs),
        },
      },
      write_after_refresh: {
        samples_ms: writeMs,
        before_pending: writeBeforePending,
        after_pending: writeAfterPending,
        status_after_spawns: writeAfterSpawns,
        dismiss_ok: writeDismissOk,
        refreshed: writeRefreshed,
        summary: summary(writeMs),
      },
      failure_retry: {
        fail_ms: failMs,
        fail_spawns: failSpawns,
        fail_all_null: failAllNull,
        retry_ms: retryMs,
        retry_spawns: retrySpawns,
        retry_ok: retryOk,
        fail_summary: summary(failMs),
        retry_summary: summary(retryMs),
      },
    }
    if (args.out) {
      const { writeFileSync: wf } = await import('node:fs')
      wf(args.out, JSON.stringify(report, null, 2) + '\n', 'utf8')
    }
    process.stdout.write(JSON.stringify({
      samples,
      cache_expired_concurrent_status: {
        warm_spawns: warmSpawns,
        spawns_per_batch_min: Math.min(...concSpawns),
        spawns_per_batch_max: Math.max(...concSpawns),
        p50_ms: summary(concMs).p50_ms,
        p95_ms: summary(concMs).p95_ms,
      },
      cache_hit_sequential: {
        max_spawns: Math.max(...hitSpawns),
        p50_ms: summary(hitMs).p50_ms,
      },
      vault_switch: {
        distinct_stats: truthDistinct,
        expired_wrong_stats: switchWrong.reduce((a, b) => a + b, 0),
        within_ttl_wrong_stats: withinTtlWrong.reduce((a, b) => a + b, 0),
        within_ttl_max_spawns: Math.max(...withinTtlSpawns),
      },
      write_after_refresh: {
        refreshed_count: writeRefreshed.filter(Boolean).length,
        after_spawns_min: Math.min(...writeAfterSpawns),
        after_spawns_max: Math.max(...writeAfterSpawns),
      },
      failure_retry: {
        fail_spawns_min: Math.min(...failSpawns),
        fail_spawns_max: Math.max(...failSpawns),
        retry_ok_count: retryOk.filter(Boolean).length,
      },
    }, null, 2) + '\n')
  } finally {
    Date.now = realNow
    rmSync(root, { recursive: true, force: true })
  }
}

main().catch((err) => {
  process.stderr.write(`panel_bench failed: ${err?.stack ?? err}\n`)
  process.exit(1)
})
