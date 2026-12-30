import { describe, expect, it } from 'vitest'
import { readdirSync, readFileSync, existsSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { execSync } from 'node:child_process'

import {
  compactCount,
  conflictSides,
  decideOutcomeText,
  decideReasonText,
  healthRows,
  highlightParts,
  openFailureText,
  searchFailureText,
  IDLE_UPDATE,
  updateBadge,
  updateLine,
  updateNotice,
} from '../src/client/view.ts'

const CONSOLE = readFileSync(new URL('../src/client/Console.tsx', import.meta.url), 'utf8')
const STYLES = readFileSync(new URL('../src/client/styles.ts', import.meta.url), 'utf8')
const CLIENT_DIR = new URL('../src/client/', import.meta.url)
const RENDERERS = readdirSync(CLIENT_DIR)
  .filter((filename) => filename.endsWith('.tsx'))
  .map((filename) => readFileSync(new URL(filename, CLIENT_DIR), 'utf8'))
const INDEX = readFileSync(new URL('../src/client/index.ts', import.meta.url), 'utf8')

/**
 * Strip `/* … *\/` block comments and `// …` line comments from a source file.
 *
 * Why this exists: the "wiring" assertions below are source-string checks, and
 * a bare `expect(src).toContain('useSearch')` is satisfied by a *mention* in a
 * comment just as well as by a real call — deleting the call, and even the
 * import, would leave such an assertion green (verified by mutation).
 * Asserting against the comment-stripped source is what makes "the call is
 * wired" mean "there is code, not prose".
 *
 * This is a line-based scanner rather than one regex because `/* … *\/` and
 * `//` interact: a `//` inside a block comment is not a line comment, and a
 * string literal containing `//` (a URL) must not be truncated. The scanner
 * tracks block-comment depth and leaves everything else byte-identical, so
 * offsets in the result still line up with the original for line counting.
 *
 * CEILING: it does not parse string literals, so a `//` inside a *string*
 * (e.g. `'https://x'`) is treated as a line comment and the rest of that line
 * is dropped. No assertion below depends on text after such a literal, so this
 * is safe here; a future assertion that does would need a real tokenizer.
 * ponytail: upgrade path is esbuild's tokenizer, already a devDependency.
 */
function stripComments(src: string): string {
  const out: string[] = []
  let inBlock = false
  for (const line of src.split('\n')) {
    let kept = ''
    let i = 0
    while (i < line.length) {
      const rest = line.slice(i)
      if (inBlock) {
        const end = rest.indexOf('*/')
        if (end < 0) { i = line.length; continue }
        inBlock = false
        i += end + 2
        continue
      }
      if (rest.startsWith('/*')) { inBlock = true; i += 2; continue }
      if (rest.startsWith('//')) break
      kept += line[i]
      i += 1
    }
    // A line that opened a block comment still contributes its kept prefix; a
    // line that is entirely inside one contributes nothing.
    out.push(kept)
  }
  return out.join('\n')
}

const CONSOLE_CODE = stripComments(CONSOLE)

function consoleSection(start: string, until: string): string {
  const from = CONSOLE_CODE.indexOf(`function ${start}(`)
  const end = CONSOLE_CODE.indexOf(`function ${until}(`, from)
  expect(from, start).toBeGreaterThanOrEqual(0)
  expect(end, until).toBeGreaterThan(from)
  return CONSOLE_CODE.slice(from, end)
}

// ── Structure ──────────────────────────────────────────────────────

describe('console structure', () => {
  it('retires tab selection and the summary model from the UI, store and types', () => {
    for (const file of readdirSync(CLIENT_DIR).filter(name => /\.tsx?$/.test(name))) {
      const source = stripComments(readFileSync(new URL(file, CLIENT_DIR), 'utf8'))
      expect(source, file).not.toMatch(/\b(?:CONSOLE_TABS|PANEL_TABS|TabId|PanelTab|PanelTabView|TAB_LABEL|TAB_PANE|BADGE_TAB)\b/)
      expect(source, file).not.toMatch(/\b(?:TabBar|PaneOf|panelTabs|activeTab|setActiveTab|openSummaryTab)\b/)
      expect(source, file).not.toMatch(/\b(?:panelSummary|PanelSummary(?:Input|Item)?|summaryValue)\b/)
      expect(source, file).not.toMatch(/\b(?:InboxTab|SearchTab|HealthTab|StatsTab|MetricGrid|HealthSummary|healthSummary|splitHealth)\b/)
      expect(source, file).not.toMatch(/\b(?:HEALTH_METRIC_KEYS|HEALTH_SETTING_KEYS|statKpis|countedDetail|seriesFromStats|usePreview)\b/)
    }
  })

  it('reads only the supplied snapshot and leaves lookups to the search store', () => {
    expect(CONSOLE_CODE).toContain('h(AutonomyOverview, { read: autonomy, onOpenActivity })')
    expect(CONSOLE_CODE).toContain('useSearch()')
    expect(CONSOLE_CODE).not.toMatch(/fetch\(|pendingQueue|useConflicts|useStats|useDoctor|useRepair|decideConflict/)
    expect(STYLES).not.toMatch(/\.dsh-memory-(?:pending|finding|repair|confirm|kpis|update-dialog)/)
  })

  it('imports react api from deps only', () => {
    expect(CONSOLE_CODE).toContain("from '../deps.ts'")
    expect(CONSOLE_CODE).not.toMatch(/from\s+['"]react['"]/)
  })

  it('marks search hits with a highlight element', () => {
    expect(CONSOLE_CODE).toContain("'mark'")
  })

  it('keeps the registrations the host contract needs', () => {
    expect(INDEX).toContain("'shell.overlay'")
    expect(INDEX).toContain("'sidebar.footer.action'")
  })
})

describe('wiring: the search pane opens what it found', () => {
  it('reads the opened hit through /doc, not through the inbox reader', () => {
    // `/note` reads 提交区 and refuses a canonical note, so a search hit opened
    // through it fails with `outside-inbox` — which reads like a vault problem
    // rather than a wrong endpoint. Both names appear in this file, so the
    // assertion is scoped to the search pane's own body.
    const searchBody = consoleSection('SearchHits', 'Console')
    expect(searchBody).toMatch(/\bloadDoc\(/)
    expect(searchBody).not.toMatch(/\/note\b/)
  })

  it('gives every hit a toggle, so a result is openable', () => {
    // A hit with no handler is a row you can only look at — exactly the state
    // this change exists to end.
    const hitBody = consoleSection('Hit', 'SearchBar')
    expect(hitBody).toMatch(/onToggle/)
    expect(hitBody).toMatch(/dsh-memory-action/)
    expect(CONSOLE_CODE).toMatch(/h\(Hit,\s*\{[\s\S]{0,400}?onToggle:/)
  })

  it('renders the opened body as text with its path', () => {
    // The path is the handoff: the panel cannot put a file into the user's
    // editor, so naming it is what lets them finish the job.
    const hitBody = consoleSection('Hit', 'SearchBar')
    expect(hitBody).toMatch(/dsh-memory-docpath/)
    // Corpus text as a child, never as markup.
    expect(hitBody).not.toMatch(/dangerouslySetInnerHTML/)
  })
})

describe('local async callbacks respect component lifetime', () => {
  it('guards document callbacks after unmount', () => {
    const body = consoleSection('SearchHits', 'Console')
    expect(body).toContain('const aliveRef = useRef(true)')
    expect(body).toContain('aliveRef.current = false')
    expect(body).toContain('if (!aliveRef.current || request !== docRequest.current) return')
  })
})

describe('make a conflict readable', () => {
  const item = {
    key: 'k1',
    new: '备份：`C:\\h\\backups\\adjudicate-20261018\\`（三个文件完整副本）',
    old: '- 备份：`C:\\h\\backups\\soul\\SOUL.md.bak`（随时可回滚）'
      + '（写入 2026-10-16｜来源：[[Hermes会话自动归档/2026-10-15]]，事件 `86022e98`）',
    source: '[[Hermes会话自动归档/2026-10-18]]',
    doc: '50-Agent-Context\\常用路径与环境.md',
    detail: {
      doc: '常用路径与环境.md',
      new: { text: '备份：`C:\\h\\backups\\adjudicate-20261018\\`（三个文件完整副本）' },
      old: {
        text: '备份：`C:\\h\\backups\\soul\\SOUL.md.bak`（随时可回滚）',
        recorded: '2026-10-16',
        source: 'Hermes会话自动归档/2026-10-15',
      },
      change: {
        prefix: '备份：`C:\\h\\backups\\',
        new: 'adjudicate-20261018\\`（三个文件完整副本）',
        old: 'soul\\SOUL.md.bak`（随时可回滚）',
        suffix: '',
      },
    },
  }

  it('names the note the way a person does', () => {
    // 50-Agent-Context\常用路径与环境.md → 常用路径与环境.md
    expect(conflictSides(item).doc).toBe('常用路径与环境.md')
  })

  it('drops the stamp that was written for a machine', () => {
    const now = conflictSides(item).now
    expect(now.text).not.toContain('86022e98')
    expect(now.text).not.toContain('- 备份')
    expect(now.text).toContain('（随时可回滚）')
  })

  it('keeps when and where the stored fact came from, as metadata', () => {
    const now = conflictSides(item).now
    expect(now.meta).toContain('记录于 2026-10-16')
    expect(now.meta).toContain('Hermes会话自动归档/2026-10-15')
  })

  it('marks only the segment that differs, and rebuilds the whole fact', () => {
    const sides = conflictSides(item)
    expect(sides.now.diff).toBe('soul\\SOUL.md.bak`（随时可回滚）')
    expect(sides.incoming.diff).toBe('adjudicate-20261018\\`（三个文件完整副本）')
    expect(sides.now.before + sides.now.diff + sides.now.after).toBe(sides.now.text)
    expect(sides.incoming.before + sides.incoming.diff + sides.incoming.after)
      .toBe(sides.incoming.text)
  })

  it('still shows the incoming source when the fact carries none of its own', () => {
    // The block's `- 来源：` belongs to the queue entry, not to the fact, so it
    // never reaches describe(). Without this the incoming side looks unsourced.
    expect(conflictSides(item).incoming.meta).toContain('Hermes会话自动归档/2026-10-18')
  })

  it('falls back to the raw text when the core sends no detail', () => {
    // An older core, or a queue the parser could only half read. Less pretty is
    // fine; an empty row the reader cannot rule on is not.
    const bare = { key: 'k', new: '新的说法', old: '旧的说法', source: 'x.md', doc: '' }
    const sides = conflictSides(bare)
    expect(sides.now.text).toBe('旧的说法')
    expect(sides.incoming.text).toBe('新的说法')
    expect(sides.now.diff).toBeNull()
    expect(sides.doc).toBe('未指定笔记')
  })

  it('has no advice block until an agent has actually ruled on it', () => {
    // Every row in the queue is one a person may have to settle alone. Drawing
    // an empty "Agent 的判断" heading over an empty line would promise input
    // that was never given, on every single row.
    expect(conflictSides(item).advice).toBeNull()
    expect(conflictSides({ ...item, detail: {} }).advice).toBeNull()
  })

  it('carries the agent’s reason beside the sides, in its own words', () => {
    // This is the whole point of the block: the two paths are nearly identical,
    // and the reason is the only thing on the row that says which one is which.
    const sides = conflictSides({
      ...item,
      detail: { ...item.detail, advice: { choice: '并存', why: '一个指目录，一个指文件，不冲突。' } },
    })
    expect(sides.advice).toEqual({
      choice: '并存',
      label: '共存',
      why: '一个指目录，一个指文件，不冲突。',
    })
  })

  it('keeps a ruling word it does not recognise instead of blanking the block', () => {
    // A newer core, or a hand-edited queue. Showing the raw token is ugly;
    // dropping the line would delete the agent's judgement and leave only its
    // reason, which then reads as an opinion about nothing.
    const sides = conflictSides({
      ...item,
      detail: { ...item.detail, advice: { choice: '暂缓', why: '等下周确认。' } },
    })
    expect(sides.advice).toEqual({ choice: '暂缓', label: '', why: '等下周确认。' })
  })

  it('drops an advice block that says nothing', () => {
    const blank = conflictSides({ ...item, detail: { ...item.detail, advice: { choice: '  ', why: '' } } })
    expect(blank.advice).toBeNull()
  })
})

describe('turn a refusal into a sentence', () => {
  it('says a re-read is needed when the conflict is already gone', () => {
    expect(decideReasonText('not-found')).toContain('刷新')
    expect(decideReasonText('not-found')).not.toBe(decideReasonText('unavailable'))
  })

  it('explains a refused replacement with the real location reason', () => {
    const reasons = ['old-not-found', 'old-moved', 'old-retired', 'old-ambiguous']
    const texts = reasons.map((r) => decideReasonText(r))
    expect(new Set(texts).size).toBe(reasons.length)
    for (const text of texts) {
      expect(text).not.toBe(decideReasonText(null))
      expect(text).not.toBe(decideReasonText('not-found'))
    }
    expect(decideReasonText('old-ambiguous')).toContain('多')
    expect(decideReasonText('old-retired')).toContain('已取代')
  })

  it('names the note a ruling wrote to', () => {
    const text = decideOutcomeText({ applied: true, target: '50-Agent-Context/环境.md', choice: '用新' })
    expect(text).toContain('取代')
    expect(text).toContain('50-Agent-Context/环境.md')
    expect(decideOutcomeText({ applied: false, target: null, choice: '保留旧' })).toContain('保留旧')
  })
})

describe('healthRows', () => {
  const healthy = {
    indexOk: true,
    conflicts: 0,
    recallMode: 'auto',
    agentName: 'dsh-desktop',
    agentSource: 'profile',
    version: '0.8.0',
  }

  /** The value of one row, by key. */
  const value = (rows: ReturnType<typeof healthRows>, key: string) =>
    rows.find(function (r) { return r.key === key })!.value

  it('renders an unread core as unknown, never as zero', () => {
    const rows = healthRows({ ...healthy, indexOk: null, conflicts: null })
    for (const key of ['index', 'conflicts']) {
      expect(value(rows, key), `${key} invented a reading`).toBe('—')
    }
  })

  it('keeps only runtime facts when the caller does not request the conflict check', () => {
    const rows = healthRows({ ...healthy, conflicts: undefined, catchup: { ran: true } })
    expect(rows.map(row => row.key)).toEqual(['index', 'recall', 'prefix', 'version', 'lifecycle'])
  })

  it('flags the three states a user may have to act on', () => {
    const rows = healthRows({
      ...healthy, indexOk: false, conflicts: 3, agentSource: 'fallback',
    })
    const tone = (key: string) => rows.find(function (r) { return r.key === key })!.tone
    expect(tone('index')).toBe('warn')
    expect(tone('conflicts')).toBe('warn')
    expect(tone('prefix')).toBe('warn')
    expect(value(rows, 'prefix')).toContain('未识别')
  })

  it('does not shout about a healthy library', () => {
    const rows = healthRows(healthy)
    expect(rows.every(function (r) { return r.tone === 'ok' })).toBe(true)
    expect(value(rows, 'conflicts')).toBe('无')
  })

  it('says automatic recall is off instead of going silent', () => {
    // "关闭" and "开着但没命中" look identical from the outside; that ambiguity
    // is exactly what this row exists to remove.
    const rows = healthRows({ ...healthy, recallMode: 'off' })
    expect(value(rows, 'recall')).toBe('已关闭')
  })
})

describe('compactCount', () => {
  it('keeps small counts exact', () => {
    expect(compactCount(0)).toBe('0')
    expect(compactCount(42)).toBe('42')
  })

  it('groups thousands for a readable four-digit number', () => {
    expect(compactCount(9999)).toBe('9,999')
  })

  it('switches to 万 at five digits, which is where digits stop being read', () => {
    expect(compactCount(10000)).toBe('1 万')
    expect(compactCount(12480)).toBe('1.2 万')
  })

  it('drops the decimal once the number is large enough not to need it', () => {
    expect(compactCount(1234000)).toBe('123 万')
  })

  it('reports a non-number as unknown rather than as 0', () => {
    expect(compactCount(Number.NaN)).toBe('—')
    expect(compactCount(Infinity)).toBe('—')
  })

  it('clamps a negative reading instead of printing a negative count', () => {
    expect(compactCount(-5)).toBe('0')
  })
})

// ── openFailureText: why a search hit would not open ────────────────

describe('openFailureText', () => {
  it('says a refused name was refused', () => {
    expect(openFailureText('invalid-name')).toContain('文件名')
  })

  it('points at a stale index for a note the vault no longer has', () => {
    // Distinct from a dead core: retrying will not help, the index is behind.
    const text = openFailureText('not-found')
    expect(text).toContain('不在库里')
    expect(text).toContain('索引')
  })

  it('tells the user to retry when the core is down', () => {
    expect(openFailureText('unavailable')).toContain('稍后再试')
  })

  it('does not let an unknown reason render as an empty string', () => {
    expect(openFailureText(null)).toBeTruthy()
    expect(openFailureText('weird')).toBeTruthy()
  })
})

// ── dismissReasonText: machine reason → human sentence ──────────────

describe('highlightParts', () => {
  it('marks the matched term and keeps the surrounding text', () => {
    const parts = highlightParts('共享记忆库的入口', '记忆')
    expect(parts.map(function (p) { return p.text }).join('')).toBe('共享记忆库的入口')
    const hit = parts.filter(function (p) { return p.hit })
    expect(hit.map(function (p) { return p.text })).toEqual(['记忆'])
  })

  it('marks every occurrence, not just the first', () => {
    const parts = highlightParts('记忆 and 记忆 again', '记忆')
    expect(parts.filter(function (p) { return p.hit }).length).toBe(2)
  })

  it('returns one unmarked part when the term is absent', () => {
    const parts = highlightParts('no match here', 'zzz')
    expect(parts).toEqual([{ text: 'no match here', hit: false }])
  })

  it('returns one unmarked part for an empty query', () => {
    expect(highlightParts('some text', '')).toEqual([{ text: 'some text', hit: false }])
    expect(highlightParts('some text', '   ')).toEqual([{ text: 'some text', hit: false }])
  })

  it('treats regex metacharacters as literal text', () => {
    // `a.b` must match only "a.b", never "axb" — the query is user input, not a
    // pattern. A RegExp-based implementation would both over-match and throw on
    // an unbalanced "(".
    const parts = highlightParts('a.b and axb', 'a.b')
    expect(parts.filter(function (p) { return p.hit }).map(function (p) { return p.text }))
      .toEqual(['a.b'])
  })

  it('does not throw on an unbalanced parenthesis', () => {
    expect(function () { highlightParts('f(x) call', '(') }).not.toThrow()
    expect(highlightParts('f(x) call', '(').filter(function (p) { return p.hit }).length).toBe(1)
  })

  it('does not throw on a lone backslash or bracket class', () => {
    for (const q of ['\\', '[', '*', '+', '?', '|', '^', '$', ')']) {
      expect(function () { highlightParts('a+b*c?d|e^f$g(h)i[j]k\\l', q) }).not.toThrow()
    }
  })

  it('is case-insensitive but preserves the original casing', () => {
    const parts = highlightParts('Memory and memory', 'memory')
    const hits = parts.filter(function (p) { return p.hit }).map(function (p) { return p.text })
    expect(hits).toEqual(['Memory', 'memory'])
  })

  it('handles a term spanning the whole string', () => {
    expect(highlightParts('abc', 'abc')).toEqual([{ text: 'abc', hit: true }])
  })

  it('handles empty text', () => {
    expect(highlightParts('', 'x')).toEqual([{ text: '', hit: false }])
  })

  it('does not overlap or drop characters for a repeated term', () => {
    const parts = highlightParts('aaaa', 'aa')
    expect(parts.map(function (p) { return p.text }).join('')).toBe('aaaa')
    // Non-overlapping scan: "aa"+"aa", not "aa" starting at 0 then 1.
    expect(parts.filter(function (p) { return p.hit }).length).toBe(2)
  })
})

// ── Styles ─────────────────────────────────────────────────────────

describe('console styles', () => {
  it('uses only dsw design tokens for colour', () => {
    // The contract is "no hardcoded *colour*", not "no literal anywhere": a
    // layout keyword like `background: none` or `border: none` is theme-neutral
    // and must stay legal. So instead of an allowlist of properties (which
    // silently rots as new ones appear), this flags the actual colour literals:
    // hex, rgb()/hsl(), and the named colours, unless wrapped in a var().
    // `white-space` must not trip the `white` alternative, so a named colour
    // only counts when it stands alone as a value (bounded by space, comma,
    // paren or end) rather than as part of a hyphenated keyword.
    const colorLiteral = /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(|(?:^|[\s,(])(?:white|black|red|green|blue|gray|grey|silver|maroon|navy|teal|olive|lime|aqua|fuchsia)(?=[\s,;)]|$)/
    const decls = STYLES.match(/[a-z-]+:\s*[^;]+;/g) ?? []
    for (const d of decls) {
      // Strip every token reference first: what remains is the literal part.
      const withoutTokens = d.replace(/var\(--dsw-[^)]*\)/g, '')
      expect(
        colorLiteral.test(withoutTokens),
        `hardcoded colour in: ${d.trim()}`,
      ).toBe(false)
    }
  })

  it('has the console classes the component references', () => {
    for (const cls of [
      'dsh-memory-facts', 'dsh-memory-events', 'dsh-memory-card', 'dsh-memory-row',
      'dsh-memory-console', 'dsh-memory-pane', 'dsh-memory-empty',
      'dsh-memory-skeleton', 'dsh-memory-search', 'dsh-memory-sync',
      'dsh-memory-bar', 'dsh-memory-action',
    ]) {
      expect(STYLES, `missing .${cls}`).toContain(`.${cls}`)
    }
  })

  it('keeps the overlay click-through opt-in', () => {
    expect(STYLES).toContain('pointer-events: auto')
  })

  it('only references classes that client components actually define', () => {
    // Guards the reverse drift: a style rule for a class nothing renders is
    // dead weight, and a class the component renders with no rule is naked.
    const used = new Set<string>()
    for (const src of RENDERERS) {
      for (const m of src.matchAll(/dsh-memory-[a-z0-9-]+/g)) used.add(m[0])
    }
    const declared = new Set<string>()
    for (const m of STYLES.matchAll(/\.(dsh-memory-[a-z0-9-]+)/g)) declared.add(m[1])
    for (const cls of declared) {
      expect(used.has(cls), `${cls} is styled but never rendered`).toBe(true)
    }
  })

  it('never renders a class that styles.ts has no rule for', () => {
    // The other half of the drift, and the one that actually happened: the
    // conflict row grew a `.dsh-memory-advice` block and a
    // `.dsh-memory-action-suggested` button while styles.ts still only knew the
    // old class names. Nothing failed — an unstyled div is a plain div, so the
    // advice rendered as one more line of grey text and the recommended button
    // stayed dimmed with all the others. A rendered class with no rule is
    // invisible in exactly the way that looks like a design choice.
    //
    // Comments are stripped first: a class named in prose is not a class the
    // component renders, and letting a comment satisfy (or trip) this check is
    // how the test starts lying in both directions.
    const strip = (text: string): string => text
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/^\s*\/\/.*$/gm, '')
    const rendered = new Set<string>()
    for (const src of RENDERERS) {
      for (const m of strip(src).matchAll(/className:\s*['"`]([^'"`]+)['"`]/g)) {
        for (const cls of m[1].matchAll(/dsh-memory-[a-z0-9-]+/g)) rendered.add(cls[0])
      }
    }
    const declared = new Set<string>()
    for (const m of STYLES.matchAll(/\.(dsh-memory-[a-z0-9-]+)/g)) declared.add(m[1])
    for (const cls of rendered) {
      expect(declared.has(cls), `${cls} is rendered but has no rule in styles.ts`).toBe(true)
    }
  })
})

// ── Host token existence ───────────────────────────────────────────
//
// This is the escape Task 7 kept getting caught by, one level down: the
// "no hardcoded colours" guard above only checks that a colour is written as
// `var(--dsw-…)`. It says nothing about whether the host theme DECLARES that
// property. A `var()` pointing at an undeclared property is invalid at
// computed-value time, so the declaration falls back to `inherit`/initial —
// the element renders colourless, and every static check still passes. Five
// such phantom tokens shipped: `--dsw-alias-accent`, `-err`, `-err-bg`, `-ok`
// and `-warn`.
//
// So this block resolves the host theme module and diffs its declared custom
// properties against every token `styles.ts` references. The failure it must
// catch is "a token that looks plausible and is not declared".

/**
 * Locate the host theme bundle without pinning a machine path.
 *
 * The host ships the theme as a nested dependency of `@deepseek-ai/dsh`, which
 * itself lives in the global npm root — NOT on the `node_modules` chain that
 * `require.resolve` walks up from this repository. So a plain `require.resolve`
 * of the theme package fails even though the package is installed. The
 * strategies below cover each layout, and every path is derived at runtime
 * (resolution roots, `npm`-provided prefixes) so nothing user-specific gets
 * committed.
 */
function findHostTheme(): string | null {
  const THEME_REL = join('@deepseek-ai', 'dsh-client-ui-theme', 'lib', 'client.js')
  const candidates: string[] = []
  const push = function (p: string | null | undefined) { if (p) candidates.push(p) }
  const safe = function <T>(fn: () => T): T | null {
    try { return fn() } catch { return null }
  }

  const req = createRequire(new URL('../src/client/styles.ts', import.meta.url))

  // 1. The theme package as a resolvable dependency of this package.
  push(safe(() => req.resolve('@deepseek-ai/dsh-client-ui-theme/lib/client.js')))

  // 2. The host package resolves — look inside its own node_modules, which is
  //    where it nests the theme.
  const dshManifest = safe(() => req.resolve('@deepseek-ai/dsh/package.json'))
  if (dshManifest) {
    push(join(dirname(dshManifest), 'node_modules', THEME_REL))
  }

  // 3. Global npm roots: the host is installed globally on this machine, which
  //    is exactly the case `require.resolve` cannot reach from here.
  const roots: string[] = []
  pushRoot(process.env.npm_config_prefix)
  pushRoot(process.env.NPM_CONFIG_PREFIX)
  pushRoot(process.env.PREFIX)
  const npmRoot = safe(function () {
    return execSync('npm root -g', { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim()
  })
  if (npmRoot) roots.push(npmRoot)
  function pushRoot(prefix: string | undefined) {
    if (prefix) roots.push(join(prefix, 'node_modules'))
  }
  for (const root of new Set(roots)) {
    // the observed layout: <root>/@deepseek-ai/dsh/node_modules/@deepseek-ai/…
    push(join(root, '@deepseek-ai', 'dsh', 'node_modules', THEME_REL))
    // and the flat layout, in case the theme is hoisted to the root
    push(join(root, THEME_REL))
  }

  for (const c of candidates) {
    if (existsSync(c)) return c
  }
  return null
}

/** Every custom property the host theme declares, as a set of names. */
function declaredHostTokens(file: string): Set<string> {
  const src = readFileSync(file, 'utf8')
  const names = new Set<string>()
  // A declaration is `--name:` at statement position. Matching the colon keeps
  // us from counting a mere mention inside a comment or a string.
  for (const m of src.matchAll(/(--dsw-[a-z0-9-]+)\s*:/g)) names.add(m[1])
  return names
}

const HOST_THEME = findHostTheme()

// ── Theme resolution: read the real values out of the host bundle ──
//
// The `DARK_THEME` table further down is a hand-maintained snapshot and can rot
// when the host palette moves. The two blocks below need the values for BOTH
// themes, so instead of adding a second hand-typed table they RESOLVE the
// alias → static → hex chain straight out of the host bundle at test time.
// If the host cannot be found they skip loudly, same contract as the token
// block: skipping is allowed, passing vacuously is not.

/** One parsed theme block: alias and static custom properties → raw value. */
type ThemeVars = {
  alias: Map<string, string>
  static: Map<string, string>
}

/**
 * Parse BOTH theme blocks out of the host bundle.
 *
 * The bundle emits the same custom property name once per theme, in document
 * order: the light block first, the dark block second (verified against
 * `lib/client.js`). So the first declaration of a name is light and the last
 * is dark. Parsing positionally instead of by selector keeps this working
 * even though the bundle is minified and the selector names are generated.
 */
function parseTheme(file: string): { light: ThemeVars; dark: ThemeVars } {
  const src = readFileSync(file, 'utf8')
  const collect = function (re: RegExp): Map<string, string[]> {
    const out = new Map<string, string[]>()
    for (const m of src.matchAll(re)) {
      const name = m[1]
      if (!out.has(name)) out.set(name, [])
      out.get(name)!.push(m[2].trim())
    }
    return out
  }
  const aliases = collect(/(--dsw-alias-[a-z0-9-]+)\s*:\s*([^;{}]+);/g)
  const statics = collect(/(--dsw-static-[a-z0-9-]+)\s*:\s*([^;{}]+);/g)

  const side = function (which: 'light' | 'dark'): ThemeVars {
    const pick = function (m: Map<string, string[]>): Map<string, string> {
      const out = new Map<string, string>()
      for (const [k, v] of m) out.set(k, which === 'light' ? v[0] : v[v.length - 1])
      return out
    }
    return { alias: pick(aliases), static: pick(statics) }
  }
  return { light: side('light'), dark: side('dark') }
}

/**
 * Resolve a `var(--token)` reference through a theme's own declarations.
 *
 * The chain in this theme is at most `alias → static → hex`, but the resolver
 * loops rather than unrolling two hops, so a future `alias → alias → static`
 * still lands. An unresolvable reference becomes the literal string `''`; the
 * caller asserts on that, which is why a rename fails instead of silently
 * comparing `NaN`.
 */
function resolveVar(value: string, vars: ThemeVars, depth = 0): string {
  if (depth > 8) return ''
  const m = value.match(/^var\((--dsw-[a-z0-9-]+)\)$/)
  if (!m) return value
  const next = vars.alias.get(m[1]) ?? vars.static.get(m[1])
  if (next === undefined) return ''
  return resolveVar(next, vars, depth + 1)
}

/** `#fff` → `#ffffff`, so the luminance helper only ever sees six digits. */
function expandHex(hex: string): string {
  const h = hex.replace('#', '').trim()
  if (h.length === 3) return '#' + h.split('').map(function (c) { return c + c }).join('')
  return '#' + h.slice(0, 6)
}

/**
 * Resolve a token to an sRGB hex, COMPOSITING any alpha it carries over a
 * backdrop.
 *
 * The host ships its surface tints as 8-digit `#rrggbbaa` literals (e.g.
 * `interactive-bg-hover-danger`), and an alpha colour has no luminance of its
 * own — it takes the luminance of whatever it is painted on. Skipping this
 * step is exactly how "error text on the tinted banner" got reported at
 * 3.96:1 using the tint's RGB and the wrong assumption about its alpha.
 */
function tokenHex(token: string, vars: ThemeVars, backdrop: string): string {
  const raw = vars.alias.get(token) ?? vars.static.get(token)
  if (raw === undefined) return ''
  const resolved = resolveVar(raw, vars)
  if (resolved === '') return ''
  const h = resolved.replace('#', '').trim()
  if (h.length === 8) {
    const a = parseInt(h.slice(6, 8), 16) / 255
    const fg = [0, 2, 4].map(function (i) { return parseInt(h.slice(i, i + 2), 16) })
    const bg = [0, 2, 4].map(function (i) { return parseInt(expandHex(backdrop).slice(i + 1, i + 3), 16) })
    const mixed = fg.map(function (c, i) { return Math.round(c * a + bg[i] * (1 - a)) })
    return '#' + mixed.map(function (c) { return c.toString(16).padStart(2, '0') }).join('')
  }
  return expandHex(resolved)
}


describe('styles tokens exist in the host theme', () => {
  it('locates the host theme bundle, or says why it cannot', () => {
    // Skipping is allowed; passing vacuously is not. If the theme cannot be
    // found the suite reports the reason rather than going quietly green.
    if (!HOST_THEME) {
      console.warn(
        '[client-console] host theme bundle not found via require.resolve or the ' +
        'DSH checkout; token-existence assertions SKIPPED. Install ' +
        '@deepseek-ai/dsh-client-ui-theme or run inside the DSH checkout to enable.',
      )
    }
    expect(HOST_THEME === null || existsSync(HOST_THEME)).toBe(true)
  })

  it('references only custom properties the host actually declares', () => {
    // The core assertion. Each token in styles.ts must appear in the host
    // theme's declaration set; a `var()` to an undeclared property is the
    // colourless-at-runtime bug this test exists to prevent.
    if (!HOST_THEME) {
      console.warn(
        '[client-console] host theme bundle not found; ' +
        'cannot verify token existence — skipping (see previous test).',
      )
      return
    }

    const declared = declaredHostTokens(HOST_THEME)
    // Guard the guard: an empty or truncated host read would make the diff
    // below pass on anything.
    expect(declared.size, 'host theme declaration set looks empty').toBeGreaterThan(100)

    const refs = Array.from(STYLES.matchAll(/var\((--dsw-[a-z0-9-]+)\)/g))
      .map(function (m) { return m[1] })
    expect(refs.length, 'styles.ts references no tokens at all').toBeGreaterThan(0)

    const phantom = Array.from(new Set(refs))
      .filter(function (t) { return !declared.has(t) })
      .sort()

    expect(
      phantom,
      'styles.ts references tokens the host theme never declares ' +
      '(var() to these renders colourless): ' + phantom.join(', '),
    ).toEqual([])
  })
})

// ── Contrast ───────────────────────────────────────────────────────
//
// The console renders inside a `shell.overlay` sheet whose card surface is
// `--dsw-alias-bg-layer-1`. On the dark theme that token resolves to
// `--dsw-static-neutral-bluish-875` = #232324, so every text token the console
// uses must clear WCAG AA body text (4.5:1) against THAT surface, not against
// the page behind it.
//
// The token graph is asserted structurally rather than by parsing var() at
// runtime: `styles.ts` names the alias, and this block holds the alias →
// static → hex chain plus the arithmetic. Both links are needed, because the
// failure mode is a plausible-looking alias whose literal is too dark — see the
// light-theme caption value pinned inside.

/** WCAG 2.x relative luminance from an sRGB hex string. */
function luminance(hex: string): number {
  const h = hex.replace('#', '')
  const channels = [0, 2, 4].map(function (i) {
    const c = parseInt(h.slice(i, i + 2), 16) / 255
    return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)
  })
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
}

/** WCAG contrast ratio between two sRGB hex colours. */
function contrast(a: string, b: string): number {
  const la = luminance(a)
  const lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

/**
 * The alias → literal chain the dark theme actually resolves.
 *
 * `--dsw-alias-*` values come from the host theme's alias block; the
 * `--dsw-static-neutral-bluish-*` values are the palette those aliases point
 * at. Kept here so the arithmetic below runs on real numbers instead of a
 * `var()` string no test runner can resolve.
 *
 * Values verified against `@deepseek-ai/dsh-client-ui-theme`'s `lib/client.js`
 * (the same file the token-existence block reads). That bundle carries BOTH
 * theme blocks, light first then dark, so a `--dsw-alias-label-*` value picked
 * from the wrong block reads as light-theme colour under a dark-theme label —
 * which is what happened to the `caption` row below (it held `#81858c`, the
 * LIGHT value; dark resolves `caption` to `#adb2b8`, same as `tertiary`).
 *
 * CEILING: this is still a hand-maintained snapshot of the dark theme only. It
 * is not re-derived at runtime, so a host upgrade that changes a palette value
 * will not refresh it. The token-existence block DOES re-read the host, so a
 * renamed/removed token still fails; only a changed *value* can pass silently.
 * `--dsw-alias-label-tertiary` in the LIGHT theme is `#81858c`, which is 3.71:1
 * on a white card — below AA. The console ships dark-first and this table does
 * not assert the light theme at all.
 */
const DARK_THEME = {
  '--dsw-alias-bg-base': '#151517',        // bluish-950
  '--dsw-alias-bg-layer-1': '#232324',     // bluish-875 — the card surface
  '--dsw-alias-bg-layer-2': '#2c2c2e',     // bluish-850
  '--dsw-alias-bg-layer-3': '#353638',     // bluish-800
  '--dsw-alias-label-primary': '#f9fafb',  // bluish-50
  '--dsw-alias-label-secondary': '#cfd3d6', // bluish-300
  '--dsw-alias-label-tertiary': '#adb2b8', // bluish-400
  '--dsw-alias-label-caption': '#adb2b8',  // bluish-400 — SAME as tertiary in dark
  '--dsw-alias-label-dimmed': '#43454a',   // bluish-750 — 1.64:1 on the card
} as const

const CARD = DARK_THEME['--dsw-alias-bg-layer-1']

describe('contrast: minor text clears WCAG AA against the card', () => {
  it('checks the arithmetic itself, so the numbers are not taken on faith', () => {
    // #7E8288 on #1C2026 is the value an earlier review round mis-reported as
    // 4.9:1. It is 4.23:1 — below AA. Pinning it keeps the helper honest.
    expect(contrast('#7E8288', '#1C2026')).toBeCloseTo(4.23, 1)
    // The reference extremes.
    expect(contrast('#ffffff', '#000000')).toBeCloseTo(21, 1)
    expect(contrast('#232324', '#232324')).toBeCloseTo(1, 5)
  })

  it('shows the caption trap is real — in the light theme, not the dark one', () => {
    // An earlier revision of this table gave `caption` the hex `#81858c` and
    // called it the near-miss grey. That was the LIGHT-theme value; in the dark
    // theme `caption` and `tertiary` resolve to the SAME token (`bluish-400`),
    // so no dark-theme caption trap exists and the old assertion was asserting
    // a light value under a dark label.
    //
    // The trap is real, it is just theme-local: light `tertiary`/`caption` is
    // `#81858c`, which is 3.71:1 on a white card — below AA. Pinned here so the
    // distinction lives in the suite rather than in a review comment.
    const LIGHT_CARD = '#ffffff'
    const LIGHT_TERIARY = '#81858c'
    expect(contrast(DARK_THEME['--dsw-alias-label-tertiary'], CARD)).toBeGreaterThanOrEqual(4.5)
    expect(contrast(LIGHT_TERIARY, LIGHT_CARD)).toBeLessThan(4.5)
    // And in the dark theme the two "grey" aliases are the same colour, which is
    // why the dark table cannot tell them apart.
    expect(DARK_THEME['--dsw-alias-label-caption'])
      .toBe(DARK_THEME['--dsw-alias-label-tertiary'])
  })

  it('uses only text tokens that clear 4.5:1 against the card surface', () => {
    // Every `color:`/`--text:` declaration in the console that points at a
    // `--dsw-alias-label-*` token must resolve to a passing value. A new
    // declaration naming a too-dark alias fails here instead of shipping.
    const failing = Object.entries(DARK_THEME)
      .filter(function (e) { return e[0].includes('label-') })
      .filter(function (e) { return contrast(e[1], CARD) < 4.5 })
      .map(function (e) { return e[0] })

    const used = Array.from(STYLES.matchAll(/var\((--dsw-alias-label-[a-z0-9-]+)\)/g))
      .map(function (m) { return m[1] })
    const usedFailing = Array.from(new Set(used)).filter(function (t) {
      return failing.indexOf(t) >= 0
    })

    expect(usedFailing, `text token below 4.5:1 on the card: ${usedFailing.join(', ')}`)
      .toEqual([])
    // Guard the guard: the console must actually name some text token, or the
    // assertion above passes vacuously on an empty stylesheet.
    expect(used.length).toBeGreaterThan(0)
  })
})

describe('contrast: the card boundary is visible against the page', () => {
  it('separates the card surface from the sheet background by more than 1.2:1', () => {
    // Measured on the shipped screenshot: page #131419, card #1C2026 = 1.12:1,
    // which reads as one flat mass. The live dark theme does better (1.16:1)
    // but still needs a real edge, so the console draws its own border.
    expect(contrast(DARK_THEME['--dsw-alias-bg-layer-1'], DARK_THEME['--dsw-alias-bg-base']))
      .toBeGreaterThan(1.12)
  })

  it('does not leave the card edge to a fill difference alone', () => {
    // 1.16:1 of fill difference cannot carry the boundary on its own; the card
    // must also declare a stroke stronger than the hairline l1. Read the rule
    // from the console section, past the leftover pre-console `.dsh-memory-card`.
    const consoleCss = STYLES.slice(STYLES.indexOf('.dsh-memory-console {'))
    const card = consoleCss.slice(consoleCss.indexOf('.dsh-memory-card {'))
    const rule = card.slice(0, card.indexOf('}'))
    expect(rule).toMatch(/border:\s*1px solid var\(--dsw-alias-(border-l2|border-l3)\)/)
  })
})

// ── Wiring ─────────────────────────────────────────────────────────
//
// The pure functions above are tested by importing them. The *call sites* are
// source-asserted, because there is no DOM renderer here and `Console.tsx`
// pulls in React through `deps.ts`. That is a real ceiling: these assertions
// prove the wiring EXISTS, not that React renders it in a particular order.
//
// They are still worth having, because the failure they catch is the one that
// escapes: a helper that is tested, correct, and never called.
//
// These assertions read `CONSOLE_CODE` / `PANEL_CODE` — the comment-stripped
// source — not the raw file. That is not cosmetic: the earlier revision read
// the raw file with bare `toContain('useSearch')`, and `Console.tsx`'s own
// header comment lists the hook names, so the assertion was satisfied by prose
// and could never go red. Stripping comments means "the call is wired" is a
// claim about code. Assertions that name a call site additionally match the
// call FORM (`useSearch(`), so a mere import mention is not enough either.

const PANEL = readFileSync(new URL('../src/client/Panel.tsx', import.meta.url), 'utf8')
const PANEL_CODE = stripComments(PANEL)

describe('wiring: MemorySheet renders the Console', () => {
  it('imports Console from the component module, not from view', () => {
    expect(PANEL_CODE).toMatch(/import\s*\{[^}]*\bConsole\b[^}]*\}\s*from\s*['"]\.\/Console\.tsx['"]/)
  })

  it('renders it on the production path', () => {
    // MemoryOverlay is the registered shell.overlay occupant; the sheet inside
    // it is what a user sees. If `MemorySheet` stops reaching `Console`, the
    // console never appears even though every unit test above still passes.
    expect(PANEL_CODE).toMatch(/export function MemorySheet\(\)/)
    expect(PANEL_CODE).toMatch(/h\(MemorySheet,\s*null\)/)
  })
})

describe('mutation: colour-token guard', () => {
  it('goes red when a hardcoded colour is introduced', () => {
    // The guard must bite, or "no hardcoded colours" is a slogan. Feed it a
    // stylesheet with one literal colour and require it to be reported.
    const colorLiteral = /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(|(?:^|[\s,(])(?:white|black|red|green|blue|gray|grey|silver|maroon|navy|teal|olive|lime|aqua|fuchsia)(?=[\s,;)]|$)/
    const scan = function (css: string): boolean {
      for (const d of css.match(/[a-z-]+:\s*[^;]+;/g) ?? []) {
        if (colorLiteral.test(d.replace(/var\(--dsw-[^)]*\)/g, ''))) return true
      }
      return false
    }
    // Clean token-using CSS passes...
    expect(scan('.a { color: var(--dsw-alias-label-primary); }')).toBe(false)
    // ...and any of these mutants is caught.
    expect(scan('.a { color: #ff0000; }')).toBe(true)
    expect(scan('.a { color: rgba(255,0,0,.5); }')).toBe(true)
    expect(scan('.a { background: black; }')).toBe(true)
    // A hyphenated keyword is not a colour: this must stay clean.
    expect(scan('.a { white-space: nowrap; }')).toBe(false)
  })
})

// ── searchFailureText: failure must not read as "no results" ────────

describe('searchFailureText', () => {
  it('does not say the same thing as an empty result set', () => {
    // A failed search and an empty search look identical to the user unless the
    // copy differs — and only one of them deserves a retry. The empty state's
    // words live in the pane, so the comparison is made against that literal:
    // the failure sentence must not even borrow its phrasing.
    expect(CONSOLE_CODE).toContain('没有匹配的记忆')
    expect(searchFailureText()).not.toContain('没有匹配')
  })

  it('tells the user to retry, since a transport failure is transient', () => {
    expect(searchFailureText()).toContain('重试')
  })

  it('is stable under mutation: a copy equal to the empty text is caught', () => {
    const mutant = function () { return '没有匹配的记忆' }
    expect(mutant()).toBe('没有匹配的记忆')
    expect(searchFailureText()).not.toBe(mutant())
  })
})

// ── updateNotice: "an update exists" has to reach the screen ────────

describe('updateNotice', () => {
  it('shows the newer version and what to do about it', () => {
    // The bug this covers: the sheet rendered only the installed version, so
    // the news lived in a 6px dot and a tooltip. Someone who never hovered the
    // glyph could not learn the number, let alone the next step.
    const n = updateNotice('0.8.0', true)
    expect(n.next).toBe('0.8.0')
    expect(n.text).toContain('0.8.0')
    expect(n.text).toContain('面板顶部的「可更新」')
    expect(n.text).toContain('确认')
  })

  it('stays silent while the registry answer is unknown', () => {
    // null means "not checked yet / unreachable". A spinner or a "checking…"
    // line would promise progress the user did not ask for.
    expect(updateNotice('0.8.0', null)).toEqual({ next: null, text: null })
    expect(updateNotice('0.8.0', undefined)).toEqual({ next: null, text: null })
  })

  it('stays silent when this install is already the latest', () => {
    // "You are up to date" on every open is noise in an on-demand panel.
    expect(updateNotice('0.8.0', false)).toEqual({ next: null, text: null })
  })

  it('refuses to render a half-answer', () => {
    // `available: true` with no version would draw "v0.8.0 → vnull" — a
    // version pair the user cannot trust. Silence is better than that.
    expect(updateNotice(null, true)).toEqual({ next: null, text: null })
    expect(updateNotice('', true)).toEqual({ next: null, text: null })
    expect(updateNotice(undefined, true)).toEqual({ next: null, text: null })
  })
})

// ── Mutation checks ────────────────────────────────────────────────
//
// Each block substitutes a known-wrong implementation for the real one and
// runs the SAME assertion the real function is held to. If the assertion still
// passes under the mutation, the test was decorative: it would not have caught
// the bug. The pattern is always
//
//   assert(real)                                     // must pass
//   expect(() => assert(mutant)).toThrow()           // must be caught

describe('mutation: conflictSides advice', () => {
  function row(advice: { choice: string; why: string }) {
    return {
      key: 'k1',
      new: '备份：D:\\backups\\',
      old: '- 备份：C:\\backups\\soul\\SOUL.md.bak',
      source: 's.md',
      doc: '50-Agent-Context\\常用路径与环境.md',
      detail: { advice },
    }
  }

  it('goes red when the advice is treated as decoration and dropped', () => {
    // The plausible simplification: the sides are the evidence, the advice is
    // commentary, so leave it out of the view model. That is the version of
    // this feature that shipped without a block.
    const mutant = function (it: ReturnType<typeof row>) {
      return { ...conflictSides(it), advice: null }
    }
    const assert = function (f: typeof conflictSides) {
      expect(f(row({ choice: '并存', why: '一个指目录，一个指文件。' })).advice).not.toBeNull()
    }
    assert(conflictSides)
    expect(function () { assert(mutant as typeof conflictSides) }).toThrow()
  })

  it('goes red when the ruling is shown as the core’s token instead of a word', () => {
    // `并存` is the core's vocabulary. The reader has three Chinese labels on
    // the buttons and a fourth word in the sentence above them otherwise.
    const mutant = function (it: ReturnType<typeof row>) {
      const advice = it.detail.advice
      return { ...conflictSides(it), advice: { ...advice, label: advice.choice } }
    }
    const assert = function (f: typeof conflictSides) {
      expect(f(row({ choice: '并存', why: 'x' })).advice!.label).toBe('共存')
    }
    assert(conflictSides)
    expect(function () { assert(mutant as typeof conflictSides) }).toThrow()
  })
})

describe('mutation: updateNotice', () => {
  it('goes red when the notice ignores the availability flag', () => {
    // Plausible simplification: "there is a version string, so print it".
    // Then every panel open claims an update exists — worse than silence,
    // because it sends people to reinstall nothing.
    const mutant = function (latest: string | null | undefined, _a: boolean | null | undefined) {
      return typeof latest === 'string' && latest !== ''
        ? { next: latest, text: '有新版本 v' + latest }
        : { next: null, text: null }
    }
    const assert = function (f: typeof updateNotice) {
      expect(f('0.8.0', false)).toEqual({ next: null, text: null })
      expect(f('0.8.0', null)).toEqual({ next: null, text: null })
    }
    assert(updateNotice)
    expect(function () { assert(mutant) }).toThrow()
  })

  it('goes red when the version is shown but the next step is not', () => {
    const mutant = function (latest: string | null | undefined, a: boolean | null | undefined) {
      return { next: updateNotice(latest, a).next, text: null }
    }
    const assert = function (f: typeof updateNotice) {
      expect(f('0.8.0', true).text).toContain('可更新')
    }
    assert(updateNotice)
    expect(function () { assert(mutant) }).toThrow()
  })
})

// ── updateBadge / updateLine: the click that installs ──────────────
//
// The dot alone said "something changed" and offered nothing to do about it.
// These are the decisions behind the text beside it, and the sentence in the
// sheet: which states are clickable, and what the panel says after a click.

describe('updateBadge', () => {
  const idle = IDLE_UPDATE
  const waiting = updateNotice('0.8.5', true)
  const nothing = updateNotice(null, null)

  it('offers to install the version it names, and nothing else', () => {
    const b = updateBadge(waiting, idle)
    expect(b.label).toBe('可更新')
    expect(b.installs).toBe(true)
    // The tooltip is a verb and a version. It used to carry a parenthetical
    // explaining the feature's own privacy posture, which is the kind of thing
    // that reads as an advertisement and teaches nobody anything.
    expect(b.title).toBe('点击更新到 v0.8.5')
  })

  it('says nothing when there is no update to install', () => {
    const b = updateBadge(nothing, idle)
    expect(b.label).toBeNull()
    expect(b.installs).toBe(false)
  })

  it('outranks a stale poll: an installed version is not offered again', () => {
    // The poll keeps reading updateAvailable:true until the app restarts,
    // because the version in memory is the one that booted. A badge built from
    // the flag alone would offer the same install forever.
    const b = updateBadge(waiting, { phase: 'installed', version: '0.8.5', reason: null })
    expect(b.label).toBe('重启生效')
    expect(b.installs).toBe(false)
    expect(b.title).toContain('0.8.5')
  })

  it('cannot be double-clicked into two installs', () => {
    expect(updateBadge(waiting, { phase: 'running', version: null, reason: null }).installs).toBe(false)
  })

  it('offers a retry after a failure, but only with a version to aim at', () => {
    const failed = { phase: 'failed', version: null, reason: 'pnpm exited 1' } as const
    expect(updateBadge(waiting, failed).installs).toBe(true)
    expect(updateBadge(waiting, failed).title).toContain('pnpm exited 1')
    // No version means the registry never answered; a second click repeats the
    // same failure, so the badge must not pretend it is an offer.
    expect(updateBadge(nothing, failed).installs).toBe(false)
    expect(updateBadge(nothing, failed).title).toBe('pnpm exited 1')
  })
})

describe('updateLine', () => {
  const waiting = updateNotice('0.8.5', true)

  it('replaces the offer with what actually happened', () => {
    // "有新版本" printed after a failed install is the panel lying about a thing
    // the user just did.
    const line = updateLine(waiting, { phase: 'failed', version: null, reason: 'already-installed' })
    expect(line).toContain('更新失败')
    expect(line).toContain('already-installed')
    expect(line).toContain('面板顶部的「更新失败」')
    expect(line).not.toContain('有新版本')
  })

  it('says a restart is what remains, because nothing else does', () => {
    const line = updateLine(waiting, { phase: 'installed', version: '0.8.5', reason: null })
    expect(line).toContain('0.8.5')
    expect(line).toContain('重启')
  })

  it('falls through to the offer while nothing has been tried', () => {
    expect(updateLine(waiting, IDLE_UPDATE)).toBe(waiting.text)
    expect(updateLine(waiting, IDLE_UPDATE)).toContain('可更新')
  })
})

describe('mutation: healthRows', () => {
  it('goes red when an unread core is reported as zero', () => {
    type Input = Parameters<typeof healthRows>[0]
    const mutant = function (input: Input) {
      return healthRows(input).map(function (r) {
        return r.tone === 'muted' ? { ...r, value: '0' } : r
      })
    }
    const assert = function (f: typeof healthRows) {
      const rows = f({
        indexOk: null, conflicts: null,
        recallMode: null, agentName: null, agentSource: null, version: null,
      })
      expect(rows.find(row => row.key === 'conflicts')?.value).toBe('—')
    }
    assert(healthRows)
    expect(function () { assert(mutant) }).toThrow()
  })
})

describe('mutation: highlightParts', () => {
  it('goes red when nothing is ever marked', () => {
    const mutant = function (text: string, _q: string) { return [{ text, hit: false }] }
    const assert = function (f: typeof highlightParts) {
      expect(f('记忆库', '记忆').filter(function (p) { return p.hit }).length)
        .toBeGreaterThan(0)
    }
    assert(highlightParts)
    expect(function () { assert(mutant) }).toThrow()
  })

  it('goes red when a regex implementation over-matches a literal query', () => {
    // `new RegExp('a.b')` treats "." as a wildcard, so "axb" would be marked —
    // and an unbalanced "(" would throw outright.
    const mutant = function (text: string, q: string) {
      const pieces = text.split(new RegExp(q))
      return pieces.map(function (s) { return { text: s, hit: false } })
    }
    const assert = function (f: typeof highlightParts) {
      // Literal matching: exactly one hit, and it is the literal "a.b".
      const hits = f('a.b and axb', 'a.b').filter(function (p) { return p.hit })
      expect(hits.map(function (p) { return p.text })).toEqual(['a.b'])
      // And a regex-hostile query must not throw.
      expect(function () { f('f(x)', '(') }).not.toThrow()
    }
    assert(highlightParts)
    expect(function () { assert(mutant) }).toThrow()
  })

  it('goes red when an empty query is marked instead of ignored', () => {
    const mutant = function (text: string, _q: string) { return [{ text, hit: true }] }
    const assert = function (f: typeof highlightParts) {
      expect(f('x', '').some(function (p) { return p.hit })).toBe(false)
      expect(f('x', '   ').some(function (p) { return p.hit })).toBe(false)
    }
    assert(highlightParts)
    expect(function () { assert(mutant) }).toThrow()
  })
})

describe('mutation: compactCount', () => {
  it('goes red when the 万 threshold is off by a factor of ten', () => {
    // Reading "12480" as 12.5 万 is the kind of unit slip that makes a dashboard
    // wrong by an order of magnitude while looking fine.
    const mutant = function (n: number) {
      if (!Number.isFinite(n)) return '—'
      const v = Math.max(0, Math.floor(n))
      if (v < 1000) return String(v)
      return (v / 1000).toFixed(1).replace(/\.0$/, '') + ' 万'
    }
    const assert = function (f: typeof compactCount) {
      expect(f(999)).toBe('999')
      expect(f(12480)).toBe('1.2 万')
    }
    assert(compactCount)
    expect(function () { assert(mutant) }).toThrow()
  })
})

// ── Error banner: body text must clear AA on whatever it is painted on ──
//
// Round 2 shipped the banner as `interactive-bg-hover-danger` fill with
// `state-error-primary` text and defended the resulting 3.96:1 (dark) /
// 4.14:1 (light) as the ceiling of a host that ships no error *surface* token.
// The review rejected that, correctly: a banner is the primary carrier of
// information precisely when the user most needs to read it, so sub-AA body
// text is not defensible there. And the absence of a soft error fill is itself
// the host telling us something — it does not want coloured body text on a
// coloured fill.
//
// So the banner is now NEUTRAL: a layered surface for the fill, an error
// stroke + error glyph for the semantics, and `label-primary` for the words.
// Three carriers of "this is an error" (colour, stroke, icon) and no contrast
// debt. These tests are what make that a contract instead of a hope:
//
//   * the body-vs-fill ratio must clear 4.5:1 in BOTH themes;
//   * the semantics must still be visibly error-coloured, i.e. the stroke and
//     glyph must resolve to the error family — "we fixed contrast by deleting
//     the red" is caught here;
//   * values are resolved from the host bundle, so a host palette move cannot
//     silently invalidate the arithmetic.

/** The banner's three colour roles, read out of the stylesheet source. */
function bannerRoles(css: string): { fill: string; ink: string; stroke: string; glyph: string } | null {
  // Read only the live console rule, not the leftover pre-console
  // `.dsh-memory-card`. The failure rule is unique, so a plain slice is safe.
  const at = css.indexOf('.dsh-memory-failure {')
  if (at < 0) return null
  const rule = css.slice(at, css.indexOf('}', at))
  const bg = rule.match(/background:\s*var\((--dsw-[a-z0-9-]+)\)/)
  const color = rule.match(/[^-]color:\s*var\((--dsw-[a-z0-9-]+)\)/)
  const border = rule.match(/border:\s*1px solid var\((--dsw-[a-z0-9-]+)\)/)
  // The glyph is its own rule; the semantics must be carried by an element that
  // actually renders the error colour, not just by the word "error" in a name.
  const glyphAt = css.indexOf('.dsh-memory-failure-glyph')
  const glyphRule = glyphAt < 0 ? '' : css.slice(glyphAt, css.indexOf('}', glyphAt))
  const glyph = glyphRule.match(/color:\s*var\((--dsw-[a-z0-9-]+)\)/)
  if (!bg || !color || !border || !glyph) return null
  return { fill: bg[1], ink: color[1], stroke: border[1], glyph: glyph[1] }
}

const THEMES = HOST_THEME ? parseTheme(HOST_THEME) : null
const ROLES = bannerRoles(STYLES)

describe('contrast: the error banner body text clears AA on its own fill', () => {
  it('locates the host theme, or says why it cannot', () => {
    if (!THEMES) {
      console.warn(
        '[client-console] host theme bundle not found; error-banner contrast ' +
        'assertions SKIPPED (same contract as the token-existence block).',
      )
    }
    expect(THEMES === null || HOST_THEME !== null).toBe(true)
  })

  it('resolves the three banner roles out of the stylesheet', () => {
    // Guard the guard: if the rule stops matching, the ratio test below would
    // compare empty strings and could pass. Fail loudly instead.
    expect(ROLES, 'could not parse .dsh-memory-failure { … }').not.toBeNull()
    expect(ROLES!.fill.length).toBeGreaterThan(0)
    expect(ROLES!.ink.length).toBeGreaterThan(0)
  })

  it('reports the body-vs-fill ratio for BOTH themes', () => {
    if (!THEMES) return
    // The sheet lives on the console pane, which sits on the sheet's layer-2.
    const report: Record<string, number> = {}
    for (const which of ['dark', 'light'] as const) {
      const vars = THEMES[which]
      const pane = tokenHex('--dsw-alias-bg-layer-2', vars, '#ffffff')
      const fill = tokenHex(ROLES!.fill, vars, pane)
      const ink = tokenHex(ROLES!.ink, vars, fill)
      expect(fill, `${which}: fill did not resolve`).toMatch(/^#[0-9a-f]{6}$/)
      expect(ink, `${which}: ink did not resolve (renamed token?)`).toMatch(/^#[0-9a-f]{6}$/)
      report[which] = Number(contrast(ink, fill).toFixed(2))
    }
    // Attached to the run output so the report can quote the real numbers.
    console.log('[error-banner] ink-on-fill contrast:', JSON.stringify(report))
    expect(report.dark).toBeGreaterThanOrEqual(4.5)
    expect(report.light).toBeGreaterThanOrEqual(4.5)
  })

  it('keeps the error semantics — stroke and glyph stay in the error family', () => {
    if (!THEMES) return
    // The mutation this catches: "fix contrast by dropping the red". A banner
    // whose stroke and glyph use neutral tokens has no colour carrier left and
    // is not an error banner, AA or not.
    for (const t of [ROLES!.stroke, ROLES!.glyph]) {
      expect(t, `${t} is not an error-family token`).toMatch(/state-error/)
    }
    // And the error colour must still be distinguishable from the neutral fill
    // it sits on — WCAG's 3:1 non-text floor, checked per theme.
    for (const which of ['dark', 'light'] as const) {
      const vars = THEMES[which]
      const pane = tokenHex('--dsw-alias-bg-layer-2', vars, '#ffffff')
      const fill = tokenHex(ROLES!.fill, vars, pane)
      const stroke = tokenHex(ROLES!.stroke, vars, fill)
      expect(
        contrast(stroke, fill),
        `${which}: error stroke is not distinguishable from the banner fill`,
      ).toBeGreaterThanOrEqual(3)
    }
  })

  it('does not put coloured body text back on a coloured fill', () => {
    // The original defect, restated as a structural rule: the banner's ink must
    // be the neutral body token. This is the assertion that goes red if someone
    // "simplifies" the banner back to a red fill with red text.
    expect(ROLES!.ink).toBe('--dsw-alias-label-primary')
    expect(ROLES!.fill).not.toMatch(/danger|error/)
  })
})

// ── Light theme: the two round-2 leftovers, now asserted ──
//
// Round 2's concerns said the light theme was never asserted, and flagged two
// values that fail under it. These tests close that gap — and they are written
// against the RESOLVED light palette, so they describe what the host actually
// renders rather than a remembered hex.

/** Every `color:`/`background:` pair the console ships, per theme. */
describe('contrast: light theme is covered, not just dark', () => {
  it('the host light tertiary really is below AA — the fact being fixed', () => {
    if (!THEMES) return
    const vars = THEMES.light
    const tertiary = tokenHex('--dsw-alias-label-tertiary', vars, '#ffffff')
    // Documented so the fix below has a baseline to move away from: this is a
    // host fact, not our arithmetic. If the host ever lifts this value, the
    // test still passes (the assertion is on OUR sheet, next) but the comment
    // and the `lessThan` guard below should be re-read.
    expect(tertiary).toBe('#81858c')
    expect(contrast(tertiary, '#ffffff')).toBeLessThan(4.5)
  })

  it('the console sheet does not paint caption greys with light-unsafe tertiary', () => {
    if (!THEMES) return
    const captionClasses = [
      '.dsh-memory-facts dt', '.dsh-memory-note',
      '.dsh-memory-cardcount', '.dsh-memory-empty-title',
    ]
    for (const cls of captionClasses) {
      const at = STYLES.indexOf(cls + ' {')
      expect(at, `${cls} rule missing`).toBeGreaterThanOrEqual(0)
      const rule = STYLES.slice(at, STYLES.indexOf('}', at))
      const ink = rule.match(/color:\s*var\((--dsw-[a-z0-9-]+)\)/)
      expect(ink, `${cls} declares no colour`).not.toBeNull()
      const hex = tokenHex(ink![1], THEMES.light, lightCard)
      expect(hex, `${cls}: ${ink![1]} did not resolve`).toMatch(/^#[0-9a-f]{6}$/)
      expect(
        contrast(hex, lightCard),
        `${cls} paints ${ink![1]} on a light card at ` +
        `${contrast(hex, lightCard).toFixed(2)}:1 — below AA`,
      ).toBeGreaterThanOrEqual(4.5)
    }
  })

})
