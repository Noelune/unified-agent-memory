/**
 * vitest `setupFiles`: guard every test file (see isolation.mjs). Runs in each
 * worker before the test module is imported.
 */

import { afterEach, beforeEach } from 'vitest'
import {
  checkEnvironment, ensureIsolation, formatViolations, installGuards, setCurrentTest, takeViolations,
} from './isolation.mjs'

ensureIsolation()
installGuards()

beforeEach((ctx) => {
  setCurrentTest(`${ctx.task.file?.name ?? 'unknown'} > ${ctx.task.name}`)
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
