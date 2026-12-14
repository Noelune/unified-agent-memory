#!/usr/bin/env node
/**
 * One-command release for dsh-unified-agent-memory.
 *
 * Why this exists: the 0.10.0–0.13.0 releases were tagged locally but never
 * pushed, and 0.13.0 never reached npm at all, so `latest` sat on 0.12.0 while
 * the README told 0.2.x users to install 0.13.0. Nothing caught it because
 * every step was manual and each one was individually skippable.
 *
 * This script performs the whole sequence in the order that cannot drift:
 *
 *   1. refuse to run on a dirty tree, a non-main branch, or a version that the
 *      CHANGELOG does not mention;
 *   2. build (so the tarball carries fresh bundles);
 *   3. create `v<version>` if it is missing, then push the commit and the tag;
 *   4. publish to npm and verify the registry now reports the new version.
 *
 * Usage:
 *   node scripts/release.mjs --dry-run     # print the plan, change nothing
 *   node scripts/release.mjs               # do it
 *
 * `--dry-run` is the default when neither flag is given? No — an explicit run
 * must be explicit, so the safe default is dry-run and `--yes` performs it.
 */

import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const argv = process.argv.slice(2)
const PERFORM = argv.includes('--yes')
const SKIP_PUBLISH = argv.includes('--no-publish')

const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
const version = pkg.version
const tag = `v${version}`

/**
 * How to invoke npm without a shell.
 *
 * `execFileSync('npm', ...)` fails on Windows twice over: the executable is
 * `npm.cmd`, and since Node 18.20/20.12 spawning a `.cmd` without a shell
 * throws EINVAL. `npm_execpath` is npm's own CLI path, set by npm itself, so
 * running it through the current Node binary works on every platform and keeps
 * each argument unquoted — a tag message containing spaces stays one argument.
 */
const NPM_CLI = process.env.npm_execpath

function run(cmd, args, opts = {}) {
  const printable = [cmd, ...args].join(' ')
  if (!PERFORM) {
    console.log(`  [dry-run] ${printable}`)
    return ''
  }
  console.log(`  $ ${printable}`)
  return execFileSync(cmd, args, {
    cwd: ROOT,
    encoding: 'utf8',
    stdio: opts.capture ? ['ignore', 'pipe', 'pipe'] : 'inherit',
  })
}

function capture(cmd, args) {
  return execFileSync(cmd, args, { cwd: ROOT, encoding: 'utf8' }).trim()
}

/** Run an npm subcommand through the CLI that invoked this script. */
function runNpm(args, opts = {}) {
  if (!NPM_CLI) {
    fail('npm_execpath is unset — run this through `npm run release`, not bare node')
  }
  return run(process.execPath, [NPM_CLI, ...args], opts)
}

function captureNpm(args) {
  if (!NPM_CLI) return ''
  return execFileSync(process.execPath, [NPM_CLI, ...args], {
    cwd: ROOT,
    encoding: 'utf8',
  }).trim()
}

function fail(message) {
  console.error(`\n✖ ${message}`)
  process.exit(1)
}

console.log(`\nrelease ${tag}${PERFORM ? '' : '  (dry run — pass --yes to execute)'}\n`)

// ── 1. Preconditions ────────────────────────────────────────────────

const status = capture('git', ['status', '--porcelain'])
if (status !== '') {
  fail(`working tree is dirty; commit or stash first:\n${status}`)
}

const branch = capture('git', ['rev-parse', '--abbrev-ref', 'HEAD'])
if (branch !== 'main') {
  fail(`releases go out from main, not "${branch}"`)
}

const changelog = readFileSync(resolve(ROOT, 'CHANGELOG.md'), 'utf-8')
if (!changelog.includes(`## [${version}]`)) {
  fail(`CHANGELOG.md has no "## [${version}]" section — write the entry first`)
}

// The registry must not already have this exact version; npm would reject it
// anyway, but failing here says why.
if (!SKIP_PUBLISH) {
  const published = (() => {
    try {
      return captureNpm(['view', pkg.name, 'versions', '--json'])
    } catch {
      return '[]'
    }
  })()
  if (published.includes(`"${version}"`)) {
    fail(`${pkg.name}@${version} is already on npm; bump the version first`)
  }
}

// ── 2. Build ────────────────────────────────────────────────────────

console.log('build')
runNpm(['run', 'build'])

// ── 3. Tag and push ─────────────────────────────────────────────────

const localTags = capture('git', ['tag', '-l', tag])
if (localTags === tag) {
  console.log(`tag ${tag} already exists locally — will push it`)
} else {
  console.log(`tag ${tag}`)
  run('git', ['tag', '-a', tag, '-m', `Release ${version}`])
}

console.log('push')
run('git', ['push', 'origin', 'main'])
run('git', ['push', 'origin', tag])

// ── 4. Publish ──────────────────────────────────────────────────────

if (SKIP_PUBLISH) {
  console.log('\npublish skipped (--no-publish)')
} else {
  console.log('publish')
  runNpm(['publish', '--access', 'public'])
}

if (!PERFORM) {
  console.log('\ndry run complete — nothing was changed')
  process.exit(0)
}

// ── 5. Verify the registry agrees ───────────────────────────────────

if (!SKIP_PUBLISH) {
  // npm's replication is not instant; a few seconds is normally enough.
  let latest = ''
  for (let attempt = 0; attempt < 10; attempt++) {
    latest = captureNpm(['view', pkg.name, 'version'])
    if (latest === version) break
    await new Promise((r) => setTimeout(r, 3000))
  }
  if (latest !== version) {
    fail(`npm still reports ${latest || '(nothing)'} as latest, not ${version} — check the publish log`)
  }
  console.log(`\n✔ ${pkg.name}@${version} published; npm latest = ${latest}; tag ${tag} pushed`)
} else {
  console.log(`\n✔ tag ${tag} pushed (publish skipped)`)
}
