/** One fragment of an annotated string. */
interface Part {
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
  if (r === 'timeout') return '正文读取超时，请收起后重新打开'
  if (r === 'invalid-name') return '文件名不合法，无法打开'
  if (r === 'not-found') return '未找到可打开的文件：可能已移出可读范围，或索引过期、同名笔记不唯一'
  if (r === 'unavailable') return '记忆核心暂不可用，请稍后再试'
  return '打开失败，未能读取该文档'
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
