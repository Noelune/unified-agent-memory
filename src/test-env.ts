/**
 * test-env — the one answer to "is this process a test runner?".
 *
 * `apply()` is called by unit tests that boot the host half, and the
 * background passes it schedules (upgrade reconcile, lifecycle catch-up)
 * default to the *real* home directory and the vault named in the real
 * `~/.unified-memory.yaml`. A test that writes outside its temp directory is a
 * bug in the test, but a test cannot prevent it on its own: the work is
 * scheduled from inside the module under test. So those modules refuse by
 * default, and they ask this function — one copy, so the two guards cannot
 * drift apart again.
 *
 * Three runners have to be recognised: vitest sets `VITEST`, a hand-set suite
 * sets `NODE_ENV=test`, and `node --test` sets **only** `NODE_TEST_CONTEXT`.
 * Each gap has happened:
 *
 *   - before the upgrade guard existed, `npm run check` wrote
 *     `~/.unified-memory/bin/memory` and `upgrade.json` on the developer's
 *     machine;
 *   - while the upgrade guard missed `NODE_TEST_CONTEXT`, `npm run test:node`
 *     rewrote `~/.dsh/AGENTS.md` and `~/.codex/AGENTS.md` to point at a test
 *     fixture (`C:/fixture-vault`);
 *   - while the catch-up guard missed it (2026-12-22), `npm run test:node`
 *     resolved the vault from the real config and ran a write-mode catch-up
 *     (promote, forget, drift) against it.
 *
 * This only gates background work the plugin starts by itself. It is not a
 * production switch: outside a test runner nothing here changes behaviour.
 *
 * @module src/test-env
 */

export function isTestProcess(env: Record<string, string | undefined> = process.env): boolean {
  return Boolean(env.VITEST)
    || env.NODE_ENV === 'test'
    || env.NODE_TEST_CONTEXT !== undefined
}
