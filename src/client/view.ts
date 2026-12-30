/**
 * dsh-unified-agent-memory — console display logic.
 *
 * The decisions the console makes about *what to show* live here,
 * apart from `Console.tsx`, for one concrete reason: the component imports
 * `../deps.ts` (React) and cannot be loaded by the Node test runner. Anything
 * left inside the component is only reachable by asserting on source strings,
 * and a string assertion cannot tell whether "unsupported" and "empty" render
 * the same sentence — which is exactly the bug this module exists to prevent.
 *
 * Nothing here touches React, the DOM, or the network.
 *
 * @module src/client/view
 */

import type { DoctorIssue, UpdateProgress } from './types.ts'

export type { UpdatePhase, UpdateProgress } from './types.ts'

/** One fragment of an annotated string. */
export interface Part {
  text: string
  hit: boolean
}

/**
 * The sentence shown when the search route itself failed.
 *
 * Distinct from "没有匹配的记忆": a broken request and a genuinely empty result
 * look identical to the user otherwise, and only one of them is worth retrying.
 */
export function searchFailureText(): string {
  return '搜索暂不可用，请稍后重试'
}

/**
 * Turn a `loadDoc` refusal into a sentence.
 *
 * The three reasons are not interchangeable: a refused name means the request
 * was wrong, a missing note means the index and the vault disagree, and an
 * unavailable core means trying again later could work. Telling the user the
 * wrong one sends them to fix something that is not broken.
 */
export function openFailureText(reason: string | null | undefined): string {
  const r = String(reason ?? '')
  if (r === 'invalid-name') return '文件名不合法，无法打开'
  if (r === 'not-found') return '这条记忆的文件已不在库里，索引可能过期了'
  if (r === 'unavailable') return '记忆核心暂不可用，请稍后再试'
  return '打开失败，未能读取该文档'
}

/** What the sheet's header and note should say about a newer release. */
export interface UpdateNotice {
  /** Latest version on npm, or null when there is nothing newer to show. */
  next: string | null
  /** One sentence under the console, or null when there is nothing to say. */
  text: string | null
}

/**
 * Decide what the update surface says.
 *
 * Three states have to stay distinct, because only one of them is actionable:
 *   - unknown (`updateAvailable: null`) — the registry was unreachable or the
 *     check has not finished. Say nothing; a spinner would imply progress the
 *     user did not ask for.
 *   - known-equal (`false`) — say nothing. "You are up to date" on every open
 *     would be noise in a panel that opens on demand.
 *   - newer (`true`, with a version) — show the pair and what to do about it.
 *
 * The `latest` guard is not redundant with `updateAvailable`: the flag and the
 * version come from the same record, but a half-rendered "v0.8.0 → vnull" is
 * worse than silence if they ever disagree.
 */
export function updateNotice(
  latest: string | null | undefined,
  available: boolean | null | undefined,
): UpdateNotice {
  if (available !== true || typeof latest !== 'string' || latest === '') {
    return { next: null, text: null }
  }
  return {
    next: latest,
    text: '有新版本 v' + latest + '，点面板顶部的「可更新」查看安装确认。',
  }
}

/** The state before any click: nothing running, nothing to report. */
export const IDLE_UPDATE: UpdateProgress = { phase: 'idle', version: null, reason: null }

/** What the sidebar trigger should draw and do. */
export interface UpdateBadge {
  /** Text beside the glyph; null when there is nothing to say. */
  label: string | null
  /** Tooltip: what a click does, or what the last one did. */
  title: string
  installs: boolean
}

/**
 * The trigger's badge, from the registry reading and the install state.
 *
 * `phase` outranks `notice`: once an install has started, the installed version
 * in memory is stale until the app restarts, so the poll keeps reporting
 * `updateAvailable: true` and a badge driven by that flag alone would go on
 * offering an update that was already installed. The phase is the newer fact.
 */
