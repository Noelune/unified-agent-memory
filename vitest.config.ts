import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    include: ['test/**/*.test.ts'],
    environment: 'node',
    // Temp home, scrubbed env, fail-closed production-path guard: see
    // test/support/isolation.mjs.
    globalSetup: ['test/support/vitest-global.mjs'],
    setupFiles: ['test/support/vitest-setup.mjs'],
  },
})
