import { h } from '../deps.ts'

const paths = {
  search: 'M17.75 10.5a7.25 7.25 0 1 1-14.5 0 7.25 7.25 0 1 1 14.5 0ZM16 16l5 5',
  settings: 'M10 2h4l.7 2.7 2 .9 2.5-1.2 2.1 3.5-2 2 .2 2.1-.2 2.1 2 2-2.1 3.5-2.5-1.2-2 .9L14 22h-4l-.7-2.7-2-.9-2.5 1.2-2.1-3.5 2-2-.2-2.1.2-2.1-2-2 2.1-3.5 2.5 1.2 2-.9ZM15.25 12a3.25 3.25 0 1 1-6.5 0 3.25 3.25 0 1 1 6.5 0Z',
  overview: 'M4.5 3h4A1.5 1.5 0 0 1 10 4.5v4A1.5 1.5 0 0 1 8.5 10h-4A1.5 1.5 0 0 1 3 8.5v-4A1.5 1.5 0 0 1 4.5 3Z',
  activity: 'M2 12h5l3-9 4.5 18 3-9H22',
  library: 'M20.5 5.5a8.5 3.25 0 1 1-17 0 8.5 3.25 0 1 1 17 0ZM3.5 5.5v13c0 4.3 17 4.3 17 0v-13M3.5 12c0 4.3 17 4.3 17 0',
  runtime: 'M3.5 18a10 10 0 1 1 17 0ZM12 14l5-6M6.5 13H7m5-6v.5M17 13h.5M13 14a1 1 0 1 1-2 0 1 1 0 1 1 2 0Z',
  ruling: 'M12 3v18m-5 0h10M4.5 7l15-2M5 7l-3 8h6L5 7Zm14-2-3 8h6l-3-8ZM2 15q3 5 6 0m8-2q3 5 6 0',
  promote: 'm5 12 7-7 7 7M5 19l7-7 7 7',
  repair: 'M21 6.5 17 10l-3-3 3.5-4a6 6 0 0 0-7.7 7.6L3 17.4A2.55 2.55 0 0 0 6.6 21l6.8-6.8A6 6 0 0 0 21 6.5Z',
  check: 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0ZM7.5 12l3 3 6-6',
  chevron: 'm9 5 7 7-7 7',
  forward: 'M4 12h16m-6-6 6 6-6 6',
}

export type MemoryIconName = keyof typeof paths

export function MemoryIcon({ name, size = 16 }: { name: MemoryIconName; size?: number }) {
  return h('svg', {
    className: 'dsh-memory-icon', width: size, height: size, viewBox: '0 0 24 24',
    fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', strokeLinejoin: 'round',
    'aria-hidden': true, focusable: false,
  },
    h('path', { d: paths[name] }),
    name === 'overview' ? ['11 0', '0 11', '11 11'].map(offset =>
      h('path', { key: offset, d: paths.overview, transform: `translate(${offset})` })) : null,
  )
}

export function MemoryGlyph({ size }: { size: number }) {
  return h('svg', {
    className: 'dsh-memory-mark', width: size, height: size, viewBox: '0 0 32 34',
    fill: 'currentColor', 'aria-hidden': true, focusable: false,
  },
    h('path', { opacity: .43, d: 'm2 21 13 6.8a2.2 2.2 0 0 0 2 0L30 21v3a2 2 0 0 1-1.1 1.8l-12 6.3a2 2 0 0 1-1.8 0l-12-6.3A2 2 0 0 1 2 24Z' }),
    h('path', { opacity: .73, d: 'm2 14 13 6.8a2.2 2.2 0 0 0 2 0L30 14v3a2 2 0 0 1-1.1 1.8l-12 6.3a2 2 0 0 1-1.8 0l-12-6.3A2 2 0 0 1 2 17Z' }),
    h('path', { fillRule: 'evenodd', d: 'M14.6 2a3 3 0 0 1 2.8 0l12 6.3a1.7 1.7 0 0 1 0 3L17.4 18a3 3 0 0 1-2.8 0l-12-6.7a1.7 1.7 0 0 1 0-3ZM16 7l-5.3 2.8 5.3 3 5.3-3Z' }),
  )
}