export function updateBadge(notice: UpdateNotice, progress: UpdateProgress): UpdateBadge {
  const version = progress.version ?? notice.next
  switch (progress.phase) {
    case 'running':
      return {
        label: '更新中',
        title: '正在安装' + (version ? ' v' + version : '新版本') + '，装完要重启 DSH。',
        installs: false,
      }
    case 'installed':
      return {
        label: '重启生效',
        title: 'v' + (version ?? '新版本') + ' 已装好，重启 DSH 后生效。',
        installs: false,
      }
    case 'current':
      return { label: '已是最新', title: '已经是最新版本了。', installs: false }
    case 'failed': {
      const why = progress.reason ?? '更新失败'
      // A retry needs a version to aim at. Without one the registry never
      // answered, and a second click would fail identically.
      if (notice.next === null) return { label: '更新失败', title: why, installs: false }
      return { label: '更新失败', title: why + ' — 点一下重试。', installs: true }
    }
    default:
      if (notice.next === null) {
        return { label: null, title: 'Unified Memory status', installs: false }
      }
      return {
        label: '可更新',
        title: '点击更新到 v' + notice.next,
        installs: true,
      }
  }
}

/**
 * The sentence under the console about the update.
 *
 * Same inputs as the badge, different job: the badge has room for four
 * characters, this has room for a reason. `notice.text` is what an untouched
 * install says; every other phase replaces it with what actually happened,
 * because "有新版本" printed after a failed install is the panel lying about a
 * thing the user just did.
 */
export function updateLine(notice: UpdateNotice, progress: UpdateProgress): string | null {
  const version = progress.version ?? notice.next
  switch (progress.phase) {
    case 'running':
      return '正在安装' + (version ? ' v' + version : '新版本') + '，装完要重启 DSH 才生效。'
    case 'installed':
      return 'v' + (version ?? '新版本') + ' 已装好，重启 DSH 后生效。'
    case 'current':
      return '已经是最新版本了。'
    case 'failed':
      return '更新失败：' + (progress.reason ?? '原因不明') +
        (notice.next === null ? '。' : '。点面板顶部的「更新失败」可以重试。')
    default:
      return notice.text
  }
}

/**
 * Split `text` into fragments, flagging every occurrence of `term`.
 *
 * The term is user input, so it is matched **literally** — never compiled into
 * a RegExp. A regex would treat `a.b` as a wildcard and throw outright on an
 * unbalanced `(` or a trailing `\`, and a snippet highlighted from a corpus of
 * other agents' notes must never break the panel.
 *
 * Matching is case-insensitive but non-overlapping, and the fragments always
 * rejoin to the original text so nothing is dropped or duplicated.
 */
export function highlightParts(text: string, term: string): Part[] {
  const src = String(text ?? '')
  const q = String(term ?? '').trim()
  if (!q) return [{ text: src, hit: false }]

  const hay = src.toLowerCase()
  const needle = q.toLowerCase()
  const parts: Part[] = []
  let from = 0

  for (;;) {
    const at = hay.indexOf(needle, from)
    if (at < 0) break
    if (at > from) parts.push({ text: src.slice(from, at), hit: false })
    parts.push({ text: src.slice(at, at + q.length), hit: true })
    from = at + q.length
  }

  if (from < src.length) parts.push({ text: src.slice(from), hit: false })
  if (parts.length === 0) parts.push({ text: src, hit: false })
  return parts
}

export interface HealthRow {
  key: string
  label: string
  value: string
  /** `warn` marks a row a user may need to act on; `muted` marks "not known". */
  tone: 'ok' | 'warn' | 'muted'
}

interface HealthInput {
  indexOk: boolean | null
  /** Conflict-note count from the `conflicts` view; null when it could not be read. */
  conflicts?: number | null
  recallMode: string | null
  agentName: string | null
  agentSource: string | null
  version: string | null
  /**
   * The lifecycle pass, as `/status` published it.
   *
   * Omitted entirely by an older host, so it stays optional: the pane then
   * draws no lifecycle row at all rather than claiming the pass never ran.
   */
  catchup?: { ran?: boolean; detail?: string | null; at?: string | null; failed?: boolean } | null
}

