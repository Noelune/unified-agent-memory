/**
 * vitest `globalSetup`: isolate the main process before any worker starts, so
 * every worker inherits the temp home (see isolation.mjs).
 */

import { ensureIsolation } from './isolation.mjs'

export default function setup() {
  ensureIsolation({ announce: true })
}
