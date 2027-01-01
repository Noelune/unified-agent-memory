import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(HERE, '..')

test('package.json and dsh.plugin.json versions are identical', () => {
  const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
  const manifest = JSON.parse(readFileSync(resolve(ROOT, 'dsh.plugin.json'), 'utf-8'))
  assert.equal(manifest.version, pkg.version,
    'dsh.plugin.json.version must equal package.json.version (build backfills it)')
})

test('CI Node version matches both declared engines ranges', () => {
  // The JS job used to run on 22 while package.json and dsh.plugin.json both
  // declared ^24.22.3 || >=26.13.1 — CI was verifying a runtime the package
  // does not claim to support. The selected version must satisfy both files.
  const ci = readFileSync(resolve(ROOT, '.github/workflows/ci.yml'), 'utf-8')
  const match = ci.match(/node-version:\s*['\"]?([\d.]+)/)
  assert.ok(match, 'CI must pin a concrete Node version')
  const version = match[1].replace(/^v/, '')
  const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
  const manifest = JSON.parse(readFileSync(resolve(ROOT, 'dsh.plugin.json'), 'utf-8'))
  assert.equal(pkg.engines.node, manifest.compatibility.node,
    'package.json and dsh.plugin.json must declare the same Node range')
  const [major, minor, patch] = version.split('.').map(Number)
  const gte = (min) => {
    const [ma, mi, pa] = min.split('.').map(Number)
    return major > ma || (major === ma && (minor > mi || (minor === mi && patch >= pa)))
  }
  assert.ok(gte('26.13.1') || (gte('24.22.3') && major < 25),
    `CI Node ${version} must satisfy ${pkg.engines.node}`)
})

test('compatibility declarations name the DSH version this build pins', () => {
  // The host validates `@deepseek-ai/dsh*` peer ranges before importing a
  // bundle, so a stale declared support matrix is how a working plugin starts
  // being skipped wholesale after a DSH bump. The devDependency pin is the
  // version the suite actually runs against — it must be declared compatible.
  const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
  const manifest = JSON.parse(readFileSync(resolve(ROOT, 'dsh.plugin.json'), 'utf-8'))
  const pinned = pkg.devDependencies['@deepseek-ai/dsh-tools']
  for (const [label, declared] of [
    ['package.json dsh.compatibility', pkg.dsh.compatibility],
    ['dsh.plugin.json compatibility', manifest.compatibility],
  ]) {
    assert.equal(declared.dshReleases[pinned], 'compatible',
      `${label} must list ${pinned} as "compatible" (devDependencies pin)`)
  }
})

test('dsh.plugin.json description is non-empty and aligned with package description', () => {
  const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
  const manifest = JSON.parse(readFileSync(resolve(ROOT, 'dsh.plugin.json'), 'utf-8'))
  assert.ok(manifest.description && manifest.description.length > 0,
    'dsh.plugin.json.description must be non-empty')
  assert.ok(pkg.description.includes(manifest.description.split(' — ')[0].trim()) ||
            manifest.description.includes(pkg.description.split(' — ')[0].trim()),
    'manifest description should share the lead phrase with package.json')
})

test('package-lock.json, CHANGELOG and READMEs agree with the release version', () => {
  const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
  const lock = JSON.parse(readFileSync(resolve(ROOT, 'package-lock.json'), 'utf-8'))
  assert.equal(lock.version, pkg.version, 'package-lock.json version must match package.json')
  assert.equal(lock.packages?.['']?.version, pkg.version, 'package-lock root package version must match')
  const changelog = readFileSync(resolve(ROOT, 'CHANGELOG.md'), 'utf-8')
  const escaped = pkg.version.replace(/\./g, '\\.')
  assert.match(changelog, new RegExp(`^## \\[${escaped}\\]`, 'm'),
    `CHANGELOG.md needs a ## [${pkg.version}] release heading`)
  for (const file of ['README.md', 'README.zh.md']) {
    const text = readFileSync(resolve(ROOT, file), 'utf-8')
    assert.ok(text.includes(`\`${pkg.version}\``), `${file} must mention ${pkg.version}`)
  }
})

test('core and p5 cutover pins match the release versions', () => {
  const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf-8'))
  const pyproject = readFileSync(resolve(ROOT, 'core/pyproject.toml'), 'utf-8')
  const init = readFileSync(resolve(ROOT, 'core/unified_memory/__init__.py'), 'utf-8')
  const cutover = readFileSync(resolve(ROOT, 'setup/p5_cutover.py'), 'utf-8')
  const coreVersion = (pyproject.match(/^version\s*=\s*['"]([^'"]+)['"]/m) || [])[1]
  assert.ok(coreVersion, 'core/pyproject.toml must declare a version')
  assert.ok(init.includes(`__version__ = '${coreVersion}'`) || init.includes(`__version__ = "${coreVersion}"`),
    'core __version__ must match core/pyproject.toml')
  assert.ok(cutover.includes(`CORE_VERSION = "${coreVersion}"`), 'p5 cutover CORE_VERSION must match the core')
  assert.ok(cutover.includes(`PLUGIN_VERSION = "${pkg.version}"`), 'p5 cutover PLUGIN_VERSION must match package.json')
})