export function healthRows(input: HealthInput): HealthRow[] {
  const rows: HealthRow[] = [
    {
      key: 'index',
      label: '索引',
      value: input.indexOk === null ? '—' : input.indexOk ? '正常' : '异常',
      tone: input.indexOk === null ? 'muted' : input.indexOk ? 'ok' : 'warn',
    },
  ]
  if (input.conflicts !== undefined) {
    rows.push({
      key: 'conflicts',
      label: '冲突',
      value: input.conflicts === null ? '—' : input.conflicts > 0 ? input.conflicts + ' 条' : '无',
      tone: input.conflicts === null ? 'muted' : input.conflicts > 0 ? 'warn' : 'ok',
    })
  }
  rows.push(
    {
      key: 'recall',
      label: '自动召回',
      value: input.recallMode === null ? '—' : input.recallMode === 'off' ? '已关闭' : input.recallMode,
      tone: input.recallMode === null || input.recallMode === 'off' ? 'muted' : 'ok',
    },
    {
      key: 'prefix',
      label: '提交前缀',
      value: input.agentName === null
        ? '—'
        : input.agentSource === 'fallback'
          ? input.agentName + '（未识别 profile）'
          : input.agentName,
      tone: input.agentName === null ? 'muted' : input.agentSource === 'fallback' ? 'warn' : 'ok',
    },
    {
      key: 'version',
      label: '版本',
      value: input.version === null ? '—' : 'v' + input.version,
      tone: input.version === null ? 'muted' : 'ok',
    },
  )
  // The lifecycle row is appended only when the host published the pass — an
  // older host that never reports it must not produce a row claiming it ran.
  if (input.catchup !== undefined && input.catchup !== null) {
    const c = input.catchup
    const ran = c.ran === true
    rows.push({
      key: 'lifecycle',
      label: '生命周期',
      // Three states, and none of them is "fine": a pass that has not answered
      // yet is "检查中", not "—"; a failed pass says so; a clean one names what
      // it actually did (`promote ran · forget skipped`), because "ok" alone
      // would hide that nothing was due.
      value: !ran ? '检查中' : c.failed === true ? '失败' : (c.detail ?? '已运行'),
      tone: !ran ? 'muted' : c.failed === true ? 'warn' : 'ok',
    })
  }
  return rows
}

// ── Health findings: what is wrong, and what fixes it ───────────────

/**
 * One actionable finding: a problem plus the next step.
 *
 * The pane's previous answer to a warning was a label in a headline — "2 项需要
 * 处理（索引、冲突）" — which names the symptom and stops. A user who does not
 * already know the CLI cannot act on it. `fix` and `command` are the missing
 * half: the sentence that says what to do, and the string to paste.
 */
export interface HealthFinding {
  /** Stable React key. The issue code, or `row:<key>` for the fallback list. */
  key: string
  severity: 'error' | 'warn' | 'info'
  title: string
  /** The consequence, so the reader knows why it matters before the fix. */
  detail: string
  /** The next step, in one sentence. */
  fix: string
  /** A paste-ready command, or null when there is nothing to run. */
  command: string | null
  /**
   * Whether this finding can be handed to an agent, and under what terms.
   *
   * Not every code deserves the same button. "Rebuild a derived index" and
   * "delete twenty thousand duplicate lines" are both `warn`, both one click
   * away, and only one of them is safe to start without a conversation.
   */
  agent: AgentAction
  /**
   * The core's own sentence and remedy, kept verbatim.
   *
   * The card shows the localized copy, but the task handed to an agent must
   * carry what the core actually said: a translation is a rendering, and the
   * brief is the only place the original survives.
   */
  core: { message: string; hint: string } | null
}

/**
 * How far an agent should go without coming back for permission.
 *
 * `judge` is the one that is not a straight answer to that question: for a
 * queued conflict the agent is expected to settle the ones it can actually
 * settle, and hand back only the ones it cannot — with a recommendation and a
 * reason in plain words. The point is to stop the queue from being a pile of
 * questions the user has to adjudicate alone, without letting an agent silently
 * overwrite a fact it merely guessed at.
 */
export type AgentMode = 'fix' | 'judge' | 'analyze' | 'none'

/** What the card's action row offers, if anything. */
export interface AgentAction {
  mode: AgentMode
  /** Button text. Empty when `mode` is `none` and no button is drawn. */
  label: string
  /** The small print beside the button: does this touch the vault? */
  risk: string
}

/** No action row at all — rows, unknown codes, and anything we cannot brief. */
export const NO_AGENT: AgentAction = { mode: 'none', label: '', risk: '' }

