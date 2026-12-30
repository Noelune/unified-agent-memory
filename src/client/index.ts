/**
 * dsh-unified-agent-memory — browser half entry.
 *
 * A DSH client module is a Cordis plugin: the ModuleLoader factory must return
 * `{ name, inject, apply }`, and the client runtime registers it with
 * `registry.plugin()`. Anything that only runs for its side effects at module
 * evaluation time exports no `apply`, so the loader rejects it with
 * `invalid plugin, expect function or object with an "apply" method`.
 *
 * UI is contributed through the `slots` service — this module takes the
 * additive `sidebar.footer.action` seat beside Settings and renders the memory
 * status trigger there. Per the client contract, no `window` globals or
 * hard-coded product DOM are touched; the component owns its own styles.
 *
 * Read-only: no memory content is displayed.
 *
 * @module src/client/index
 */

import type { Context } from '@deepseek-ai/cordis'
import { clearBridgeContext, setBridgeContext } from './agent-bridge.ts'
import { MemoryOverlay, MemoryTrigger } from './Panel.tsx'
import { SettingsCard } from './SettingsCard.tsx'
import { NS } from './settings.ts'
import { SETTINGS_SECTION, SETTINGS_SECTION_ID, SETTINGS_SLOT, settingsScopeOf } from './settings-host.ts'

export const name = 'dsh-unified-agent-memory'

/**
 * Required client services.
 *
 * `slots` owns every UI extension point. It is injected rather than read off
 * the global realm so the module also loads cleanly in hosts without a
 * sidebar (headless / mobile shells) — see the guard in {@link apply}.
 */
export const inject: readonly string[] = ['slots']

/**
 * Small inline action beside Settings. Per the DSH plugin contract this seat
 * is only for a compact entry point, which is exactly what the trigger is.
 */
const TRIGGER_SLOT = 'sidebar.footer.action'

/**
 * Frame-wide floating layer, above every column and outside their scroll
 * containers. A `list` slot with `replaceRisk: none`, so a fresh id is added
 * beside the shipped entries. This — not the inline action seat — is where a
 * 380px floating sheet belongs.
 */
const OVERLAY_SLOT = 'shell.overlay'

/** Registrant id within the footer slot; keeps the seat stable across reloads. */
const SEAT_ID = 'dsh-unified-agent-memory'

/** Distinct cell key in the overlay; a fresh id never replaces a shipped entry. */
const OVERLAY_ID = 'dsh-unified-agent-memory-sheet'

type SettingsEntry = (
  | { name: typeof SETTINGS_SLOT; key: string; locale: string }
  | { name: typeof SETTINGS_SECTION; id: string; label: string; order: number }
) & { inject: () => { settingsScope: ReturnType<typeof settingsScopeOf> } }

/** Minimal shape of the client `slots` service used here. */
interface SlotsService {
  spec?(name: string): unknown
  /** Defer registration until the slot exists, disposing it with the plugin. */
  inject(name: string, callback: () => void | (() => void)): unknown
  /** Occupy a seat with a component; returns the disposer. */
  register(entry: { name: string; id: string } | SettingsEntry, component: unknown): () => void
}

// ── Plugin entry ────────────────────────────────────────────────────

export function apply(ctx: Context): void {
  const slots = (ctx as unknown as { slots?: SlotsService }).slots
  // No slot registry in this host (e.g. a headless or non-sidebar shell):
  // the plugin still loads, it just contributes no client UI.
  if (!slots) return

  // Kept for the pending queue's hand-off: `sessions` is read lazily off this
  // context at click time (see agent-bridge), because declaring it in `inject`
  // would make a host without it fail the whole module.
  setBridgeContext(ctx)
  // Release it on unload so a reload cannot post into a dead context. Guarded
  // rather than assumed: `effect` belongs to the full Cordis context, and the
  // minimal harness this module is contract-tested against passes `{ slots }`.
  const effect = (ctx as unknown as { effect?: (fn: () => () => void, label: string) => unknown }).effect
  if (typeof effect === 'function') {
    effect.call(ctx, function () { return clearBridgeContext }, 'memory: agent bridge')
  }

  slots.inject(TRIGGER_SLOT, () => slots.register(
    { name: TRIGGER_SLOT, id: SEAT_ID },
    MemoryTrigger,
  ))

  slots.inject(OVERLAY_SLOT, () => slots.register(
    { name: OVERLAY_SLOT, id: OVERLAY_ID },
    MemoryOverlay,
  ))

  const inject = () => ({ settingsScope: settingsScopeOf(ctx) })
  const entry: SettingsEntry = slots.spec?.(SETTINGS_SLOT)
    ? { name: SETTINGS_SLOT, key: NS, locale: NS, inject }
    : { name: SETTINGS_SECTION, id: SETTINGS_SECTION_ID, label: '记忆系统', order: 35, inject }
  slots.inject(entry.name, () => slots.register(entry, SettingsCard))
}
