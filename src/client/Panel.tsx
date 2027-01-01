/**
 * dsh-unified-agent-memory — sidebar console shell.
 *
 * Renders a glyph trigger in the sidebar footer that opens a floating sheet.
 * The sheet is the main panel shell around the {@link Console}; this
 * module owns the chrome around it (trigger, overlay layer, header, click-outside, styles injection).
 *
 * @module src/client/Panel
 */

import { h, useEffect, useRef, useState, type HTMLAttributes } from '../deps.ts'
import { ActivityPage, LibraryPage, RuntimePage, syncLabel } from './AutonomyOverview.tsx'
import { Console, SearchSurface } from './Console.tsx'
import { MemoryGlyph, MemoryIcon, type MemoryIconName } from './Icons.tsx'
import { openPluginSettings } from './settings-host.ts'
import { adoptStyles } from './styles.ts'
import { loadActivityPage, setOpen, updateSearch, useMemoryOpen, useMemoryState } from './store.ts'

const triggerRef: { current: HTMLButtonElement | null } = { current: null }

type MemoryPage = 'overview' | 'activity' | 'library' | 'runtime'

interface MemoryPageSpec {
  id: MemoryPage
  label: string
}

const MEMORY_PAGES: readonly MemoryPageSpec[] = [
  { id: 'overview', label: '总览' },
  { id: 'activity', label: '活动' },
  { id: 'library', label: '库' },
  { id: 'runtime', label: '异常与运行' },
]

let rememberedPage: MemoryPage = 'overview'

function focusSearch(input: HTMLInputElement | null) {
  if (!input) return
  const sheet = input.closest?.<HTMLElement>('.dsh-memory-sheet')
  if (sheet) sheet.scrollTop = 0
  input.focus({ preventScroll: true })
}

interface PanelButtonProps extends HTMLAttributes<HTMLButtonElement> {
  icon: MemoryIconName
  iconOnly?: boolean
  children?: string
  disabled?: boolean
  buttonRef?: (element: HTMLButtonElement | null) => void
}

function PanelButton({ icon, iconOnly, children, buttonRef, ...props }: PanelButtonProps) {
  return h('button', {
    ...props, type: 'button', ref: buttonRef, 'aria-label': iconOnly ? children : undefined,
  }, h(MemoryIcon, { name: icon, size: iconOnly ? 18 : 15 }), iconOnly ? null : children)
}

