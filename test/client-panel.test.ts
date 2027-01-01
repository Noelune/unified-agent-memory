/**
 * Task 8 — client panel navigation and ownership guards.
 *
 * The source-level assertions pin the binding constraints of the rebuild brief:
 *
 *  1. theming goes through DSH alias tokens only, so the panel tracks the host
 *     theme instead of hard-coding colours;
 *  2. the raw status-JSON dump is gone (that was the whole point of the rebuild);
 *  3. React APIs come from `../deps.ts`, which the bundler marks external —
 *     a direct `from 'react'` import would pull a second React copy into the
 *     plugin bundle.
 */

import { afterEach, describe, it, expect, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Children, isValidElement, type ReactElement, type ReactNode } from 'react'
import * as deps from '../src/deps.ts'
import { clearBridgeContext, setBridgeContext } from '../src/client/agent-bridge.ts'
import { ActivityPage, AutonomyOverview, LibraryPage, RuntimePage } from '../src/client/AutonomyOverview.tsx'
import { Console, SearchSurface } from '../src/client/Console.tsx'
import { MemoryPanel } from '../src/client/Panel.tsx'
import * as store from '../src/client/store.ts'
import { PANEL_CSS } from '../src/client/styles.ts'
import { createPanelState } from '../src/client/types.ts'

vi.mock('../src/deps.ts', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/deps.ts')>()),
  useEffect: vi.fn(),
  useRef: vi.fn((current: unknown) => ({ current })),
  useState: vi.fn((initial: unknown) => [typeof initial === 'function' ? initial() : initial, vi.fn()]),
}))

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(HERE, '..')
const read = (p: string) => readFileSync(resolve(ROOT, p), 'utf-8')

type TestProps = { children?: ReactNode; [key: string]: unknown }

function childrenOf(node: ReactNode): ReactNode[] {
  return isValidElement<TestProps>(node) ? Children.toArray(node.props.children) : []
}

function elementsOf(node: ReactNode): Array<ReactElement<TestProps>> {
  return childrenOf(node).filter(isValidElement) as Array<ReactElement<TestProps>>
}

function textContent(node: ReactNode): string {
  if (!isValidElement<TestProps>(node)) return typeof node === 'string' ? node : ''
  return childrenOf(node).map(textContent).join('')
}

function ariaLabels(node: ReactNode): string[] {
  if (!isValidElement<TestProps>(node)) return []
  const own = typeof node.props['aria-label'] === 'string' ? [node.props['aria-label']] : []
  return own.concat(childrenOf(node).flatMap(ariaLabels))
}

const defaultUseState = (initial: unknown) => [
  typeof initial === 'function' ? (initial as () => unknown)() : initial,
  vi.fn(),
] as never

const stateValues: unknown[] = []
const stateSetters: Array<ReturnType<typeof vi.fn>> = []
let stateCursor = 0

function resetStateMock(): void {
  vi.mocked(deps.useState).mockReset()
  vi.mocked(deps.useState).mockImplementation(defaultUseState)
  stateValues.length = 0
  stateSetters.length = 0
  stateCursor = 0
}

function installStateHarness(): void {
  stateValues.length = 0
  stateSetters.length = 0
  stateCursor = 0
  vi.mocked(deps.useState).mockReset()
  vi.mocked(deps.useState).mockImplementation(((initial: unknown) => {
    const index = stateCursor++
    if (!(index in stateValues)) {
      stateValues[index] = typeof initial === 'function' ? (initial as () => unknown)() : initial
      stateSetters[index] = vi.fn((next: unknown) => {
        stateValues[index] = typeof next === 'function'
          ? (next as (value: unknown) => unknown)(stateValues[index])
          : next
      })
    }
    return [stateValues[index], stateSetters[index]]
  }) as never)
}

function renderPanel(autonomy: ReturnType<typeof store.current>) {
  vi.spyOn(store, 'useMemoryState').mockReturnValue(autonomy)
  stateCursor = 0
  return MemoryPanel()
}

function panelBody(panel: ReactNode): Array<ReactElement<TestProps>> {
  const main = elementsOf(panel).find(element => element.type === 'main')
  return main ? elementsOf(main) : []
}

