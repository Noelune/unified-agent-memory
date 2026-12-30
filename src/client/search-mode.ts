import { createReadState } from './types.ts'
import type { SearchPanelState } from './types.ts'

export type SearchMode =
  | { mode: 'workbench' }
  | { mode: 'search'; results: SearchPanelState['results'] | null }

export type SearchEvent =
  | { type: 'focus' }
  | { type: 'input'; value: string }
  | { type: 'submit' }
  | { type: 'clear' }
  | { type: 'escape' }

export interface SearchTransition {
  search: SearchPanelState
  effect: 'none' | 'submit' | 'dismiss-results' | 'close-panel'
}

export function searchMode(search: SearchPanelState): SearchMode {
  const query = search.draftQuery.trim()
  if (!query) return { mode: 'workbench' }
  const current = query === search.submittedQuery && search.results.phase !== 'idle'
  return { mode: 'search', results: current ? search.results : null }
}

function resetSearch(previous: SearchPanelState, draftQuery = ''): SearchTransition {
  const exiting = !draftQuery && previous.draftQuery.trim() !== ''
  return {
    search: { draftQuery, submittedQuery: '', results: createReadState() },
    effect: exiting || previous.submittedQuery ? 'dismiss-results' : 'none',
  }
}

export function transitionSearch(search: SearchPanelState, event: SearchEvent): SearchTransition {
  const query = search.draftQuery.trim()
  switch (event.type) {
    case 'focus':
      return { search, effect: 'none' }
    case 'input': {
      const draftQuery = event.value
      const nextQuery = draftQuery.trim()
      if (!nextQuery) return resetSearch(search)
      if (nextQuery !== query) return resetSearch(search, draftQuery)
      return { search: { ...search, draftQuery }, effect: 'none' }
    }
    case 'submit':
      if (!query || (query === search.submittedQuery && search.results.phase === 'loading')) {
        return { search, effect: 'none' }
      }
      return {
        search: { ...search, submittedQuery: query, results: { ...createReadState(), phase: 'loading' } },
        effect: 'submit',
      }
    case 'clear':
      return resetSearch(search)
    case 'escape':
      return query ? resetSearch(search) : { search, effect: 'close-panel' }
  }
}