export function MemoryPanel() {
  const autonomy = useMemoryState()
  const [showSearch, setShowSearch] = useState(false)
  const [activePage, setActivePage] = useState<MemoryPage>(rememberedPage)
  const [settingsState, setSettingsState] = useState<'idle' | 'opening' | 'requested' | 'failed'>('idle')
  const settingsOpening = settingsState === 'opening'
  const sheetRef = useRef<HTMLElement | null>(null)
  const titleRef = useRef<HTMLHeadingElement | null>(null)
  const tabRefs = useRef<Record<MemoryPage, HTMLButtonElement | null>>({
    overview: null, activity: null, library: null, runtime: null,
  })
  useEffect(function () {
    titleRef.current?.focus({ preventScroll: true })
    const sheet = sheetRef.current
    const head = sheet?.querySelector<HTMLElement>('.dsh-memory-head')
    if (!sheet || !head) return
    const measure = () => { sheet.style.scrollPaddingTop = `${head.offsetHeight}px` }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(head)
    return () => observer.disconnect()
  }, [])
  useEffect(function () {
    if (showSearch && sheetRef.current) focusSearch(sheetRef.current.querySelector('.dsh-memory-search-input'))
  }, [showSearch])

  function selectPage(page: MemoryPage): void {
    if (page === activePage) return
    // Start every new page at the top of the sheet, independent of focus movement.
    if (sheetRef.current) sheetRef.current.scrollTop = 0
    rememberedPage = page
    setActivePage(page)
  }

  function movePage(event: Pick<KeyboardEvent, 'key' | 'preventDefault'>): void {
    const currentIndex = MEMORY_PAGES.findIndex((page) => page.id === activePage)
    const twoRows = tabRefs.current.overview?.offsetTop !== tabRefs.current.library?.offsetTop
    let nextIndex: number
    if (event.key === 'Home') nextIndex = 0
    else if (event.key === 'End') nextIndex = MEMORY_PAGES.length - 1
    else if (twoRows && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
      nextIndex = currentIndex % 2 === 0 ? currentIndex + 1 : currentIndex - 1
    } else if (twoRows && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      nextIndex = (currentIndex + 2) % MEMORY_PAGES.length
    } else if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (currentIndex + 1) % MEMORY_PAGES.length
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (currentIndex - 1 + MEMORY_PAGES.length) % MEMORY_PAGES.length
    } else return

    event.preventDefault()
    if (nextIndex === currentIndex) return
    const nextPage = MEMORY_PAGES[nextIndex].id
    selectPage(nextPage)
    tabRefs.current[nextPage]?.focus({ preventScroll: true })
  }

  async function showSettings(): Promise<void> {
    if (settingsOpening) return
    setSettingsState('opening')
    const result = await openPluginSettings()
    if (result === 'arrived') setOpen(false)
    else setSettingsState(result)
  }

  return h('section', {
    className: 'dsh-memory-sheet',
    ref: sheetRef,
    'data-page': activePage,
    'data-search-open': showSearch,
    role: 'dialog',
    'aria-label': 'Unified Memory 面板',
    'aria-live': 'polite',
  },
    h('header', { className: 'dsh-memory-head' },
      h(MemoryGlyph, { size: 32 }),
      h('div', { className: 'dsh-memory-head-info' },
        h('h3', { className: 'dsh-memory-title', ref: titleRef, tabIndex: -1 }, '记忆观测'),
        h('span', { className: 'dsh-memory-sync' }, syncLabel(autonomy)),
      ),
      h('div', { className: 'dsh-memory-head-actions' },
        h(PanelButton, {
          icon: 'search', iconOnly: true, className: 'dsh-memory-search-link',
          title: showSearch ? '收起查找' : '查找记忆', 'aria-expanded': showSearch,
          disabled: settingsOpening, onClick: () => setShowSearch(!showSearch),
        }, '查找'),
        h(PanelButton, {
          icon: 'settings', iconOnly: true,
          className: 'dsh-memory-settings-action',
          title: '打开记忆系统设置',
          disabled: settingsOpening,
          onClick: showSettings,
        }, '设置'),
      ),
      h('nav', {
        className: 'dsh-memory-nav',
        role: 'tablist',
        'aria-label': '记忆面板分页',
        'aria-orientation': 'horizontal',
      }, ...MEMORY_PAGES.map((page) => h(PanelButton, {
        key: page.id,
        icon: page.id,
        id: `dsh-memory-tab-${page.id}`,
        className: 'dsh-memory-nav-tab',
        role: 'tab',
        'aria-selected': activePage === page.id,
        'aria-controls': activePage === page.id ? `dsh-memory-page-${page.id}` : undefined,
        tabIndex: activePage === page.id ? 0 : -1,
        buttonRef: (element) => { tabRefs.current[page.id] = element },
        onClick: () => selectPage(page.id),
        onKeyDown: movePage,
      }, page.label))),
      settingsState === 'requested' && h('p', { className: 'dsh-memory-settings-error', role: 'status' },
        '已请求打开记忆系统设置，尚未确认到达。如未跳转，请从全局设置手动进入。'),
      settingsState === 'failed' && h('p', { className: 'dsh-memory-settings-error', role: 'alert' },
        '无法打开记忆系统设置，请重试或从全局设置手动进入。'),
    ),

    h('main', { className: 'dsh-memory-panel-body' },
      h(SearchSurface, null),
      activePage === 'overview'
        ? h('div', {
          id: 'dsh-memory-page-overview',
          className: 'dsh-memory-page-panel',
          role: 'tabpanel',
          'aria-labelledby': 'dsh-memory-tab-overview',
          tabIndex: 0,
        }, h(Console, {
          autonomy,
          onOpenActivity: () => {
            selectPage('activity')
            tabRefs.current.activity?.focus({ preventScroll: true })
          },
        }))
        : activePage === 'activity'
          ? h('div', {
            id: 'dsh-memory-page-activity',
            className: 'dsh-memory-page-panel',
            role: 'tabpanel',
            'aria-labelledby': 'dsh-memory-tab-activity',
            tabIndex: 0,
          }, h(ActivityPage, { read: autonomy, onLoadOlder: loadActivityPage }))
        : h('div', {
          id: `dsh-memory-page-${activePage}`,
          className: 'dsh-memory-page-panel',
          role: 'tabpanel',
          'aria-labelledby': `dsh-memory-tab-${activePage}`,
          tabIndex: 0,
        }, activePage === 'library'
          ? h(LibraryPage, { read: autonomy })
          : h(RuntimePage, { read: autonomy })),
    ),
  )
}

export function MemorySheet() {
  return h(MemoryPanel, null)
}

// ── Sidebar trigger (registered in sidebar.footer.action) ──────────

export interface MemoryButtonProps {
  wide?: boolean
}

export function MemoryTrigger(props: MemoryButtonProps) {
  const wide = props.wide === true
  const open = useMemoryOpen()

  return h('button', {
    className: 'dsh-memory-trigger',
    ref: triggerRef,
    type: 'button',
    'aria-expanded': open,
    'aria-label': 'Unified Memory 面板',
    'data-wide': wide ? 'row' : 'rail',
    'data-open': open ? 'true' : 'false',
    title: open ? '关闭记忆观测' : '打开记忆观测',
    onClick: function () {
      if (open) setOpen(false)
      else setOpen(true)
    },
  },
    h(MemoryGlyph, { size: wide ? 14 : 16 }),
    wide ? h('span', null, '记忆观测') : null,
  )
}

/**
 * The overlay cell: a click-through layer needs its own wrapper to opt back
 * into pointer events, and it renders nothing at all while closed.
 */
export function MemoryOverlay() {
  const open = useMemoryOpen()
  const ref = useRef<HTMLDivElement | null>(null)

  // Inject styles on mount, remove on unmount.
  useEffect(function () {
    return adoptStyles()
  }, [])

  // Click-outside detection: closing on a press outside the sheet.
  useEffect(function () {
    if (!open) return
    function onDown(e: MouseEvent) {
      if (triggerRef.current?.contains(e.target as Node)) return
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    function onKey(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
      event.preventDefault()
      if (event.repeat) return
      const input = ref.current?.querySelector<HTMLInputElement>("[data-search-open='true'] .dsh-memory-search-input")
      if (input) {
        if (updateSearch({ type: 'escape' }) === 'dismiss-results') {
          focusSearch(input)
          return
        }
      }
      setOpen(false)
      triggerRef.current?.focus({ preventScroll: true })
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return function () {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  if (!open) return null
  return h('div', { className: 'dsh-memory-layer', ref }, h(MemorySheet, null))
}

/** Kept as the default export name for the footer seat registration. */
export { MemoryTrigger as MemoryButton }
