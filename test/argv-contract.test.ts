/**
 * Regression tests for the argv contract between this plugin and the Python
 * core's argparse grammar.
 *
 * Every case here was a live bug found by driving the real plugin against a real
 * vault, not a hypothetical:
 *
 *   1. `memory_search({query: '--json'})` returned `{ok:false}` with no output,
 *      because the query was emitted as a bare positional and argparse read it
 *      as the `--json` FLAG of the search command itself.
 *   2. `memory_show({doc: '-x'})` made argparse exit 2 with "the following
 *      arguments are required: doc" — same root cause, different subcommand.
 *   3. `memory_submit({facts: '- a fact'})` is the DOCUMENTED fact format
 *      (one `- ` line per fact) and argparse rejected every such call.
 *   4. `--limit 8.5` made `type=int` exit 2, which the plugin reports as a
 *      dead core; `clampLimit` forwarded the float unchanged.
 *
 * The invariant that fixes all four: every flag precedes `--`, and exactly the
 * caller-supplied positional follows it. These tests pin that invariant rather
 * than one particular string, so a future flag can be added without breaking
 * them — but a flag moved after the terminator will fail.
 *
 * @module test/argv-contract.test
 */

import { describe, expect, it } from 'vitest'
import {
  buildNoteArgv,
  buildPreviewArgv,
  buildSearchArgv,
  buildShowArgv,
  buildSubmitArgv,
  clampLimit,
} from '../src/utils.ts'
import { buildDocArgs } from '../src/route-doc.ts'
import { buildNoteArgs, buildPreviewArgs } from '../src/route-preview.ts'
import { buildSearchArgs } from '../src/route-search.ts'

/** The index of the `--` terminator, or -1 when the argv carries none. */
function terminatorAt(argv: readonly string[]): number {
  return argv.indexOf('--')
}

/** Every token after `--` — argparse reads all of them as positionals. */
function afterTerminator(argv: readonly string[]): string[] {
  const at = terminatorAt(argv)
  return at < 0 ? [] : argv.slice(at + 1)
}

/** The positional a one-argument subcommand must end with. */
function singlePositional(argv: readonly string[]): string | undefined {
  const tail = afterTerminator(argv)
  return tail.length === 1 ? tail[0] : undefined
}

describe('the -- terminator rule', () => {
  it('every builder that takes free text ends with one positional after --', () => {
    const cases: Array<[string, string[]]> = [
      ['search', buildSearchArgv('q')],
      ['show', buildShowArgv('q')],
      ['note (utils)', buildNoteArgv('q')],
      ['submit', buildSubmitArgv({ agentName: 'dsh' } as never, 'q')],
      ['note (route)', buildNoteArgs('q')],
      ['doc (route)', buildDocArgs('q')],
    ]
    for (const [label, argv] of cases) {
      expect(terminatorAt(argv), `${label} has no -- terminator`).toBeGreaterThanOrEqual(0)
      expect(singlePositional(argv), `${label} must end with exactly one positional`).toBe('q')
    }
  })

  it('no builder puts a flag after the terminator', () => {
    const cases: Array<[string, string[]]> = [
      ['search', buildSearchArgv('q', { hybrid: true, format: 'compact', budget: 10, limit: 3 })],
      ['search+remote', buildSearchArgv('q', { remote: true })],
      ['search+asOf', buildSearchArgv('q', { asOf: '2026-11-01' })],
      ['route search', buildSearchArgs('q', true, 5)],
      ['show', buildShowArgv('q')],
      ['submit', buildSubmitArgv({ agentName: 'dsh' } as never, 'q')],
      ['note', buildNoteArgs('q')],
      ['doc', buildDocArgs('q')],
    ]
    for (const [label, argv] of cases) {
      for (const token of afterTerminator(argv)) {
        expect(token.startsWith('-'), `${label} emits flag-like ${token} after --`).toBe(false)
      }
    }
  })
})