/**
 * Per-code terms, keyed like `ISSUE_COPY`.
 *
 * `fix` means "go change the vault, listing the changes first". `analyze` means
 * "read, then come back with a recommendation" — used wherever the decision is
 * the user's (which of two conflicting facts wins, which of two copies to
 * keep). `judge` sits between them: settle what can be settled, and come back
 * only with what cannot — carrying a recommendation and a reason. Anything
 * absent gets no button: a card that says `fix: 让 agent 读一遍`
 * without a command is better served by reading it in the conversation than by
 * a button that starts an agent with nothing to do.
 */
const AGENT_PLAN: Record<string, AgentAction> = {
  'unclassified-facts': { mode: 'fix', label: '让 Agent 归类', risk: '会写笔记' },
  'inbox-stale': { mode: 'fix', label: '让 Agent 处理', risk: '会写库' },
  'duplicate-facts': { mode: 'fix', label: '让 Agent 去重', risk: '会写库 · 先备份' },
  'dedup-unavailable': { mode: 'analyze', label: '让 Agent 分析', risk: '只读核对隔离状态，不改笔记' },
  'index-bloat': { mode: 'fix', label: '让 Agent 处理', risk: '会重建派生数据' },
  'index-stale': { mode: 'fix', label: '让 Agent 同步', risk: '只重建派生数据' },
  'index-unreadable': { mode: 'analyze', label: '让 Agent 分析', risk: '只读检查索引状态' },
  'doctor-failed': { mode: 'fix', label: '让 Agent 处理', risk: '会重建派生数据' },
  'orphan-indexes': { mode: 'analyze', label: '让 Agent 分析', risk: '只读核对，保留索引及恢复材料' },
  'unindexed-notes': { mode: 'fix', label: '让 Agent 接索引', risk: '会改索引范围 · 会写索引' },
  'embedding-coverage': { mode: 'fix', label: '让 Agent 补向量', risk: '会写向量 · 需要 key' },
  'conflicts-pending': { mode: 'judge', label: '让 Agent 判断', risk: '能定就直接定 · 定不了写清理由问你' },
  'conflicts-stale': { mode: 'judge', label: '让 Agent 判断', risk: '先处理最老的 · 定不了写清理由问你' },
  'sync-conflict-copies': { mode: 'analyze', label: '让 Agent 分析', risk: '不动文件，只给合并建议' },
  'vault-missing': { mode: 'analyze', label: '让 Agent 诊断', risk: '可能要改配置，先问你' },
}

/** The terms for one core code; unknown codes get no action row. */
export function agentAction(code: string): AgentAction {
  return AGENT_PLAN[code] ?? NO_AGENT
}

/**
 * A code's display title, for places that only have the code.
 *
 * The "a repair introduced a new problem" line names findings without building
 * cards for them, and a bare `index-bloat` in a Chinese sentence reads like a
 * log line.
 */
export function issueTitle(code: string): string {
  return ISSUE_COPY[code]?.title ?? code
}

/** Severity chip text. */
export const SEVERITY_LABEL: Record<HealthFinding['severity'], string> = {
  error: '错误',
  warn: '待处理',
  info: '提示',
}

/** How to read the command lines, printed once under the list. */
export const COMMAND_NOTE =
  '命令里的 `memory` 是核心自带的命令行；没装它时等价于 `python -m unified_memory.memory <子命令>`。'

/**
 * Why a conflict cannot be answered with yes/no.
 *
 * The new fact and an existing line describe the same thing differently, so
 * "yes" and "no" are not two answers — someone has to say which reading is
 * true. The core queues these instead of guessing, and this sentence says what
 * the reader is looking at: two sides of one fact, not two facts.
 */
export const CONFLICT_LEAD =
  '同一个位置出现了两种说法。上面是记忆里现在的，下面是这次提交想换成的。' +
  '这类判断默认交给 Agent：它能定的已经定掉，才轮到这里的 — 有 Agent 的判断就直接照着点，没有就自己看哪个对。'

/**
 * The two sides, named by their role rather than by their age.
 *
 * 「新的」/「旧的」 makes the reader work out which one is currently stored, and
 * on a screen full of near-identical paths that is exactly the wrong thing to
 * ask. 记忆里现在是 / 这次提交的是 says what each line IS.
 */
