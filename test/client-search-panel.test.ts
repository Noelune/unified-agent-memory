import { Children, isValidElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect, useRef } from '../src/deps.ts'
import { SearchSurface } from '../src/client/Console.tsx'
import { MemoryOverlay } from '../src/client/Panel.tsx'
import { currentPanelState, DOC_URL, isOpen, SEARCH_URL, setOpen, subscribe } from '../src/client/store.ts'
import { createPanelState } from '../src/client/types.ts'
import { READ_TIMEOUT_MS } from '../src/client/read.ts'

vi.mock('../src/deps.ts', async importOriginal => ({
  ...(await importOriginal<typeof import('../src/deps.ts')>()),
  useEffect: vi.fn(),
  useCallback: (callback: unknown) => callback,
  useRef: vi.fn((current: unknown) => ({ current })),
  useState: (initial: unknown) => [typeof initial === 'function' ? initial() : initial, vi.fn()],
}))

interface Control {
  tag?: string
  className?: string
  children?: ReactNode
  role?: string
  'aria-label'?: string
  value?: string
  placeholder?: string
  onClick?: () => void
  onInput?: (event: { target: { value: string } }) => void
  onKeyDown?: (event: { key: string; nativeEvent: { isComposing: boolean } }) => void
}

function controls(node: ReactNode): Control[] {
  if (!isValidElement<Control>(node)) return []
  if (typeof node.type === 'function') return controls((node.type as (props: Control) => ReactNode)(node.props))
  return [{ ...node.props, tag: String(node.type) }, ...Children.toArray(node.props.children).flatMap(controls)]
}

const overview: string[] = []

function view() {
  const elements = controls(SearchSurface())
  const input = elements.find(element => element.className === 'dsh-memory-search-input')
  if (!input) throw new Error('No search input')
  return {
    elements, input,
    sections: elements.filter(element => element.tag === 'section').map(element => element['aria-label']),
    text: elements.map(element => element.children).filter(child => typeof child === 'string'),
    type: (value: string) => input.onInput!({ target: { value } }),
    enter: (isComposing = false) => input.onKeyDown!({ key: 'Enter', nativeEvent: { isComposing } }),
    click: (label: string) => elements.find(element => element.children === label)!.onClick!(),
  }
}

const request = vi.fn<typeof fetch>()
const hit = { doc: 'note.md', title: '文档标题', snippet: '摘要' }

function deferResponse() {
  let finish!: (response: Response) => void
  request.mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve }))
  return finish
}

function mountOverlay(searchOpen: boolean, input = { focus: vi.fn() }) {
  const events = new EventTarget()
  vi.stubGlobal('document', events)
  vi.mocked(useRef).mockReturnValueOnce({ current: {
    querySelector(selector: string) {
      if (selector === '.dsh-memory-search-input') return input
      if (selector === "[data-search-open='true'] .dsh-memory-search-input" && searchOpen) return input
      return null
    },
  } })
  MemoryOverlay()
  const cleanup = vi.mocked(useEffect).mock.calls.at(-1)![0]()
  const escape = (repeat = false) => events.dispatchEvent(Object.assign(new Event('keydown', { cancelable: true }), { key: 'Escape', repeat }))
  return { escape, focus: input.focus, cleanup }
}