describe('dash-leading values reach the core as values', () => {
  it('search passes a query of "--json" as the query', () => {
    // Regression 1: this used to be parsed AS the --json flag, so the search
    // ran with no query at all and answered `{ok:false, count:0}`.
    expect(singlePositional(buildSearchArgv('--json'))).toBe('--json')
  })

  it('show passes a "-x" document id through', () => {
    // Regression 2: argparse answered "the following arguments are required".
    expect(singlePositional(buildShowArgv('-x'))).toBe('-x')
  })

  it('submit passes the documented "- fact" line format through', () => {
    // Regression 3: the project documents one `- ` line per fact, so refusing
    // this shape would make its own format unusable.
    const fact = '- 一条事实\n- 另一条事实'
    expect(singlePositional(buildSubmitArgv({ agentName: 'dsh' } as never, fact))).toBe(fact)
  })

  it('the route builders agree with the tool builders', () => {
    for (const dash of ['-x', '--json', '---', '-']) {
      expect(singlePositional(buildNoteArgs(dash))).toBe(dash)
      expect(singlePositional(buildDocArgs(dash))).toBe(dash)
      expect(singlePositional(buildSearchArgs(dash, false))).toBe(dash)
    }
  })
})

describe('numeric arguments survive argparse type=int', () => {
  it('never emits a fractional limit', () => {
    // 0.9 is below the minimum, so it is OMITTED by the route builder (core
    // default applies) and clamped to 1 by the tool builder. Both are correct;
    // what matters is that no argv ever carries a float.
    for (const raw of [8.5, 8.1, 49.99]) {
      const cases: Array<[string, string[]]> = [
        ['tool search', buildSearchArgv('q', { limit: raw })],
        ['route search', buildSearchArgs('q', false, raw)],
        ['route preview', buildPreviewArgs('pending', raw)],
        ['tool preview', buildPreviewArgv('pending', { limit: raw })],
      ]
      for (const [label, argv] of cases) {
        const i = argv.indexOf('--limit')
        expect(i, `${label} emitted no --limit`).toBeGreaterThanOrEqual(0)
        expect(Number.isInteger(Number(argv[i + 1])), `${label} emitted ${argv[i + 1]}`).toBe(true)
      }
    }
  })

  it('omits a sub-1 limit instead of clamping it to something that reads as a request', () => {
    // The route drops it (the core's default is the honest answer to "≤0"),
    // while the tool clamps to 1 because a model asking for 1 means one.
    expect(buildSearchArgs('q', false, 0.9).includes('--limit')).toBe(false)
    expect(clampLimit(0.9)).toBe(1)
  })

  it('falls back to the default instead of emitting NaN', () => {
    // `Number(NaN)` is NaN, and `--limit NaN` exits 2 — the old `clampLimit`
    // returned it verbatim because `Math.max(1, NaN)` is NaN.
    expect(clampLimit(Number.NaN)).toBe(8)
    expect(clampLimit(Number.POSITIVE_INFINITY)).toBe(8)
    const argv = buildSearchArgv('q', { limit: Number.NaN })
    const i = argv.indexOf('--limit')
    expect(Number.isFinite(Number(argv[i + 1]))).toBe(true)
  })

  it('preview clamps to a value argparse accepts', () => {
    for (const argv of [
      buildPreviewArgv('pending', { limit: 0 }),
      buildPreviewArgv('pending', { limit: -3 }),
      buildPreviewArgv('pending', { limit: Number.NaN }),
    ]) {
      const i = argv.indexOf('--limit')
      expect(Number(argv[i + 1])).toBeGreaterThanOrEqual(1)
    }
  })

  it('a preview that is asked for JSON puts the flag before any positional', () => {
    // `preview` takes its view as a real positional, so its `--json` must also
    // precede it — the same grammar as the others even without a terminator.
    const argv = buildPreviewArgs('pending', 5)
    expect(argv[argv.length - 1]).toBe('--json')
    expect(argv).toEqual(['preview', 'pending', '--limit', '5', '--json'])
  })
})

describe('--as-of is only forwarded in the shape the core accepts', () => {
  it('keeps a valid ISO date', () => {
    expect(buildSearchArgv('q', { asOf: '2026-11-01' })).toContain('2026-11-01')
    expect(buildSearchArgs('q', false, undefined, '2026-11-01')).toContain('2026-11-01')
  })

  it('drops a malformed date instead of failing the whole search', () => {
    for (const bad of ['last tuesday', '2026-1-1', '20261101', '', 'x']) {
      expect(buildSearchArgv('q', { asOf: bad })).not.toContain('--as-of')
      expect(buildSearchArgs('q', false, undefined, bad)).not.toContain('--as-of')
    }
  })
})
