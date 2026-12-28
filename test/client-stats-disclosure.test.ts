import { Children, isValidElement, type ReactNode } from 'react'
import { expect, it, vi } from 'vitest'
import { Console } from '../src/client/Console.tsx'
import type { StatsData } from '../src/client/types.ts'

const data: StatsData = {
  access: Array.from({ length: 1096 }, (_, index) => ({
    date: new Date(Date.UTC(2022, 0, index + 1)).toISOString().slice(0, 10), count: 1,
  })),
  daily: [], types: [{ type: 'note', count: 12 }], importance: [], top: [],
  span: { start: '2022-01-01', end: '2024-12-31' },
  totals: { memories: 12, vectors: 0, accesses: 1096, inbox: 3 },
}

vi.mock('../src/client/store.ts', () => ({
  usePanelState: () => ({ shell: { activeTab: 'stats' } }),
  useStats: () => ({ status: 'ok', data }),
  useConflicts: () => ({ items: [] }),
  setActiveTab: vi.fn(),
}))

let expanded: boolean | undefined
vi.mock('../src/deps.ts', async importOriginal => ({
  ...await importOriginal<typeof import('../src/deps.ts')>(),
  useState: (initial: boolean) => [expanded ?? initial, (next: boolean) => { expanded = next }],
}))

interface Props {
  children?: ReactNode
  className?: string
  role?: string
  'aria-label'?: string
  onToggle?: (event: { currentTarget: { open: boolean } }) => void
}

function renderStats() {
  let rects = 0
  let figures = 0
  let onToggle: Props['onToggle']
  let summary: ReactNode
  const labels: string[] = []
  const values: ReactNode[] = []
  function visit(node: ReactNode): void {
    if (!isValidElement<Props>(node)) return
    if (typeof node.type === 'function') {
      visit((node.type as (props: Props) => ReactNode)(node.props))
      return
    }
    if (node.type === 'rect') rects++
    if (node.type === 'figure') figures++
    if (node.type === 'details') onToggle = node.props.onToggle
    if (node.type === 'summary') summary = node.props.children
    if (node.props.role === 'img' && node.props['aria-label']) labels.push(node.props['aria-label'])
    if (node.props.className === 'dsh-memory-kpi-value') values.push(node.props.children)
    Children.forEach(node.props.children, visit)
  }
  visit(Console({}))
  expect(summary).toBe('更多：构成与访问热力图')
  expect(values).toEqual(['12', '1,096', '1', '3'])
  return { rects, figures, labels, toggle: (open: boolean) => onToggle!({ currentTarget: { open } }) }
}

it('mounts the composition and daily access figures only while the native disclosure is open', () => {
  const closed = renderStats()
  expect(closed.rects).toBe(0)
  expect(closed.figures).toBe(2)
  closed.toggle(true)
  const opened = renderStats()
  expect(opened.rects).toBe(data.access.length)
  expect(opened.figures).toBe(4)
  expect(opened.labels).toContain('访问热力图：1096 天，峰值 1 次')
  opened.toggle(false)
  const folded = renderStats()
  expect(folded.rects).toBe(0)
  expect(folded.figures).toBe(2)
})