export const CONFLICT_NOW_LABEL = '记忆里现在是'
export const CONFLICT_INCOMING_LABEL = '这次提交的是'

/**
 * The line above a recommendation the agent left behind.
 *
 * This block is the whole answer to "我不想自己当裁判，但我也不敢乱点": when the
 * agent could not tell the two sides apart it still has to say so in words a
 * person can act on, next to the buttons it is recommending.
 */
export const CONFLICT_ADVICE_LABEL = 'Agent 的判断'

/**
 * What the three buttons do, in one line under the buttons.
 *
 * The same text was in a `title`, which only appears on hover — the one moment
 * it is useless, because the reader is already deciding whether to click.
 */
export const CONFLICT_RULES_NOTE =
  '取代＝删掉记忆里那行、换成新的 · 保留旧＝记忆不动、这条作废 · 共存＝两条都留着'

/**
 * Why a machine queued this row, in the words a person can act on.
 *
 * The scan sources (P1-3 supersede sweep, 3B drift verify) enqueue suspects a
 * HUMAN must judge; “来自 supersede-scan” names the machine, not the question.
 * Unknown sources get no hint — the meta line already names them as 来自 …,
 * and an unexplained sentence invented for an unfamiliar source would be a
 * guess dressed as fact.
 */
export const CONFLICT_SOURCE_HINTS: Record<string, string> = {
  'supersede-scan': '这条来自取代扫查：旧值刚被取代，而这条仍在用旧的说法——请确认它该一并取代，还是其实仍是对的。',
  'drift-verify': '这条来自漂移复核：它的源会话原文里没有与它等价的内容——请确认它是否被误读或已过时。',
}

/** The hint for one queue source, "" when this build has no words for it. */
export function conflictSourceHint(source?: string): string {
  return (source && CONFLICT_SOURCE_HINTS[source]) || ''
}

/**
 * The three rulings, in the words a person uses.
 *
 * Values are the core's own decision tokens (`用新` / `保留旧` / `并存`); labels
 * are what the button says. `跳过` is absent on purpose: it records the decision
 * and dequeues the entry, so a "skip" button would permanently silence a
 * question the user declined to answer.
 */
export const CONFLICT_CHOICES = [
  { value: '用新', label: '取代', hint: '删掉旧的那行，换成新的' },
  { value: '保留旧', label: '保留旧', hint: '记忆不动，这条提交作废' },
  { value: '并存', label: '共存', hint: '两条都留下' },
] as const

/** One side of a conflict, ready to render. */
export interface ConflictSide {
  text: string
  meta: string
  /** The substring that differs from the other side, or null when unknown. */
  diff: string | null
  before: string
  after: string
}

/** What an agent recommended, when it left a recommendation behind. */
export interface ConflictAdvice {
  /** The ruling it suggests: `用新` / `保留旧` / `并存`. */
  choice: string
  /** The same ruling in button words (`取代` / `保留旧` / `共存`), or '' if unknown. */
  label: string
  /** Why, in the agent's own plain language. */
  why: string
}

/** Both sides plus the note they belong to, already cleaned for reading. */
export interface ConflictSides {
  doc: string
  now: ConflictSide
  incoming: ConflictSide
  advice: ConflictAdvice | null
}

/** `记录于 2026-10-16 · 来自 [[…]]` out of the fields the core extracted. */
function sideMeta(recorded?: string, source?: string, fallbackSource?: string): string {
  const parts: string[] = []
  if (recorded) parts.push(`记录于 ${recorded}`)
  const from = source || fallbackSource || ''
  if (from) parts.push(`来自 ${from}`)
  return parts.join(' · ')
}

/**
 * Turn one queued conflict into two readable sides.
 *
 * Falls back to the raw strings when the core did not send `detail` (an older
 * core, or a hand-written queue the parser could only half read). A missing
 * detail must degrade to "less pretty", never to an empty row: the reader still
 * has to be able to rule on it.
 */