describe('persistent panel search', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', request.mockReset())
    setOpen(true)
  })

  afterEach(() => {
    vi.useRealTimers()
    setOpen(false)
    vi.unstubAllGlobals()
    vi.clearAllMocks()
  })

  it('keeps one search input while the search state changes', () => {
    const initial = view()
    expect(initial.sections).toEqual(overview)
    expect(initial.input.placeholder).toBe('查记忆')
    expect(initial.text).toContain('请求混合检索，未指定回溯日期，条数按服务默认。')
    expect(initial.elements.some(element => element.role === 'tab' || element.role === 'tablist')).toBe(false)
    expect(initial.elements.filter(element => element.className === 'dsh-memory-search-input')).toHaveLength(1)
    initial.type('　 ')
    view().enter()
    expect(view().sections).toEqual(overview)
    view().type('草稿')
    expect(view().text).toContain('当前查找记忆')
    expect(view().sections).toEqual(overview)
    expect(view().text).toContain('按回车搜索')
    expect(view().elements.filter(element => element.className === 'dsh-memory-search-input')).toHaveLength(1)
    view().click('清空')
    expect(view().input.value).toBe('')
    expect(view().sections).toEqual(overview)
    expect(request).not.toHaveBeenCalled()
  })

  it('submits only on Enter, then opens the highlighted hit through the document feed', async () => {
    request.mockResolvedValueOnce(Response.json({ ok: true, scopeId: 'scope', results: [hit] }))
      .mockResolvedValueOnce(Response.json({ ok: true, scopeId: 'scope', body: '内容', path: 'note.md' }))
    view().type(' note  ')
    view().enter(true)
    expect(request).not.toHaveBeenCalled()
    view().enter()
    view().enter()
    expect(view().input.value).toBe(' note  ')
    expect(view().text).toContain('搜索中…')
    expect(view().sections).toEqual(overview)
    expect(request).toHaveBeenCalledExactlyOnceWith(`${SEARCH_URL}?q=note&hybrid=1`, expect.objectContaining({ method: 'GET', cache: 'no-store' }))
    await vi.waitFor(() => expect(view().text).toContain(hit.title))
    expect(view().sections).toEqual(overview)
    expect(view().text).toContain('note')
    view().click('打开')
    expect(request).toHaveBeenLastCalledWith(`${DOC_URL}?name=note.md&scopeId=scope`, expect.objectContaining({ method: 'GET', cache: 'no-store' }))
    view().type('另一个词')
    expect(view().text).not.toContain(hit.title)
    expect(view().text).not.toContain('hybrid')
    view().type('　')
    expect(view().sections).toEqual(overview)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('drops old hits when the same name resolves in another scope before the next poll', async () => {
    request.mockResolvedValueOnce(Response.json({ ok: true, scopeId: 'first', results: [hit] }))
      .mockResolvedValueOnce(Response.json({ ok: true, scopeId: 'second', body: 'other contents', path: 'other path' }))
    view().type('note')
    view().enter()
    await vi.waitFor(() => expect(view().text).toContain(hit.title))
    view().click('打开')
    await vi.waitFor(() => expect(view().text).toContain('记忆库范围已变化，请重新搜索'))
    expect(currentPanelState().search.results.data).toBeNull()
    expect(view().text.join(' ')).not.toMatch(/文档标题|other contents|other path/)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('unlocks the same query after timeout and ignores its late response', async () => {
    vi.useFakeTimers()
    const finish = deferResponse()
    request.mockResolvedValueOnce(Response.json({ ok: true, results: [] }))
    view().type('note')
    view().enter()
    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS)
    expect(view().text).toContain('搜索超时，请按回车重试')
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true)
    expect(request).toHaveBeenCalledOnce()
    view().enter()
    await vi.advanceTimersByTimeAsync(0)
    finish(Response.json({ ok: true, results: [hit] }))
    await vi.advanceTimersByTimeAsync(0)
    expect(view().text).toContain('没有匹配的记忆')
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('distinguishes failures from no matches, with Enter to repeat a submitted query', async () => {
    request.mockResolvedValueOnce(Response.json({ ok: false }))
      .mockResolvedValueOnce(Response.json({ ok: true, results: [] }))
    const phases: string[] = []
    const stop = subscribe(() => phases.push(currentPanelState().search.results.phase))
    view().type('重试')
    view().enter()
    await vi.waitFor(() => expect(view().text).toContain('搜索暂不可用，请稍后重试'))
    stop()
    expect(phases).not.toContain('empty')
    expect(view().sections).toEqual(overview)
    expect(view().text).not.toContain('没有匹配的记忆')
    view().enter()
    await vi.waitFor(() => expect(view().text).toContain('没有匹配的记忆'))
    expect(view().text).toContain('0 条命中')
    expect(view().sections).toEqual(overview)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it.each([{}, { results: 'bad' }, { results: [null] }, { results: [{ ...hit, snippet: 1 }] }])(
    'never displays malformed hits as an empty page: %j', async body => {
      request.mockResolvedValueOnce(Response.json({ ok: true, ...body }))
      view().type('note')
      view().enter()
      await vi.waitFor(() => expect(view().text).toContain('搜索暂不可用，请稍后重试'))
      expect(view().text).not.toContain('0 条命中')
      expect(view().text).not.toContain('没有匹配的记忆')
      expect(currentPanelState().search.results.data).toBeNull()
    },
  )

  it('shows only the measured page length for a limited search', async () => {
    request.mockResolvedValueOnce(Response.json({ ok: true, count: 99, results: [hit] }))
    view().type('note')
    view().enter()
    await vi.waitFor(() => expect(view().text).toContain('1 条命中'))
    expect(view().text).not.toContain('99 条命中')
  })

  it('lets the same term run again immediately after clearing without accepting the late result', async () => {
    const finishOld = deferResponse()
    request.mockResolvedValueOnce(Response.json({ ok: true, results: [] }))
    view().type('note')
    view().enter()
    view().type(' ')
    view().type('note')
    view().enter()
    expect(request).toHaveBeenCalledTimes(2)
    await vi.waitFor(() => expect(currentPanelState().search.results.phase).toBe('empty'))
    finishOld(Response.json({ ok: true, results: [hit] }))
    await new Promise(resolve => setImmediate(resolve))
    expect(view().text).toContain('没有匹配的记忆')
  })

  it('handles Escape once per layer and ignores a pending response after returning to the overview', async () => {
    const { escape, focus, cleanup } = mountOverlay(true)
    const finish = deferResponse()
    view().type('note')
    view().enter()
    expect(currentPanelState().search.results.phase).toBe('loading')
    expect(escape()).toBe(false)
    expect(isOpen()).toBe(true)
    expect(currentPanelState().search).toEqual(createPanelState().search)
    expect(escape(true)).toBe(false)
    expect(isOpen()).toBe(true)
    expect(focus).toHaveBeenCalledOnce()
    expect(focus).toHaveBeenCalledWith({ preventScroll: true })
    expect(view().sections).toEqual(overview)
    finish(Response.json({ ok: true, results: [hit] }))
    await new Promise(resolve => setImmediate(resolve))
    expect(currentPanelState().search).toEqual(createPanelState().search)
    expect(escape()).toBe(false)
    expect(isOpen()).toBe(false)
    expect(focus).toHaveBeenCalledOnce()
    cleanup?.()
  })

  it('scrolls the sheet to the top when Escape returns focus to visible search', () => {
    const sheet = { scrollTop: 80 }
    const input = {
      focus: vi.fn(),
      closest: (selector: string) => selector === '.dsh-memory-sheet' ? sheet : null,
    }
    const { escape, cleanup } = mountOverlay(true, input)
    view().type('note')
    expect(escape()).toBe(false)
    expect(sheet.scrollTop).toBe(0)
    expect(input.focus).toHaveBeenCalledWith({ preventScroll: true })
    cleanup?.()
  })

  it('closes the panel without focusing the mounted input when search is hidden', () => {
    const { escape, focus, cleanup } = mountOverlay(false)
    view().type('note')
    expect(currentPanelState().search.draftQuery).toBe('note')
    expect(escape()).toBe(false)
    expect(isOpen()).toBe(false)
    expect(focus).not.toHaveBeenCalled()
    expect(currentPanelState().search).toEqual(createPanelState().search)
    cleanup?.()
  })

  it('reopens on the overview after a non-keyboard close, even if the old query fails later', async () => {
    const finish = deferResponse()
    view().type('note')
    view().enter()
    setOpen(false)
    setOpen(true)
    finish(Response.json({ ok: false }))
    await new Promise(resolve => setImmediate(resolve))
    expect(currentPanelState().search).toEqual(createPanelState().search)
    expect(view().sections).toEqual(overview)
  })
})
