import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const { scripts } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const workflow = readFileSync(new URL('../.github/workflows/ci.yml', import.meta.url), 'utf8')
  .replace(/\r\n/g, '\n')

function job(name) {
  const block = workflow.split(/(?=^  [\w-]+:$)/m).find(part => part.startsWith(`  ${name}:`))
  assert.ok(block, `CI must define the ${name} job`)
  return block
}

function jsStep(script) {
  const steps = job('js').split(/^      - /m).slice(1)
  const step = steps.find(block => block.split('\n').some(line => line.trim() === `run: npm run ${script}`))
  assert.ok(step, `CI js must run npm run ${script} as a separate step`)
  return step
}

test('CI js requires the Python template drift check', () => {
  const step = jsStep('drift:python')
  const allowFailure = step.match(/^ *continue-on-error: *(.*)$/m)?.[1] ?? 'false'
  assert.equal(allowFailure, 'false', 'drift:python must block CI on failure')
})

test('a local CI gate requires package audit and Python drift, building before contracts', () => {
  const required = ['typecheck', 'drift:check', 'test:js', 'test', 'test:setup', 'build',
    'test:node', 'audit:package', 'drift:python']
  const gate = Object.values(scripts)
    .map(script => script.split(/\s*&&\s*/).map(command => command.replace(/^npm (?:run )?/, '')))
    .find(commands => required.every(name => commands.includes(name)) && !commands.includes('sync:check'))
  assert.ok(gate, 'package.json needs a required-check chain including audit:package and drift:python without blocking on sync:check')
  assert.ok(gate.indexOf('build') < gate.indexOf('test:node'), 'build must precede test:node')
})

test('CI keeps sync advisory and runs Python 3.11 on all three platforms', () => {
  assert.match(jsStep('sync:check'), /^ *continue-on-error: true$/m)
  const python = job('test')
  assert.match(python, /^    runs-on: \$\{\{ matrix\.os \}\}$/m)
  assert.match(python, /^ +python-version: ["']?3\.11["']?$/m)
  const platforms = python.match(/^      matrix:\n        os: \[([^\]]+)\]/m)?.[1]
  assert.ok(platforms, 'Python tests must define an OS matrix')
  assert.deepEqual(platforms.split(/,\s*/).sort(), ['macos-latest', 'ubuntu-latest', 'windows-latest'])
})