export function conflictSides(item: {
  new?: string
  old?: string
  source?: string
  doc?: string
  detail?: {
    doc?: string
    new?: { text?: string; recorded?: string; source?: string }
    old?: { text?: string; recorded?: string; source?: string }
    change?: { prefix?: string; new?: string; old?: string; suffix?: string } | null
    advice?: { choice?: string; why?: string } | null
  } | null
}): ConflictSides {
  const detail = item.detail ?? null
  const change = detail?.change ?? null
  const fallbackDoc = (item.doc || '').split(/[\\/]/).pop() || ''
  return {
    doc: detail?.doc || fallbackDoc || '未指定笔记',
    now: {
      text: detail?.old?.text || item.old || '（没有对应的旧记录）',
      meta: sideMeta(detail?.old?.recorded, detail?.old?.source),
      diff: change?.old ?? null,
      before: change?.prefix ?? '',
      after: change?.suffix ?? '',
    },
    incoming: {
      text: detail?.new?.text || item.new || '',
      meta: sideMeta(detail?.new?.recorded, detail?.new?.source, item.source),
      diff: change?.new ?? null,
      before: change?.prefix ?? '',
      after: change?.suffix ?? '',
    },
    advice: adviceOf(detail?.advice),
  }
}

/**
 * A recommendation, in the words the buttons use.
 *
 * The raw value is a core token (`用新`), which reads as a verb the agent
 * performed rather than an option the reader can pick. Same mapping as the
 * buttons, so `并存` in the advice and `共存` on the button cannot disagree.
 */
function adviceOf(raw: { choice?: string; why?: string } | null | undefined): ConflictAdvice | null {
  if (!raw) return null
  const choice = (raw.choice || '').trim()
  const why = (raw.why || '').trim()
  if (!choice && !why) return null
  const known = CONFLICT_CHOICES.find(function (c) { return c.value === choice })
  return { choice, label: known ? known.label : '', why }
}

/** What one of the three rulings did, said in a sentence. */
export function decideOutcomeText(
  result: { applied: boolean; target: string | null; choice: string },
): string {
  const target = result.target ? `（写进 ${result.target}）` : ''
  if (result.choice === '保留旧') return '已保留旧值，这条冲突清掉了'
  if (result.choice === '并存') return `已并存，两条都留下${target}`
  return `已取代，旧的那行删掉了${target}`
}

/**
 * Turn a `decideConflict` refusal into a sentence.
 *
 * `not-found` is the interesting one: the queue is a file other tools also
 * write, so a row can be resolved elsewhere between the read and the click.
 * Saying "已不在了，刷新看看" is the only honest answer, and it is different
 * from "核心不可用".
 */
export function decideReasonText(reason: string | null | undefined): string {
  const r = String(reason ?? '')
  if (r === 'not-found') return '这条冲突已经不在队列里了，可能刚被裁决过 — 刷新看一下'
  if (r === 'invalid-key') return '这条冲突的编号不被接受，刷新后再试'
  if (r === 'unknown-choice') return '这个选择不被支持，刷新后再试'
  if (r === 'old-not-found') return '旧事实已不在原笔记里，可能被移动或改写过 — 条目仍保留，请重新审核'
  if (r === 'old-moved') return '旧事实已经挪到别的笔记，这次没有改动 — 条目仍保留，请重新审核'
  if (r === 'old-retired') return '旧事实已经退役到「已取代」，这次没有改动 — 条目仍保留，请重新审核'
  if (r === 'old-ambiguous') return '旧事实在多篇笔记里同时出现，无法确定改哪一篇 — 请先人工合并再裁决'
  if (r === 'unavailable') return '记忆核心暂不可用，请稍后再试'
  return '裁决没有完成，请稍后重试'
}


/**
 * Chinese copy per core issue code.
 *
 * Keyed by CODE rather than by severity or position: the core's codes are its
 * stable identifiers, while messages carry counts and file names that change on
 * every read. An unknown code falls through to the core's own English text —
 * worse prose, but never a blank card.
 */
