/**
 * Task 7 — client panel rebuild guards.
 *
 * These are source-level (static) assertions, not render tests: the browser half
 * is bundled against the DSH client runtime, so there is no DOM to mount in the
 * Node test environment. Each assertion pins one binding constraint of the
 * rebuild brief:
 *
 *  1. theming goes through DSH alias tokens only, so the panel tracks the host
 *     theme instead of hard-coding colours;
 *  2. the raw status-JSON dump is gone (that was the whole point of the rebuild);
 *  3. React APIs come from `../deps.ts`, which the bundler marks external —
 *     a direct `from 'react'` import would pull a second React copy into the
 *     plugin bundle.
 */

import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(HERE, '..')
const read = (p: string) => readFileSync(resolve(ROOT, p), 'utf-8')

describe('client panel rebuild', () => {
  it('uses only DSH alias tokens for custom properties', () => {
    const css = read('src/client/styles.ts')
    const customProps = [...css.matchAll(/--[a-z0-9-]+/g)].map((m) => m[0])
    const nonDsh = customProps.filter((p) => !p.startsWith('--dsw-'))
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
  })

  // Per the DSH plugin contract, a frame-wide floating surface belongs in the
  // `shell.overlay` list slot (replaceRisk none, additive); `sidebar.footer.action`
  // is only for a small inline action. The trigger stays in the footer seat, the
  // sheet moves to the overlay, and the two share one store.
  it('registers the sheet in shell.overlay and keeps the trigger in the footer seat', () => {
    const entry = read('src/client/index.ts')
    expect(entry).toContain("'shell.overlay'")
    expect(entry).toContain("'sidebar.footer.action'")
    expect(entry).toContain("'settings.section'")
    expect(entry).toContain("label: '记忆系统'")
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

// ── The badge: "可更新", and the click that opens the panel ─────────
//
// No renderer here either, so what is pinned is the wiring that a component
// test would otherwise catch: the label is drawn from `updateBadge`, while the
// footer click only opens/closes the panel. Installation belongs to the explicit
// action in the panel header.
describe('sidebar update badge', () => {
  const panel = read('src/client/Panel.tsx')
  /** Strip comments: a mention in prose must not satisfy a wiring assertion. */
  const code = panel.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
  const trigger = code.slice(code.indexOf('export function MemoryTrigger'))

  it('labels the trigger from updateBadge instead of the 6px dot alone', () => {
    expect(code).toContain('updateBadge(notice, progress)')
    expect(code).toContain('badge.label')
    expect(code).toContain('dsh-memory-badge')
  })

  it('only opens or closes the panel from the footer trigger', () => {
    const click = /onClick:\s*function\s*\(\)\s*\{([\s\S]*?)\n    \}/.exec(trigger)?.[1] ?? ''
    expect(click, 'click handler must be readable').not.toBe('')
    expect(click).toContain('setOpen(true)')
    expect(click).toContain('setOpen(false)')
    expect(click).not.toContain('runUpdate()')
  })

  it('prints the install phase under the console, not just the offer', () => {
    // "有新版本" left on screen after a failed install is the panel contradicting
    // what the user just watched happen.
    expect(code).toContain('updateLine(notice, progress)')
  })

  it('uses the phase-aware badge for the sidebar dot', () => {
    expect(trigger).toContain('hasUpdate: badge.installs')
    expect(trigger).not.toContain('hasUpdate: data?.updateAvailable === true')
  })

  it('styles the badge, and only widens the trigger in the row seat', () => {
    // The rail seat is a 36px square: four characters there would wrap or push
    // the neighbouring actions aside, so the label is drawn for `wide` only.
    const css = read('src/client/styles.ts')
    expect(css).toMatch(/\.dsh-memory-badge\s*\{/)
    expect(css).toMatch(/\.dsh-memory-trigger\[data-wide="row"\]\s*\{[^}]*width:\s*auto/)
    expect(code).toContain('wide && badge.label !== null')
  })
})

describe('conflict decisions', () => {
  it('requires an explicit confirmation before writing a ruling', () => {
    const console = read('src/client/Console.tsx')
    expect(console).toContain('function ConflictConfirm')
    expect(console).toContain("role: 'dialog'")
    expect(console).toContain('这会移除当前记忆并写入来提交')
    expect(console).toContain('onClick: function () { askRule(it.key, c.value) }')
  })
})

describe('panel action states', () => {
  it('offers a settings retry and guards save completion after unmount', () => {
    const panel = read('src/client/Panel.tsx')
    expect(panel).toContain('function retryLoad()')
    expect(panel).toContain('onClick: retryLoad')
    expect(panel).toContain('savingRef.current')
    expect(panel).toContain('if (!aliveRef.current) return')
    expect(panel).toContain('暂无可编辑的设置。')
  })
})