type TabProps = TestProps & {
  onClick: () => void
  onKeyDown: (event: Pick<KeyboardEvent, 'key' | 'preventDefault'>) => void
  buttonRef: (button: Pick<HTMLButtonElement, 'offsetTop' | 'focus'>) => void
}

function tabs(panel: ReactNode) {
  const header = elementsOf(panel).find(element => element.type === 'header')
  const nav = elementsOf(header).find(element => element.type === 'nav' && element.props.role === 'tablist')
  return childrenOf(nav).filter(isValidElement<TabProps>)
}

function activePagePanel(panel: ReactNode): ReactElement<TestProps> {
  const active = panelBody(panel).find(element => element.props.role === 'tabpanel')
  if (!active) throw new Error('No active page panel')
  return active
}

describe('client panel rebuild', () => {
  it('uses only DSH alias tokens for custom properties', () => {
    const css = read('src/client/styles.ts')
    const customProps = [...css.matchAll(/--[a-z0-9-]+/g)].map((m) => m[0])
    const nonDsh = customProps.filter((p) => !p.startsWith('--dsw-') && p !== '--obs-gutter')
    expect(nonDsh).toEqual([])
  })

  it('no longer dumps raw JSON into the panel body', () => {
    const tsx = read('src/client/Panel.tsx')
    expect(/JSON\.stringify\(d,\s*null,\s*2\)/.test(tsx)).toBe(false)
  })

  it('imports react APIs from deps.ts and never from react directly', () => {
    const tsx = read('src/client/Panel.tsx')
    expect(tsx).toContain("from '../deps.ts'")
    expect(/from 'react'/.test(tsx)).toBe(false)
  })

  // Regression: the sheet is a frame-wide overlay mounted inside the small
  // `sidebar.footer.action` seat. With `position: fixed` but NO offset property
  // it stays at its static position (just above Settings) and grows downward
  // out of the viewport, so the panel body was clipped off-screen.
  it('anchors the sheet to the viewport so it cannot overflow off-screen', () => {
    const css = read('src/client/styles.ts')
    const sheet = /\.dsh-memory-sheet\s*\{([^}]*)\}/.exec(css)?.[1] ?? ''
    expect(sheet, '.dsh-memory-sheet rule must exist').not.toBe('')
    expect(sheet).toMatch(/position:\s*fixed/)
    // A fixed overlay is only anchored when at least one vertical and one
    // horizontal offset is declared.
    expect(sheet, 'sheet needs a vertical anchor').toMatch(/(top|bottom)\s*:/)
    expect(sheet, 'sheet needs a horizontal anchor').toMatch(/(left|right)\s*:/)
    expect(sheet).toMatch(/box-sizing:\s*border-box/)
    expect(sheet).toMatch(/width:\s*min\(380px,\s*calc\(100vw - 24px\)\)/)
  })

  it('stacks the search scope, lets the clear button wrap and reserves room for results', () => {
    expect(PANEL_CSS).toMatch(/\.dsh-memory-search\s*\{[^}]*display: grid;[^}]*grid-template-columns: minmax\(0, 1fr\)/)
    expect(PANEL_CSS).toMatch(/\.dsh-memory-bar\s*\{[^}]*display: flex;[^}]*flex-wrap: wrap/)
    expect(PANEL_CSS).toMatch(/\.dsh-memory-search-input\s*\{[^}]*flex: 1 1 8em;[^}]*min-width: 0/)
    expect(PANEL_CSS).toMatch(/\.dsh-memory-panel-body\s*\{[^}]*min-height: min\(164px, 75vh\)/)
  })

  it('uses one scroll surface and only clamps collapsed activity reasons on the 380px first screen', () => {
    const css = PANEL_CSS
    expect(css).toMatch(/\.dsh-memory-sheet\s*\{[^}]*overflow-y: auto;[^}]*container: obs-body \/ inline-size/)
    expect(css).toMatch(/\.dsh-memory-head\s*\{[^}]*position: sticky;[^}]*top: 0;/)
    expect(css).not.toContain('dsh-memory-pane-scroll')
    expect(css).toMatch(/\.dsh-memory-search\s*\{[^}]*gap: 8px;[^}]*margin: 2px 0 10px/)
    expect(css).toMatch(/\.dsh-memory-bar\s*\{[^}]*min-height: 40px/)
    expect(css).toMatch(/\.dsh-memory-now\s*\{[^}]*min-height: 112px/)
    expect(css).toMatch(/\.dsh-memory-events li\s*\{[^}]*min-height: 84px/)
    const clamp = /\.dsh-memory-event-reason > span\[data-expanded='false'\]\s*\{[^}]*-webkit-line-clamp: 2;[^}]*overflow: hidden;[^}]*\}/
    expect(css).toMatch(clamp)
    expect(css.replace(clamp, '')).not.toMatch(/line-clamp|overflow-x:\s*(?:auto|hidden|scroll)/)
  })

  it('keeps navigation sticky and adapts activity, summaries and sync without shrinking text', () => {
    const responsive = PANEL_CSS.match(/^@(?:media \((?:max-|pointer:)|container obs-body )[\s\S]*?^\}/gm) ?? []
    const rules = (query: string) => responsive.find(block => block.startsWith(query)) ?? ''
    expect(responsive.join('\n')).not.toMatch(/font-size|transform|zoom|dsh-memory-metrics/)
    expect(rules('@media (max-width: 359px)')).toContain('--obs-gutter: 12px')
    expect(rules('@media (max-width: 279px)')).toContain('--obs-gutter: 8px')
    const hideThird = "[data-expanded='false'] li:nth-child(n+3) { display: none; }"
    const hideSecond = "[data-expanded='false'] li:nth-child(n+2) { display: none; }"
    expect(rules('@media (max-height: 663px)')).toContain(hideThird)
    expect(rules('@media (max-height: 513px)')).toContain(hideSecond)
    expect(responsive.join('\n')).not.toMatch(/\.dsh-memory-head\s*\{[^}]*position:(?!\s*sticky\b)/)
    const narrow = rules('@container obs-body (width < 320px)')
    const smallest = rules('@container obs-body (width < 256px)')
    expect(narrow).toContain('.dsh-memory-composition { grid-template-columns: minmax(0, 1fr); }')
    expect(narrow).toContain(hideThird)
    expect(smallest).toContain(hideSecond)
    expect(smallest).toContain(".dsh-memory-sheet[data-page='overview'] .dsh-memory-head .dsh-memory-sync { visibility: hidden; }")
    expect(smallest).toContain('.dsh-memory-now .dsh-memory-sync { display: block; }')
  })

  it('keeps four icon tabs on one row at 380px with a scrollbar and two rows at 279px without one', () => {
    const queries = PANEL_CSS.match(/^@container obs-body [\s\S]*?^\}/gm) ?? []
    const twoRows = queries.find(block => /\.dsh-memory-nav\s*\{[^}]*grid-template-columns: repeat\(2,/.test(block)) ?? ''
    const breakpoint = Number(/^@container obs-body \(width < (\d+)px\)/.exec(twoRows)?.[1])
    const contentAt380 = 380 - 24 - 2 - 2 * 16 - 15
    const contentAt279 = 279 - 24 - 2 - 2 * 8
    expect(breakpoint).toBeLessThanOrEqual(contentAt380)
    expect(breakpoint).toBeGreaterThan(contentAt279)
    expect(PANEL_CSS).toMatch(/\.dsh-memory-nav\s*\{[^}]*grid-template-columns: 24% 24% 18% 34%/)
    expect(queries.filter(block => block.includes('.dsh-memory-nav-tab .dsh-memory-icon { display: none; }'))).toEqual([twoRows])
    expect(twoRows).toContain('grid-template-columns: repeat(2, minmax(0, 1fr))')
    expect(twoRows).toContain('grid-template-rows: repeat(2, 1fr)')
    expect(twoRows).toContain(".dsh-memory-sheet:is([data-page='library'], [data-page='runtime']) .dsh-memory-nav::after { grid-row: 2 / 3; }")
  })

  it('keeps narrow counts above full-width tracks and stacks setting restore text with its action', () => {
    const narrow = PANEL_CSS.match(/@container obs-body \(width < 256px\) \{[\s\S]*?\n\}/)?.[0] ?? ''
    expect(narrow).toMatch(/\.dsh-memory-independent-counts \{[^}]*grid-template-columns: max-content minmax\(0, 1fr\)/)
    expect(narrow).toMatch(/\.dsh-memory-distribution-track \{[^}]*grid-area: 2 \/ 1 \/ 3 \/ -1/)
    expect(PANEL_CSS).toMatch(/@container obs-settings \(width < 320px\)[^}]*\.dsh-memory-setting-restore \{[^}]*flex-direction: column/)
    expect(PANEL_CSS).toMatch(/\.dsh-memory-reason-toggle[^{]*\{[^}]*min-width: 44px; min-height: 44px/)
  })

  // Per the DSH plugin contract, a frame-wide floating surface belongs in the
  // `shell.overlay` list slot (replaceRisk none, additive); `sidebar.footer.action`
  // is only for a small inline action. The trigger stays in the footer seat, the
  // sheet moves to the overlay, and the two share one store.
  it('registers the sheet in shell.overlay and keeps the trigger in the footer seat', () => {
    const entry = read('src/client/index.ts')
    expect(entry).toContain("'shell.overlay'")
    expect(entry).toContain("'sidebar.footer.action'")
    // The overlay layer is click-through, so the sheet's own cell must opt back
    // into pointer events or every click falls through to the app underneath.
    const css = read('src/client/styles.ts')
    expect(css, 'overlay cell must opt into pointer events').toMatch(
      /pointer-events:\s*auto/,
    )
  })

  it('does not document the retired remoteEnabled field in current docs', () => {
    for (const path of ['docs/DESKTOP.md', 'docs/JSON-CONTRACT.md']) {
      expect(read(path)).not.toContain('remoteEnabled')
    }
  })
})