const ISSUE_COPY: Record<string, { title: string; detail: string; fix: string; command: string | null }> = {
  'sync-conflict-copies': {
    title: '有同步冲突副本',
    detail: '网盘或 OneDrive 生成了同名副本，库里存在两份内容重叠的笔记，索引会跳过它们。',
    fix: '打开两份副本，把有用的内容并进保留的那份，再删掉另一份。',
    command: null,
  },
  'conflicts-pending': {
    title: '事实互相矛盾',
    detail: '在你裁决之前，冲突双方都不算生效，检索会绕开这段记忆。',
    fix: '先交给 Agent 判断：能定的它直接定掉并说明理由，定不了才留在这里，并写明推荐哪一种。',
    command: 'python -m unified_memory.promoter --adjudicate',
  },
  'conflicts-stale': {
    title: '有矛盾等了太久',
    detail: '裁决队列里躺着超过一周没处理的矛盾，越积越多会把新提交压在后面。',
    fix: '按最老优先的顺序先裁决这几条，能定的直接定掉，定不了写清理由留给人工。',
    command: 'python -m unified_memory.promoter --adjudicate',
  },
  'inbox-stale': {
    title: '待晋升的提交积压太久',
    detail: '收件箱里的提交放了两周以上，越积越多，新事实会排在后面。',
    fix: '先复查一遍待晋升清单，确认没问题再批量入库。',
    command: 'python -m unified_memory.promoter --review',
  },
  'duplicate-facts': {
    title: '规范笔记里有重复事实',
    detail: '同一笔记中有完全重复的事实。后台仅合并出处一致、能保留原引用的条目。',
    fix: '去重会先备份并核对原文。',
    command: 'python -m unified_memory.promoter --repair-existing',
  },
  'dedup-unavailable': {
    title: '暂时无法确认去重范围',
    detail: '争议或隔离记录无法核对，重复条目数未知。',
    fix: '已暂停清理，先检查相关记录是否完整。',
    command: null,
  },
  'embedding-unavailable': {
    title: '向量服务不可用',
    detail: '当前仅使用词法检索，已排除停用和争议事实。',
    fix: '服务可用后，后台会分批补齐缺失向量。',
    command: null,
  },
  'embedding-coverage': {
    title: '向量覆盖不全',
    detail: '部分有效记忆缺少向量。后台会分批补齐，服务不可用时仅使用词法检索。',
    fix: '补齐向量，需要先配好 SiliconFlow 的 key。',
    command: 'memory embed',
  },
  'index-bloat': {
    title: '索引库体积过大',
    detail: '每次打开索引都要多读一块，搜索会越来越慢。',
    fix: '整理并压缩索引库。',
    command: 'memory gc --apply --vacuum-only',
  },
  'orphan-indexes': {
    title: '有残留的孤儿索引',
    detail: '暂时无法确认这些索引对应的库是否仍在使用。',
    fix: '仅核对来源，保留索引及相关恢复材料。',
    command: null,
  },
  'unindexed-notes': {
    title: '有笔记不在索引里',
    detail: '记忆领地内的这几篇笔记没进索引，搜不到它们的内容。',
    fix: '把路径加进 KNOWLEDGE_SUBDIRS（或把笔记移进已索引区域），再跑 memory sync。',
    command: 'memory sync',
  },
  'unclassified-facts': {
    title: '有未归类的事实',
    detail: '这些行还停在「未归类事实」里，没归到具体笔记，检索时容易被埋掉。',
    fix: '让 agent 读一遍，把它们归到对应的笔记。',
    command: null,
  },
  'vault-missing': {
    title: '核心找不到 vault',
    detail: '配置里的路径不存在，所有读写都会失败。',
    fix: '检查 ~/.unified-memory.yaml 里的 vault 是否还在，或重新指定一次。',
    command: 'memory status',
  },
  'index-stale': {
    title: '索引与笔记不一致',
    detail: '索引缺少笔记、残留旧条目，或尚未收录最新版本。',
    fix: '后台会按当前笔记重建索引和账本，再核对内容版本。',
    command: null,
  },
  'index-unreadable': {
    title: '索引无法读取',
    detail: '这次没有获得可信的索引计数。',
    fix: '暂停索引写入，等待索引恢复可读后复查。',
    command: null,
  },
  'doctor-failed': {
    title: '体检脚本自身失败',
    detail: '多半是索引库损坏，导致体检读不下去。',
    fix: '先核对索引状态，再决定如何修复。',
    command: null,
  },
}

