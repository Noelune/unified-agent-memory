import type { SearchHit } from './client/types.ts'

export function isSearchResults(value: unknown): value is SearchHit[] {
  return Array.isArray(value) && value.every(hit =>
    hit !== null && typeof hit === 'object' && !Array.isArray(hit)
    && typeof hit.doc === 'string' && hit.doc.trim() !== ''
    && typeof hit.title === 'string' && typeof hit.snippet === 'string')
}
