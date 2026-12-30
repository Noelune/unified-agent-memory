import { describe, expect, it } from 'vitest'
import { searchMode, transitionSearch } from '../src/client/search-mode.ts'
import type { SearchEvent } from '../src/client/search-mode.ts'
import { createPanelState } from '../src/client/types.ts'
import type { SearchPanelState } from '../src/client/types.ts'

function initial(): SearchPanelState {
  return createPanelState().search
}

function found(): SearchPanelState {
  return {
    draftQuery: '旧词', submittedQuery: '旧词',
    results: {
      phase: 'success', data: [{ doc: 'note.md', title: '旧词', snippet: '匹配' }],
      error: null, requestedAt: 1, receivedAt: 2,
    },
  }
}

describe('searchMode entry and submission', () => {
  it('stays on the workbench for focus, blank input and empty Enter', () => {
    const search = initial()
    expect(searchMode(search)).toEqual({ mode: 'workbench' })
    expect(transitionSearch(search, { type: 'focus' })).toEqual({ search, effect: 'none' })
    const blank = transitionSearch(search, { type: 'input', value: '  \t　' })
    expect(blank.search).toEqual(search)
    expect(transitionSearch(blank.search, { type: 'submit' })).toEqual({ search, effect: 'none' })
  })

  it('switches on typing, keeps the draft verbatim and only submits the trimmed query on Enter', () => {
    const draft = transitionSearch(initial(), { type: 'input', value: '　查 找  ' })
    expect(draft.effect).toBe('none')
    expect(draft.search).toMatchObject({ draftQuery: '　查 找  ', submittedQuery: '' })
    expect(searchMode(draft.search)).toEqual({ mode: 'search', results: null })
    const submitted = transitionSearch(draft.search, { type: 'submit' })
    expect(submitted.effect).toBe('submit')
    expect(submitted.search).toMatchObject({ submittedQuery: '查 找' })
    expect(searchMode(submitted.search)).toMatchObject({ mode: 'search', results: { phase: 'loading', data: null } })
    expect(transitionSearch(submitted.search, { type: 'submit' }).effect).toBe('none')
  })

  it('preserves hits on focus and whitespace-only changes around an unchanged query', () => {
    const search = found()
    for (const event of [
      { type: 'focus' }, { type: 'input', value: ' 旧词 ' },
    ] as const) {
      const next = transitionSearch(search, event)
      expect(next.effect).toBe('none')
      expect(searchMode(next.search)).toEqual({ mode: 'search', results: search.results })
    }
  })

  it('hides stale hits even if the incoming snapshot has mismatched queries', () => {
    expect(searchMode({ ...found(), draftQuery: '新词' })).toEqual({ mode: 'search', results: null })
    expect(searchMode({ ...found(), draftQuery: '　' })).toEqual({ mode: 'workbench' })
  })

  it.each([
    { type: 'input', value: '新词' },
  ] as const)('discards the previous submission and reader on $type without running a search', event => {
    const search = found()
    Object.freeze(search.results)
    Object.freeze(search)
    const next = transitionSearch(search, event)
    expect(next.effect).toBe('dismiss-results')
    expect(next.search.submittedQuery).toBe('')
    expect(next.search.results).toEqual(initial().results)
    expect(searchMode(next.search)).toEqual({ mode: 'search', results: null })
    expect(search).toEqual(found())
  })

  it('keeps empty and failed reads distinct from a prompt and allows retry', () => {
    const search = found()
    search.results = { ...search.results, phase: 'empty', data: [] }
    expect(searchMode(search)).toMatchObject({ mode: 'search', results: { phase: 'empty', data: [] } })
    const error = { code: 'unavailable', message: '不可用', retryable: true }
    search.results = { ...search.results, phase: 'error', data: null, error }
    expect(searchMode(search)).toMatchObject({ mode: 'search', results: { phase: 'error', error } })
    const retry = transitionSearch(search, { type: 'submit' })
    expect(retry.effect).toBe('submit')
    expect(retry.search.results).toMatchObject({ phase: 'loading', error: null, data: null })
  })
})

describe('searchMode exit', () => {
  const exits: SearchEvent[] = [
    { type: 'clear' }, { type: 'input', value: '' }, { type: 'input', value: '\t　 ' },
    { type: 'escape' },
  ]

  it.each(exits)('resets query, results and reader on %j; late results cannot reopen search', event => {
    const previous = found()
    const next = transitionSearch(previous, event)
    expect(next).toEqual({ search: initial(), effect: 'dismiss-results' })
    const late = { ...next.search, results: previous.results }
    expect(searchMode(late)).toEqual({ mode: 'workbench' })
    const retyped = transitionSearch(late, { type: 'input', value: previous.draftQuery })
    expect(searchMode(retyped.search)).toEqual({ mode: 'search', results: null })
  })

  it('consumes only one layer per Escape: search, then panel', () => {
    const search = found()
    const exit = transitionSearch(search, { type: 'escape' })
    expect(exit.effect).toBe('dismiss-results')
    expect(searchMode(exit.search).mode).toBe('workbench')
    const close = transitionSearch(exit.search, { type: 'escape' })
    expect(close).toEqual({ search: initial(), effect: 'close-panel' })
  })

  it('escapes to the workbench before submission and while loading', () => {
    const draft = transitionSearch(initial(), { type: 'input', value: '新词' }).search
    const loading = transitionSearch(draft, { type: 'submit' }).search
    for (const search of [draft, loading]) {
      expect(transitionSearch(search, { type: 'escape' })).toEqual({
        search: initial(), effect: 'dismiss-results',
      })
    }
  })
})