export function healthFindings(issues: readonly DoctorIssue[]): HealthFinding[] {
  return issues.map(function (issue, i) {
    const copy = ISSUE_COPY[issue.code]
    if (issue.handling) {
      const frozen = issue.handling === 'frozen' || issue.handling === 'blocked'
      return {
        key: issue.code || 'issue-' + i,
        severity: issue.severity,
        title: copy?.title ?? issue.code,
        detail: copy?.detail ?? issue.message,
        fix: issue.code === 'embedding-unavailable' ? copy.fix
          : frozen ? '已暂停受影响的写入，其他任务照常运行。' : issue.handling === 'failed'
          ? '后台处理失败，等待复查。' : '后台已记录，等待复查。',
        command: null, agent: NO_AGENT,
        core: { message: issue.message, hint: issue.hint },
      }
    }
    const key = issue.code || 'issue-' + i
    if (!copy) {
      return {
        key,
        severity: issue.severity,
        title: '核心报了一个问题',
        detail: issue.message || issue.code,
        fix: issue.hint || '这条本版面板还不认识，先跑一次 `memory doctor` 看原文。',
        command: null,
        // Unknown code: the pane cannot say what it would cost, so it offers
        // no button. Copying the core's own hint still works.
        agent: NO_AGENT,
        core: { message: issue.message, hint: issue.hint },
      }
    }
    return {
      key,
      severity: issue.severity,
      title: copy.title,
      detail: copy.detail,
      fix: copy.fix,
      command: copy.command,
      agent: agentAction(issue.code),
      core: { message: issue.message, hint: issue.hint },
    }
  })
}

/**
 * The fallback list, built from the pane's own rows.
 *
 * Used when `doctor` could not run: the status route already flags three states,
 * and each has a known remedy. Kept separate from `healthFindings` rather than
 * merged into it — the doctor's list is authoritative and covers cases the rows
 * cannot see (duplicates, bloat, orphan indexes), so mixing the two would
 * double-report the same problem with different wording.
 */
export function rowFindings(rows: readonly HealthRow[]): HealthFinding[] {
  const byKey: Record<string, HealthFinding> = {
    index: {
      key: 'row:index',
      severity: 'warn',
      title: '索引异常',
      detail: '派生索引损坏或读不到，搜索会退回逐文件扫描。',
      fix: '重建一次派生索引，不会动你的笔记。',
      command: 'memory sync',
      // Row-derived findings carry no core message, and the rows are a
      // fallback for "the doctor never ran" — handing one to an agent would
      // ask it to work from a guess.
      agent: NO_AGENT,
      core: null,
    },
    conflicts: {
      key: 'row:conflicts',
      severity: 'warn',
      title: '事实互相矛盾',
      detail: '冲突裁决前，两条都不算生效，检索会绕开这段记忆。',
      fix: '逐条选保留哪一条。',
      command: 'python -m unified_memory.promoter --adjudicate',
      agent: NO_AGENT,
      core: null,
    },
    prefix: {
      key: 'row:prefix',
      severity: 'warn',
      title: '提交前缀没识别出来',
      detail: '写进库的事实会署名为 fallback，多个 agent 共库时分不清是谁写的。',
      fix: '在插件设置里填 agentName，或设环境变量 UNIFIED_MEMORY_AGENT。',
      command: null,
      agent: NO_AGENT,
      core: null,
    },
  }
  return rows
    .filter(function (r) { return r.tone === 'warn' })
    .map(function (r) { return byKey[r.key] })
    .filter(function (f): f is HealthFinding { return f !== undefined })
}

/**
 * A count as a short string.
 *
 * Four-digit numbers get a separator and five-digit ones switch to 万, because
 * "12480" and "1.2 万" read at the same speed while the first one costs a
 * digit-by-digit parse. No decimals below 万: the value is a scale hint, not an
 * accounting figure.
 */
export function compactCount(n: number): string {
  if (!Number.isFinite(n)) return '—'
  const v = Math.max(0, Math.floor(n))
  if (v < 10000) return v.toLocaleString('en-US')
  const wan = v / 10000
  return (wan >= 100 ? String(Math.round(wan)) : wan.toFixed(1).replace(/\.0$/, '')) + ' 万'
}

/** How many bars the ranking figure shows. */
export const TOP_VISIBLE = 6

