/**
 * dsh-unified-agent-memory — the memory console.
 *
 * @module src/client/Console
 */

import { h, useEffect, useRef, useState } from '../deps.ts'
import { AutonomyOverview } from './AutonomyOverview.tsx'
import { MemoryIcon } from './Icons.tsx'
import { searchMode } from './search-mode.ts'
import { loadDoc, rejectDocumentScope, updateSearch, useSearch } from './store.ts'
import type { AutonomyRead, SearchHit, SearchPanelState } from './types.ts'
import { highlightParts, openFailureText, searchFailureText } from './view.ts'

/** Anything `h()` accepts as a child. `deps.ts` exports no ReactNode type. */
type Child = ReturnType<typeof h> | string | number | boolean | null | undefined

// ── Primitives ──────────────────────────────────────────────────────

function Empty(props: { title: string; hint?: string }): Child {
  return h('div', { className: 'dsh-memory-empty', role: 'status' },
    h('span', { className: 'dsh-memory-empty-title' }, props.title),
    props.hint ? h('em', { className: 'dsh-memory-empty-hint' }, props.hint) : null,
  )
}

function Skeleton(): Child {
  return h('div', { className: 'dsh-memory-skeleton', 'aria-hidden': true },
    ...[0, 1, 2].map(function (i) {
      return h('span', { key: i, className: 'dsh-memory-skeleton-row' })
    }))
}

function Failure(props: { text: string }): Child {
  return h('div', { className: 'dsh-memory-failure', role: 'alert' },
    h('svg', {
      className: 'dsh-memory-failure-glyph', 'aria-hidden': true, focusable: false,
      width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none',
      stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', strokeLinejoin: 'round',
    }, h('path', { d: 'M12 3 2 20h20ZM12 9v4m0 3.5v.1' })),
    h('span', { className: 'dsh-memory-failure-text' }, props.text),
  )
}

/**
 * The toggle is the difference between a search result and a search RESULT you
 * can use. `doc` is a file name; without a reader, every hit ends at "this note
 * matched", which is the one thing the user already knew.
 *
 * The path is printed above the text so the note can be taken to an editor —
 * the panel cannot hand a file to the host, so naming it is the handoff.
 */
function Hit(props: {
  hit: SearchHit
  query: string
  open: boolean
  loading: boolean
  body: string | null
  path: string | null
  error: string | null
  onToggle: () => void
}): Child {
  const parts = highlightParts(props.hit.doc, props.query)
  const toggleLabel = props.open ? '收起' : '打开'
  return h('div', { className: 'dsh-memory-item', role: 'listitem' },
    h('div', { className: 'dsh-memory-row' },
      h('span', { className: 'dsh-memory-rowname' },
        ...parts.map(function (p, i) {
          return p.hit
            ? h('mark', { key: i }, p.text)
            : h('span', { key: i }, p.text)
        })),
      h('span', { className: 'dsh-memory-rowmeta' }, props.hit.title),
      h('button', {
        type: 'button',
        className: 'dsh-memory-action',
        'aria-label': props.hit.doc ? `${toggleLabel} ${props.hit.doc}` : undefined,
        'aria-expanded': props.open ? 'true' : 'false',
        onClick: props.onToggle,
      }, toggleLabel),
    ),
    !props.open ? null : props.error ? h(Failure, { text: props.error })
      : h('div', { className: 'dsh-memory-body dsh-memory-doc', 'aria-busy': props.loading },
        props.loading ? '读取中…' : h('span', null,
          props.path ? h('span', { className: 'dsh-memory-docpath' }, props.path) : null,
          props.body || '（空文档）',
        )),
  )
}

type SearchFeed = ReturnType<typeof useSearch>

function SearchBar({ search }: { search: SearchFeed }): Child {
  const input = useRef<HTMLInputElement | null>(null)
  const { draftQuery } = search.state
  return h('div', { className: 'dsh-memory-search', role: 'search', 'data-active': Boolean(draftQuery) },
    h('div', { className: 'dsh-memory-bar' },
      h(MemoryIcon, { name: 'search' }),
      h('input', {
        ref: input,
        className: 'dsh-memory-search-input',
        value: draftQuery,
        placeholder: '查记忆',
        'aria-label': '查找记忆',
        onInput: function (event: { target: { value: string } }) {
          updateSearch({ type: 'input', value: event.target.value })
        },
        onKeyDown: function (event: { key: string; nativeEvent?: KeyboardEvent }) {
          if (event.key === 'Enter' && !event.nativeEvent?.isComposing) search.submit()
        },
      }),
      draftQuery ? h('button', {
        type: 'button', className: 'dsh-memory-action',
        onClick: function () {
          updateSearch({ type: 'clear' })
          input.current?.focus()
        },
      }, '清空') : null,
    ),
    draftQuery ? h('span', { className: 'dsh-memory-search-scope' }, '当前查找记忆') : null,
    h('span', { className: 'dsh-memory-search-scope' }, '请求混合检索，未指定回溯日期，条数按服务默认。'),
  )
}