describe('main panel header', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('forwards the complete read state and exposes settings but no processing dialog', () => {
    const { autonomy } = createPanelState()
    const panel = renderPanel(autonomy)
    const children = elementsOf(panel)
    const header = children.find(child => child.type === 'header')
    const body = panelBody(panel)
    const page = activePagePanel(panel)
    expect(header?.props.className).toBe('dsh-memory-head')
    expect(textContent(header)).toBe('记忆观测同步时间未知（尚未读到快照）查找设置总览活动库异常与运行')
    expect(body[0]).toMatchObject({ type: SearchSurface })
    expect(childrenOf(page)[0]).toMatchObject({ type: Console, props: { autonomy } })
    expect(children.some(child => child.type === 'dialog')).toBe(false)
  })
})

describe('panel action states', () => {
  afterEach(() => {
    clearBridgeContext()
    vi.restoreAllMocks()
    resetStateMock()
  })

  it('keeps the settings form out of the panel', () => {
    const panel = read('src/client/Panel.tsx')
    expect(panel).not.toContain('SettingsCard')
    expect(panel).not.toContain('SettingsForm')
    expect(panel).not.toContain('setSettingsView')
  })

  it('keeps the panel and manual directions until the gear receives explicit confirmation', async () => {
    installStateHarness()
    const { autonomy } = createPanelState()
    const setOpen = vi.spyOn(store, 'setOpen').mockImplementation(() => {})
    const open = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(undefined).mockResolvedValueOnce(true)
    const section = 'dsh-unified-agent-memory-settings'
    const entries = (name: string) => name === 'settings.section' ? [{ options: { id: section } }] : []
    setBridgeContext({ slots: { entries }, settingsNavigation: { open } })
    const header = () => elementsOf(renderPanel(autonomy)).find(node => node.type === 'header')
    const clickGear = () => {
      const actions = elementsOf(header()).find(node => node.props.className === 'dsh-memory-head-actions')
      const gear = elementsOf(actions).find(node => node.props.icon === 'settings')
      return (gear?.props.onClick as () => Promise<void>)()
    }
    await clickGear()
    expect(setOpen).not.toHaveBeenCalled()
    expect(textContent(elementsOf(header()).find(node => node.props.role === 'alert'))).toContain('无法打开记忆系统设置')
    await clickGear()
    expect(setOpen).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalledTimes(2)
    const message = textContent(elementsOf(header()).find(node => node.props.role === 'status'))
    expect(message).toContain('已请求打开记忆系统设置，尚未确认到达')
    expect(message).toContain('全局设置手动进入')
    expect(textContent(header())).not.toContain('无法打开记忆系统设置')
    await clickGear()
    expect(open).toHaveBeenCalledTimes(3)
    expect(open).toHaveBeenLastCalledWith({ section })
    expect(setOpen).toHaveBeenCalledExactlyOnceWith(false)
  })
})

