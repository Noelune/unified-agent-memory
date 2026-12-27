import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parse } from 'yaml'

const { scripts } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const workflow = parse(readFileSync(new URL('../.github/workflows/ci.yml', import.meta.url), 'utf8'))
const required = {
  typecheck: 'tsc --noEmit',
  'drift:check': 'node scripts/drift-check.mjs',
  'test:js': 'vitest run',
  test: 'python -m unittest discover -s core/tests',
  'test:setup': 'python -m unittest discover -s setup/tests',
  build: 'node build.mjs',
  'test:node': 'node --import ./test/support/node-preload.mjs --test test/*.test.mjs',
  'drift:python': 'node scripts/drift-python.mjs',
  'audit:package': 'node scripts/audit-package.mjs',
}
const sync = 'npm run sync:check'

function checkScripts(entries) {
  const chain = Object.keys(required).map(name => `npm run ${name}`)
  assert.deepEqual(entries['check:ci']?.split(/\s*&&\s*/), chain, 'check:ci must run all required checks in order')
  for (const [name, command] of Object.entries(required)) {
    assert.equal(entries[name], command, `${name} must run the actual check`)
  }
  assert.equal(entries['sync:check'], 'node scripts/sync-check.mjs')
}

function checkEnabled(stage, label, advisory = false) {
  assert.ok(stage && (!Object.hasOwn(stage, 'if') || stage.if === true), `${label} must run unconditionally`)
  const allowed = Object.hasOwn(stage, 'continue-on-error') ? stage['continue-on-error'] : false
  assert.equal(allowed, advisory, `${label} must ${advisory ? 'be advisory' : 'block CI on failure'}`)
}

function checkJob(job, name, runner, expected) {
  checkEnabled(job, name)
  assert.equal(job['runs-on'], runner)
  assert.equal(job.needs, undefined, `${name} must not depend on another job being selected`)
  assert.equal(job.defaults?.run, undefined, `${name} must use the default runner shell and directory`)
  assert.equal(job.steps.length, expected.length, `${name} must include every gate as a separate step`)
  for (const [index, command] of expected.entries()) {
    const step = job.steps[index]
    const label = `${name} step ${index + 1}: ${command}`
    checkEnabled(step, label, command === sync)
    if (command.startsWith('actions/')) {
      assert.ok(step.uses?.startsWith(`${command}@`) && !step.run, label)
      if (command === 'actions/setup-python') assert.equal(step.with?.['python-version'], '3.11', label)
    } else {
      assert.equal(step.uses, undefined, label)
      assert.equal(step.shell, undefined, label)
      assert.equal(step['working-directory'], undefined, label)
      assert.equal(step.run?.trim(), command, label)
    }
  }
}

function checkJs(job) {
  checkJob(job, 'js', 'ubuntu-latest', [
    'actions/checkout', 'actions/setup-node', 'actions/setup-python', 'npm ci',
    'npm run typecheck', 'npm run drift:check', sync, 'npm run test:js', 'npm run build',
    'npm run test:node', 'npm run drift:python', 'npm run audit:package',
  ])
  assert.equal(job.strategy, undefined, 'JS gates must not be filtered by a matrix')
}

function checkPython(job) {
  checkJob(job, 'test', '${{ matrix.os }}', [
    'actions/checkout', 'actions/setup-python', `${required.test} -v`, `${required['test:setup']} -v`,
  ])
  const matrix = job.strategy?.matrix
  assert.deepEqual(Object.keys(matrix ?? {}), ['os'], 'the OS matrix must not include exclusions or overrides')
  assert.deepEqual([...matrix.os].sort(), ['macos-latest', 'ubuntu-latest', 'windows-latest'])
}

test('CI checks pull requests and main pushes without shell overrides', () => {
  assert.equal(workflow.on.pull_request, null)
  assert.deepEqual(workflow.on.push, { branches: ['main'] })
  assert.equal(workflow.defaults?.run, undefined)
})

test('check:ci runs the required scripts in order and verifies their implementations', () => checkScripts(scripts))
test('CI builds before contracts, requires drift and audit, and keeps only sync advisory', () => checkJs(workflow.jobs.js))
test('CI runs both Python 3.11 suites on all three operating systems', () => checkPython(workflow.jobs.test))

function rejectsChange(check, original, change) {
  const copy = structuredClone(original)
  change(copy)
  assert.throws(() => check(copy), { code: 'ERR_ASSERTION' })
}

test('disabled, advisory, missing and reordered JS gates are rejected', () => {
  const reject = change => rejectsChange(checkJs, workflow.jobs.js, change)
  const drift = job => job.steps.find(step => step.run === 'npm run drift:python')
  reject(job => { drift(job).if = false })
  reject(job => { job.if = '${{ false }}' })
  reject(job => { job['continue-on-error'] = true })
  reject(job => { drift(job)['continue-on-error'] = true })
  reject(job => { job.steps.find(step => step.run === sync)['continue-on-error'] = false })
  reject(job => { job.steps = job.steps.filter(step => step.run !== 'npm run audit:package') })
  reject(job => {
    const build = job.steps.findIndex(step => step.run === 'npm run build')
    job.steps.splice(build + 1, 0, ...job.steps.splice(build, 1))
  })
})

test('matrix exclusions and skipped or empty Python suites are rejected', () => {
  const reject = change => rejectsChange(checkPython, workflow.jobs.test, change)
  reject(job => { job.strategy.matrix.exclude = [{ os: 'windows-latest' }] })
  reject(job => { job.if = false })
  for (const [index, step] of workflow.jobs.test.steps.entries()) {
    if (!step.run) continue
    reject(job => { job.steps[index].run = 'true' })
    reject(job => { job.steps[index].if = '${{ false }}' })
    reject(job => { job.steps[index]['continue-on-error'] = true })
  }
})

test('an alternate local entry point or no-op implementation cannot satisfy check:ci', () => {
  rejectsChange(checkScripts, scripts, entries => {
    entries.alternate = entries['check:ci']
    delete entries['check:ci']
  })
  rejectsChange(checkScripts, scripts, entries => { entries['drift:python'] = 'true' })
})
