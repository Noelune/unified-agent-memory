import { describe, expect, it, vi } from 'vitest'

// Stub the core runner so the degradation branch is exercised without spawning
// Python. `/status` has the same need; see the stub-core note in plugin.test.ts.
vi.mock('../src/utils.ts', () => ({ runCore: vi.fn() }))

import {
  SEARCH_LIMIT,
  SEARCH_PATH,
  buildSearchArgs,
  clampSearchLimit,
  handleSearch,
  shapeSearchResult,
} from '../src/route-search.ts'
import { runCore } from '../src/utils.ts'

describe('buildSearchArgs', () => {
  it('puts the query after the -- terminator and asks for JSON', () => {
    // The terminator is the fix for `?q=--json`: argparse reads every token
    // after `--` as positional, so a dash-leading query can no longer be
    // mistaken for a flag. Flags must therefore all come BEFORE it.
    expect(buildSearchArgs('记忆', false)).toEqual(['search', '--json', '--', '记忆'])
  })

  it('adds --hybrid only when requested', () => {
    expect(buildSearchArgs('记忆', true)).toEqual(['search', '--json', '--hybrid', '--', '记忆'])
  })

  it('forwards a limit so ?limit= is not silently ignored', () => {
    // The route used to accept `?limit=20` and drop it on the floor, which
    // reads as a broken parameter rather than an unsupported one.
    expect(buildSearchArgs('记忆', false, 20)).toEqual([
      'search', '--json', '--limit', '20', '--', '记忆',
    ])
    expect(buildSearchArgs('记忆', true, 3)).toEqual([
      'search', '--json', '--hybrid', '--limit', '3', '--', '记忆',
    ])
  })

  it('omits a limit that would make argparse exit non-zero', () => {
    for (const bad of [0, -1, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(buildSearchArgs('q', false, bad)).toEqual(['search', '--json', '--', 'q'])
    }
  })

  it('omits a fractional limit instead of passing a float to type=int', () => {
    // `--limit 8.5` exits 2 with empty stdout, which the route renders as a
    // dead core. Truncation is the route's contract; the CLI never sees 8.5.
    expect(buildSearchArgs('q', false, 8.5)).toEqual(['search', '--json', '--limit', '8', '--', 'q'])
  })

  it('accepts an --as-of date and refuses a malformed one', () => {
    expect(buildSearchArgs('q', false, undefined, '2026-11-01')).toEqual([
      'search', '--as-of', '2026-11-01', '--json', '--', 'q',
    ])
    // A malformed date would make argparse's date handling fail; dropping it
    // keeps the call a normal "now" search instead of an empty failure.
    expect(buildSearchArgs('q', false, undefined, 'last tuesday')).toEqual([
      'search', '--json', '--', 'q',
    ])
  })

  it('keeps a dash-leading query as a value, never as a flag', () => {
    // Regression: `search -- --json` is the only spelling argparse accepts for
    // that query, and the old builder emitted `['search', q, '--json']`, which
    // made `--json` the query's flag and returned `{ok:false, count:0}`.
    const args = buildSearchArgs('--json', false)
    expect(args[args.length - 1]).toBe('--json')
    expect(args.slice(0, -1)).toContain('--')
    expect(args.indexOf('--')).toBe(args.length - 2)
  })
})

describe('clampSearchLimit', () => {
  it('defaults to the core default when absent or unusable', () => {
    expect(clampSearchLimit(null)).toBe(SEARCH_LIMIT)
    expect(clampSearchLimit('')).toBe(SEARCH_LIMIT)
    expect(clampSearchLimit('abc')).toBe(SEARCH_LIMIT)
    expect(clampSearchLimit('0')).toBe(SEARCH_LIMIT)
    expect(clampSearchLimit('-5')).toBe(SEARCH_LIMIT)
  })

  it('floors fractional values and clamps the ceiling', () => {
    expect(clampSearchLimit('7.9')).toBe(7)
    expect(clampSearchLimit('999999')).toBe(50)
  })
})

describe('shapeSearchResult', () => {
  it.each([{}, { results: null }, { results: {} }, { results: [null] }, { results: [{ doc: 'x' }] },
    { results: [{ doc: 'x', title: 4, snippet: '' }] },
  ])('rejects missing and malformed pages: %j', data => {
    expect(shapeSearchResult(JSON.stringify({ ok: true, command: 'search', data })))
      .toMatchObject({ ok: false, count: null, results: null })
  })

  it('counts only hits on a valid page, including a measured empty page', () => {
    const hit = { doc: 'a.md', title: 'A', snippet: '' }
    for (const results of [[], [hit]]) {
      const raw = JSON.stringify({ ok: true, command: 'search', data: { results, count: 90 } })
      expect(shapeSearchResult(raw)).toMatchObject({ ok: true, count: results.length, results })
    }
  })

  it('unwraps the core envelope', () => {
    const raw = JSON.stringify({
      ok: true,
      command: 'search',
      data: { query: '记忆', mode: 'local', count: 1,
              results: [{ doc: 'a.md', title: 'A', snippet: '', query: '记忆', untrusted: true }] },
    })
    const got = shapeSearchResult(raw)
    expect(got.ok).toBe(true)
    expect(got.count).toBe(1)
    expect(got.results).toHaveLength(1)
  })

  it('accepts a hybrid page whose matched text is in line, exposing snippet', () => {
    const raw = JSON.stringify({
      ok: true, command: 'search',
      data: { query: '记忆', mode: 'hybrid', count: 1, streams: ['lexical', 'vector'],
              results: [{ id: 'abc', doc: 'a.md', title: 'A', line: '匹配行', score: 0.91 }] },
    })
    expect(shapeSearchResult(raw)).toEqual({
      ok: true, query: '记忆', count: 1,
      results: [{ doc: 'a.md', title: 'A', snippet: '匹配行' }],
    })
  })

  it('reports unavailable on unparseable output', () => {
    const got = shapeSearchResult('not json')
    expect(got.ok).toBe(false)
    expect(got.results).toBeNull()
    expect(got.count).toBeNull()
  })

  it('degrades when the envelope reports failure', () => {
    const got = shapeSearchResult(JSON.stringify({ ok: false, error: 'nope' }))
    expect(got.ok).toBe(false)
    expect(got.results).toBeNull()
  })
})

describe('handleSearch', () => {
  const cfg = {
    vaultPath: 'C:/tmp/vault', pythonPath: 'python',
    corePath: 'C:/tmp/core',
  }

  it('reports unavailable when the core call fails', async () => {
    // Mutation-proof: flipping `if (!r.ok)` to return `ok: true` must break
    // this test, not stay green.
    vi.mocked(runCore).mockResolvedValue({ ok: false, output: '', kind: 'crash', error: 'boom' })

    const got = await handleSearch(cfg, '记忆', false)

    expect(got.ok).toBe(false)
    expect(got.results).toBeNull()
    expect(got.count).toBeNull()
  })
})

describe('SEARCH_PATH', () => {
  it('is namespaced under the plugin', () => {
    expect(SEARCH_PATH.startsWith('/api/dsh-unified-agent-memory/')).toBe(true)
  })
})