function SearchResults({ search, results }: { search: SearchFeed; results: SearchPanelState['results'] | null }): Child {
  const { submittedQuery } = search.state
  const hits = results?.data ?? []
  return h('div', { className: 'dsh-memory-pane' },
    h('div', { className: 'dsh-memory-card' },
      h('div', { className: 'dsh-memory-cardhead', 'aria-live': 'polite' },
        '结果',
        results?.phase === 'loading'
          ? h('span', { className: 'dsh-memory-cardcount' }, '搜索中…')
          : results?.data
            ? h('span', { className: 'dsh-memory-cardcount' }, String(hits.length) + ' 条命中')
            : null),
      !results
        ? h(Empty, { title: '按回车搜索', hint: '按 Esc 或清空退出搜索' })
        : results.phase === 'loading'
          ? h(Skeleton, null)
          : results.phase === 'error'
            ? h(Failure, { text: results.error?.code === 'search-timeout' || results.error?.code === 'scope-changed'
              ? results.error.message : searchFailureText() })
            : hits.length === 0
              ? h(Empty, { title: '没有匹配的记忆', hint: '换个关键词试试' })
              : h(SearchHits, { key: hits[0].scopeId, hits, query: submittedQuery }),
    ))
}

/**
 * Look something up, then READ it.
 *
 * The pane used to stop at the hit list. Search returns a note's file NAME and
 * title, which is enough to recognise a note and not enough to use one, so
 * every hit now carries an 打开 toggle that fetches the note through `/doc` and
 * renders it inline.
 *
 * Per-hit state is kept in two maps keyed by file name: `openName` is the single
 * expanded row (one at a time — two open documents in a 380px panel is a scroll
 * fight), and `docs` caches what was read so re-opening costs nothing and does
 * not re-hit the core.
 */
function SearchHits({ hits, query }: { hits: SearchHit[]; query: string }): Child {
  const aliveRef = useRef(true)
  const docRequest = useRef(0)
  const controller = useRef<AbortController | null>(null)
  const [openName, setOpenName] = useState<string | null>(null)
  const [docs, setDocs] = useState<Record<string, { body: string | null; path: string | null }>>({})
  const [docError, setDocError] = useState<string | null>(null)
  const [docBusy, setDocBusy] = useState(false)

  useEffect(function () {
    aliveRef.current = true
    return function () {
      aliveRef.current = false
      docRequest.current += 1
      controller.current?.abort()
    }
  }, [])

  function toggle(hit: SearchHit): void {
    const name = hit.doc
    const request = ++docRequest.current
    controller.current?.abort()
    controller.current = null
    setDocBusy(false)
    if (openName === name) { setOpenName(null); return }
    setOpenName(name)
    setDocError(null)
    if (Object.hasOwn(docs, name)) return
    setDocBusy(true)
    controller.current = new AbortController()
    loadDoc(name, hit.scopeId, controller.current.signal).then(function (r) {
      if (!aliveRef.current || request !== docRequest.current) return
      controller.current = null
      setDocBusy(false)
      if (r.reason === 'scope_changed') {
        setDocs({})
        setOpenName(null)
        rejectDocumentScope(hits)
        return
      }
      if (!r.ok) { setDocError(openFailureText(r.reason)); return }
      setDocs(function (prev) {
        return { ...prev, [name]: { body: r.body, path: r.path } }
      })
    })
  }

  return h('div', { className: 'dsh-memory-rows', role: 'list' },
    ...hits.map(function (hit) {
      const open = openName === hit.doc
      const doc = Object.hasOwn(docs, hit.doc) ? docs[hit.doc] : undefined
      return h(Hit, {
        key: hit.doc,
        hit, query, open,
        loading: open && docBusy && doc === undefined,
        body: doc?.body ?? null,
        path: doc?.path ?? null,
        error: open ? docError : null,
        onToggle: function () { toggle(hit) },
      })
    }))
}

export function SearchSurface(): Child {
  const search = useSearch()
  const view = searchMode(search.state)
  return h('div', { className: 'dsh-memory-console dsh-memory-search-surface' },
    h(SearchBar, { search }),
    view.mode === 'search' ? h(SearchResults, { search, results: view.results }) : null,
  )
}

export function Console({
  autonomy, onOpenActivity,
}: { autonomy: AutonomyRead; onOpenActivity?: () => void }): Child {
  return h('div', { className: 'dsh-memory-console' },
    h(AutonomyOverview, { read: autonomy, onOpenActivity }),
  )
}