describe('panel navigation and page ownership', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    resetStateMock()
  })

  it('switches the active tab and mounts the matching page component', () => {
    installStateHarness()
    const { autonomy } = createPanelState()
    const pages = [
      ['overview', Console],
      ['activity', ActivityPage],
      ['library', LibraryPage],
      ['runtime', RuntimePage],
    ] as const
    let panel = renderPanel(autonomy)

    const initialTabs = tabs(panel)
    expect(initialTabs.map(tab => tab.props.children)).toEqual(['总览', '活动', '库', '异常与运行'])
    initialTabs[0].props.onClick()
    panel = renderPanel(autonomy)

    for (const [id, component] of pages) {
      const currentTabs = tabs(panel)
      const index = pages.findIndex(page => page[0] === id)
      currentTabs[index].props.onClick()
      panel = renderPanel(autonomy)
      const active = activePagePanel(panel)
      const page = childrenOf(active)[0]
      expect(active.props.id).toBe(`dsh-memory-page-${id}`)
      expect(active.props['aria-labelledby']).toBe(`dsh-memory-tab-${id}`)
      expect(tabs(panel)[index].props['aria-selected']).toBe(true)
      expect(page).toMatchObject({ type: component })
    }

    tabs(panel)[0].props.onClick()
    renderPanel(autonomy)
  })

  it.each([
    { columns: 4, target: 1, page: 'activity' },
    { columns: 2, target: 2, page: 'library' },
  ])('moves down in a $columns-column tab list and resets only the sheet on page change', ({ columns, target, page }) => {
    installStateHarness()
    const { autonomy } = createPanelState()
    const sheet = { scrollTop: 80 }
    vi.mocked(deps.useRef).mockReturnValueOnce({ current: sheet })
    const currentTabs = tabs(renderPanel(autonomy))
    const buttons = currentTabs.map((tab, index) => {
      const button = { offsetTop: Math.floor(index / columns), focus: vi.fn() }
      tab.props.buttonRef(button)
      return button
    })

    currentTabs[0].props.onClick()
    expect(sheet.scrollTop).toBe(80)
    const preventDefault = vi.fn()
    currentTabs[0].props.onKeyDown({ key: 'ArrowDown', preventDefault })
    expect(preventDefault).toHaveBeenCalledOnce()
    expect(sheet.scrollTop).toBe(0)
    expect(buttons[target].focus).toHaveBeenCalledWith({ preventScroll: true })
    const panel = renderPanel(autonomy)
    expect(activePagePanel(panel).props.id).toBe(`dsh-memory-page-${page}`)
    tabs(panel)[0].props.onClick()
  })

  it('keeps each page responsible for its own information group', () => {
    const { autonomy } = createPanelState()
    const read = { ...autonomy, source: 'live' as const }
    const views = [
      { render: () => AutonomyOverview({ read }), own: ['现在', '关键结论', '最近变化'] },
      { render: () => ActivityPage({ read }), own: ['活动记录', '裁决记录'] },
      { render: () => LibraryPage({ read }), own: ['库健康', '召回质量', '来源贡献'] },
      { render: () => RuntimePage({ read }), own: ['异常与自愈'] },
    ]

    for (const view of views) {
      const rendered = view.render()
      expect(ariaLabels(rendered)).toEqual(expect.arrayContaining(view.own))
    }
    expect(textContent(RuntimePage({ read }))).toContain('运行详情')
    const linked = textContent(AutonomyOverview({ read, onOpenActivity: vi.fn() }))
    expect(linked).toContain('查看活动记录')
    expect(linked).not.toContain('全部活动')
  })

  it('keeps moved activity, library and runtime sections out of the overview', () => {
    const { autonomy } = createPanelState()
    const rendered = AutonomyOverview({ read: { ...autonomy, source: 'live' as const } })
    const text = textContent(rendered)
    const labels = ariaLabels(rendered)

    expect(labels).toEqual(expect.arrayContaining(['现在', '关键结论', '最近变化']))
    expect(labels).not.toContain('活动记录')
    expect(labels).not.toContain('库健康')
    expect(labels).not.toContain('召回质量')
    expect(labels).not.toContain('异常与自愈')
    expect(text).not.toContain('运行详情')
  })
})
