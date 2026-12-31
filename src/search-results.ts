import type { SearchHit } from './client/types.ts'

/**
 * Normalise one core search page to the shape the panel renders.
 *
 * Local FTS returns ``snippet``; hybrid retrieval returns ``line`` for the
 * same matched text (plus score/type fields the panel does not need).
 * Accept both at the boundary and emit one stable ``snippet`` field; treating
 * a hybrid page as malformed was silently downgrading hybrid search to
 * 'search unavailable' even though the core had answered correctly.
 */
export function normalizeSearchResults(value: unknown): SearchHit[] | null {
  if (!Array.isArray(value)) return null
  const hits: SearchHit[] = []
  for (const hit of value) {
    if (hit === null || typeof hit !== 'object' || Array.isArray(hit)) return null
    const row = hit as Record<string, unknown>
    const snippet = typeof row.snippet === 'string' ? row.snippet
      : typeof row.line === 'string' ? row.line : null
    if (typeof row.doc !== 'string' || row.doc.trim() === '' || typeof row.title !== 'string' || snippet === null) {
      return null
    }
    hits.push({ doc: row.doc, title: row.title, snippet })
  }
  return hits
}

export function isSearchResults(value: unknown): value is SearchHit[] {
  return normalizeSearchResults(value) !== null
}
