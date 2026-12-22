/**
 * `node --import` preload for `npm run test:node` (see isolation.mjs).
 *
 * `node --test` forwards `--import` to every per-file child, so the runner and
 * each test file are isolated before any test module is loaded. The runner
 * creates the temp home and prints the summary; children reuse it.
 */

import path from 'node:path'
import {
  checkEnvironment, ensureIsolation, formatViolations, installGuards, setCurrentTest, takeViolations,
} from './isolation.mjs'

ensureIsolation({ announce: true })
installGuards()

const testFile = process.argv[1] ?? ''
if (process.env.NODE_TEST_CONTEXT !== undefined && /\.test\.mjs$/.test(testFile)) {
  const { afterEach, beforeEach } = await import('node:test')
  beforeEach((t) => {
    setCurrentTest(`${path.basename(testFile)} > ${t.fullName ?? t.name}`)
    checkEnvironment()
  })
  afterEach(() => {
    try {
      checkEnvironment()
    } catch {
      // Recorded by checkEnvironment; reported below with everything else.
    }
    setCurrentTest(null)
    const violations = takeViolations()
    if (violations.length > 0) throw new Error(formatViolations(violations))
  })
}
