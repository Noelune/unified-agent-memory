/**
 * dsh-unified-agent-memory — browser half styles (CSS-in-JS).
 *
 * Every colour is a DSH alias token (--dsw-*) so the panel tracks
 * the host theme instead of hard-coding colours. Each mount owns its own
 * <style> tag, so the rail and the wide sidebar can render simultaneously
 * without disposing each other's stylesheet.
 *
 * @module src/client/styles
 */

const tone = {
  base: 'var(--dsw-alias-bg-base)',
  surface: 'var(--dsw-alias-bg-layer-1)',
  raised: 'var(--dsw-alias-bg-layer-2)',
  selected: 'var(--dsw-alias-bg-layer-3)',
  edge: 'var(--dsw-alias-border-l2)',
  primary: 'var(--dsw-alias-label-primary)',
  muted: 'var(--dsw-alias-label-secondary)',
  accent: 'var(--dsw-alias-brand-primary)',
  hover: 'var(--dsw-alias-interactive-bg-hover)',
  active: 'var(--dsw-alias-interactive-bg-active)',
  warning: 'var(--dsw-alias-state-warn-secondary)',
  error: 'var(--dsw-alias-state-error-primary)',
}
const secondaryInk = `color-mix(in srgb, ${tone.primary} 40%, ${tone.muted})`
const controlEdge = `color-mix(in srgb, ${tone.muted} 62%, ${tone.raised})`
const accentInk = `color-mix(in srgb, ${tone.accent} 65%, ${tone.primary})`
const warningEdge = `color-mix(in srgb, ${tone.warning} 70%, ${tone.primary})`
const errorEdge = `color-mix(in srgb, ${tone.error} 78%, ${tone.primary})`
const progressStart = `color-mix(in oklch, ${tone.accent} 76%, ${tone.error})`
const groove = `color-mix(in srgb, ${tone.base} 84%, ${tone.raised})`
const shade = `color-mix(in srgb, ${tone.base} 58%, ${tone.edge} 36%)`
const highlight = `inset 0 1px 0 color-mix(in srgb, ${tone.primary} 5%, ${tone.selected} 20%)`
const contact = `0 2px 4px -1px ${shade}`
const insetTrack = `inset 0 1px 3px ${shade}, 0 1px 0 ${tone.hover}`
const divider = '1px solid var(--dsw-alias-border-l1)'
const focusRing = `2px solid ${accentInk}`
const ease = '180ms cubic-bezier(.2, .75, .25, 1)'

function chipTone(tint: string) {
  return `
    border-color: color-mix(in srgb, ${tint} 20%, ${tone.edge});
    background: color-mix(in srgb, ${tint} 10%, ${tone.surface});
    color: ${tone.primary};
  `
}

const type = {
  state: 'font-size: 26px; line-height: 34px; font-weight: 650;',
  section: 'font-size: 17px; line-height: 24px; font-weight: 650;',
  finding: 'font-size: 16px; line-height: 24px; font-weight: 500;',
  label: 'font-size: 14px; line-height: 22px; font-weight: 600;',
  body: 'font-size: 14px; line-height: 22px; font-weight: 400;',
  reading: 'font-size: 13px; line-height: 20px; font-weight: 500;',
  note: 'font-size: 12px; line-height: 18px; font-weight: 400;',
}

const panelType = {
  ...type,
  section: 'font-size: 15px; line-height: 22px; font-weight: 620;',
  finding: 'font-size: 15px; line-height: 22px; font-weight: 500;',
  label: 'font-size: 13px; line-height: 20px; font-weight: 600;',
  body: 'font-size: 14px; line-height: 21px; font-weight: 400;',
}

const space = {
  tight: '4px',
  related: '8px',
  inset: '12px',
  field: '16px',
  figure: '20px',
}

export const PANEL_CSS = `
.dsh-memory-settings {
  font-family: inherit; ${type.body}
  font-variant-numeric: tabular-nums; letter-spacing: 0;
  line-break: strict; overflow-wrap: anywhere;
  color: ${tone.primary};
}
:where(.dsh-memory-sheet, .dsh-memory-settings) * {
  box-sizing: border-box; min-inline-size: 0;
}
.dsh-memory-icon, .dsh-memory-mark { display: block; flex: none; pointer-events: none; }
:is(.dsh-memory-sheet, .dsh-memory-settings) :where(button, input, select) {
  appearance: none; font: inherit; font-family: inherit; letter-spacing: inherit;
  font-variant-numeric: tabular-nums; color: inherit; margin: 0;
}
:is(.dsh-memory-sheet, .dsh-memory-settings) input { caret-color: ${tone.accent}; }
:is(.dsh-memory-sheet, .dsh-memory-settings) ::selection { background: color-mix(in srgb, ${tone.accent} 28%, ${tone.surface}); }
.dsh-memory-sheet :is(button, input, select):disabled,
.dsh-memory-settings :is(button, input, select):disabled {
  opacity: 1; -webkit-text-fill-color: currentColor;
}
.dsh-memory-trigger:focus-visible,
:is(.dsh-memory-sheet, .dsh-memory-settings) :is(button, input, select, summary, [tabindex]):focus-visible {
  outline: ${focusRing}; outline-offset: 2px; scroll-margin-block: ${space.tight};
}
.dsh-memory-trigger {
  appearance: none; box-sizing: border-box; width: 44px; height: 44px;
  color: ${tone.muted};
  cursor: pointer; background: none; border: none;
  border-radius: 22px; flex: none;
  justify-content: center; align-items: center;
  padding: 0 6px; gap: 6px;
  font-family: inherit; ${panelType.reading}
  display: inline-flex;
}
.dsh-memory-trigger:hover:not(:disabled) {
  background: ${tone.hover};
  color: ${tone.primary};
}
.dsh-memory-trigger[data-open="true"] {
  background: ${tone.active};
  color: ${tone.primary};
}
.dsh-memory-trigger[data-wide="row"] {
  width: auto; min-width: 44px; gap: 6px; white-space: nowrap;
}
/* shell.overlay is a click-through floating layer: entries must opt back into
   pointer events or every click falls through to the app underneath. The
   wrapper is transparent and only the sheet inside it is interactive. */
.dsh-memory-layer {
  pointer-events: none;
}
.dsh-memory-sheet {
  --obs-gutter: 16px;
  /* Frame-wide overlay cell: anchored to the viewport corner so it can never
     grow out of the screen, and clamped to the viewport on small windows. */
  position: fixed; z-index: 1000;
  bottom: 12px; left: 12px;
  pointer-events: auto;
  box-sizing: border-box; width: min(380px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; scroll-padding-bottom: 4px;
  container: obs-body / inline-size;
  font-family: inherit; ${panelType.body}
  font-variant-numeric: tabular-nums; letter-spacing: 0;
  line-break: strict; overflow-wrap: anywhere;
  color: ${tone.primary};
  background: ${tone.surface};
  border: 1px solid var(--dsw-alias-border-l2);
  border-radius: 21px;
  box-shadow: ${highlight}, ${contact}, var(--dsw-shadow-lv2);
  padding: 0 var(--obs-gutter);
  display: flex; flex-direction: column;
}
.dsh-memory-head {
  position: sticky; top: 0; z-index: 2;
  display: grid; flex: none; align-items: center; grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 2px 11px; padding: 17px var(--obs-gutter) 14px; margin-inline: calc(0px - var(--obs-gutter));
  background: linear-gradient(${tone.surface}, ${tone.surface}), ${tone.base}; box-shadow: ${highlight};
}
.dsh-memory-head .dsh-memory-mark { height: 34px; }
.dsh-memory-head-info { display: grid; gap: 2px; }
.dsh-memory-head .dsh-memory-settings-error { grid-column: 1 / -1; }
.dsh-memory-head-actions {
  display: flex; align-items: center; gap: 3px; grid-column: 3; grid-row: 1;
}
.dsh-memory-title {
  margin: 0; ${type.section} color: ${tone.primary};
}
.dsh-memory-head-actions :is(.dsh-memory-search-link, .dsh-memory-settings-action) {
  display: grid; place-items: center; width: 33px; height: 33px; padding: 0;
  border: 0; border-radius: 9px; background: none; color: ${tone.muted}; cursor: pointer;
}
.dsh-memory-head-actions button:hover:not(:disabled) {
  background: ${tone.hover}; color: ${tone.primary};
}
.dsh-memory-head-actions button:disabled { opacity: .5; cursor: default; }
.dsh-memory-head-actions button[aria-expanded='true'],
.dsh-memory-head-actions button:active:not(:disabled), .dsh-memory-console .dsh-memory-action:active:not(:disabled) {
  background: ${tone.active}; color: ${tone.primary};
}
.dsh-memory-nav {
  position: relative; isolation: isolate; display: grid; grid-column: 1 / -1; min-width: 0;
  grid-template-columns: 24% 24% 18% 34%; margin-top: 13px; padding: 3px;
  border: ${divider}; border-radius: 28px;
  background: color-mix(in srgb, ${tone.base} 78%, ${tone.surface}); box-shadow: ${insetTrack};
}
.dsh-memory-nav::after {
  content: ''; position: absolute; grid-area: 1 / 1 / 2 / -1; box-sizing: border-box; pointer-events: none;
  inset-block: 0; inset-inline-start: 0%; width: 24%; z-index: -1;
  border: 1px solid ${tone.edge}; border-radius: 24px; background: ${tone.selected}; box-shadow: ${highlight}, ${contact};
}
body:not([data-ds-dark-theme]) .dsh-memory-nav {
  background: color-mix(in srgb, ${tone.primary} 10%, ${tone.base});
}
body:not([data-ds-dark-theme]) .dsh-memory-nav::after {
  border-color: color-mix(in srgb, ${tone.muted} 76%, ${tone.selected});
  box-shadow: ${highlight}, 0 2px 4px -1px color-mix(in srgb, ${tone.primary} 20%, ${tone.edge} 35%);
}
.dsh-memory-sheet[data-page='activity'] .dsh-memory-nav::after { inset-inline-start: 24%; }
.dsh-memory-sheet[data-page='library'] .dsh-memory-nav::after { inset-inline-start: 48%; width: 18%; }
.dsh-memory-sheet[data-page='runtime'] .dsh-memory-nav::after { inset-inline-start: 66%; width: 34%; }
.dsh-memory-nav-tab {
  display: flex; align-items: center; justify-content: center; gap: 6px; min-height: 32px; padding: 0;
  border: 0; border-radius: 24px; background: none; color: ${tone.muted}; cursor: pointer;
  ${panelType.reading} text-align: center; white-space: normal; overflow-wrap: anywhere;
}
.dsh-memory-nav-tab[aria-selected='false']:hover {
  background: ${tone.hover}; color: ${tone.primary};
}
.dsh-memory-nav-tab[aria-selected='true'] { color: ${tone.primary}; font-weight: 600; }
.dsh-memory-nav-tab:active { background: ${tone.active}; }
.dsh-memory-sheet .dsh-memory-nav-tab:focus-visible { outline-offset: -2px; }
.dsh-memory-panel-body {
  flex: none; min-width: 0; min-height: min(164px, 75vh);
}
.dsh-memory-page-panel { min-width: 0; overflow-wrap: anywhere; }
.dsh-memory-page-panel time { display: inline-block; max-width: 100%; white-space: nowrap; }
.dsh-memory-note {
  /* secondary, not tertiary: on a light-theme card the tertiary token resolves
     to a value that is 3.71:1 here — below AA. secondary clears it (5.80:1).
     See the light-theme contrast block in test/client-console. */
  margin: 0; color: var(--dsw-alias-label-secondary); ${panelType.note}
}
.dsh-memory-mode-note {
  margin: 0 0 10px; padding: 8px 12px; border: 1px solid color-mix(in srgb, ${warningEdge} 46%, ${tone.edge});
  border-radius: 9px; background: color-mix(in srgb, ${tone.warning} 7%, ${tone.raised});
  color: ${secondaryInk}; ${panelType.note}
}

/* ── Console ──────────────────────────────────────────────────────── */
.dsh-memory-console {
  display: flex; flex-direction: column; min-width: 0; min-height: 0;
}
.dsh-memory-search-surface { padding-bottom: ${space.related}; }
.dsh-memory-sheet[data-search-open='false'] .dsh-memory-search-surface { display: none; }
:where(.dsh-memory-console) button {
  box-sizing: border-box; min-height: 32px; max-width: 100%;
}
.dsh-memory-item .dsh-memory-action, .dsh-memory-reason-toggle, .dsh-memory-disclosure {
  box-sizing: border-box; min-width: 44px; min-height: 44px;
}
.dsh-memory-pane {
  padding-bottom: ${space.related};
}
.dsh-memory-search {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: ${space.related}; margin: 2px 0 10px;
}
.dsh-memory-bar {
  display: flex; flex-wrap: wrap; align-items: center; gap: ${space.related}; min-height: 40px;
  padding: 2px ${space.tight} 2px ${space.inset};
  background: ${groove}; box-shadow: ${insetTrack};
  border: 1px solid ${controlEdge}; border-radius: 12px;
}
.dsh-memory-bar:focus-within { border-color: ${accentInk}; }
.dsh-memory-bar:has(input:focus-visible) {
  outline: ${focusRing}; outline-offset: 2px;
}
.dsh-memory-sheet .dsh-memory-bar:has(input:focus-visible) .dsh-memory-search-input { outline: none; }
.dsh-memory-bar .dsh-memory-icon { color: ${tone.muted}; }
.dsh-memory-search[data-active='true'] .dsh-memory-icon, .dsh-memory-bar:focus-within .dsh-memory-icon { color: ${accentInk}; }
.dsh-memory-search-input {
  flex: 1 1 8em; min-width: 0; min-height: 32px; padding: 0; background: none; border: none;
  color: ${tone.primary}; caret-color: ${accentInk};
}
.dsh-memory-search-input::placeholder {
  color: ${tone.muted}; opacity: 1;
}
.dsh-memory-search-scope {
  padding-inline: ${space.tight}; ${panelType.note} color: ${tone.muted};
}
.dsh-memory-card {
  border: 1px solid var(--dsw-alias-border-l2);
  display: flex; flex-direction: column; min-width: 0; gap: ${space.related};
  border-radius: 12px; background: ${tone.raised}; box-shadow: ${highlight}, ${contact};
  padding: ${space.inset};
}
.dsh-memory-sync {
  ${panelType.note} color: ${tone.muted}; word-break: keep-all;
}
.dsh-memory-overview { display: flex; flex-direction: column; gap: 10px; padding-bottom: ${space.field}; }
.dsh-memory-overview h4 { margin: 0; text-wrap: balance; }
.dsh-memory-now-label, .dsh-memory-conclusion h4 { ${panelType.label} color: ${tone.muted}; }
.dsh-memory-now, .dsh-memory-health { padding: 13px var(--obs-gutter) 15px; }
.dsh-memory-now, .dsh-memory-health, .dsh-memory-recovery > details, .dsh-memory-settings-main {
  border: 1px solid ${tone.edge}; border-radius: 15px;
  background: linear-gradient(145deg, color-mix(in srgb, ${tone.selected} 76%, ${tone.raised}), ${tone.raised} 68%);
  box-shadow: ${highlight}, ${contact}, 0 9px 18px -9px ${shade};
}
.dsh-memory-conclusion, .dsh-memory-sources, .dsh-memory-recovery > .dsh-memory-quiet {
  padding: 11px var(--obs-gutter) 12px; border: ${divider}; border-radius: 12px;
  background: color-mix(in srgb, ${tone.raised} 70%, ${tone.surface});
  box-shadow: ${highlight}, 0 2px 4px -3px ${shade};
}
.dsh-memory-conclusion p { margin: 5px 0 0; font-weight: 500; color: ${tone.primary}; text-wrap: pretty; }
.dsh-memory-conclusion[data-unknown='true'] p { font-weight: 400; color: ${secondaryInk}; }
.dsh-memory-recent { margin-top: ${space.related}; }
.dsh-memory-recent-head h4 { ${panelType.section} color: ${tone.primary}; }
.dsh-memory-page-link {
  display: flex; align-items: center; justify-content: center; gap: 7px;
  align-self: stretch; min-height: 37px; padding: ${space.tight} ${space.related};
  border: ${divider}; border-radius: 10px; background: ${tone.raised}; box-shadow: ${highlight}, ${contact};
  color: ${tone.muted}; cursor: pointer; ${panelType.reading}
}
.dsh-memory-page-link:hover { background: ${tone.selected}; color: ${tone.primary}; }
.dsh-memory-page-link:active { background: ${tone.active}; box-shadow: ${insetTrack}; }
.dsh-memory-load-older { margin-bottom: 10px; }
.dsh-memory-load-error { margin: 0 0 10px; color: var(--dsw-alias-state-error-primary); ${panelType.note} }
.dsh-memory-activity-page {
  display: flex; flex-direction: column; gap: ${space.field}; padding-bottom: ${space.figure};
}
.dsh-memory-activity-notices {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: ${space.tight} ${space.inset};
  margin: 0; padding: 7px ${space.inset}; border: ${divider}; border-radius: 9px;
  background: ${tone.raised}; color: ${secondaryInk}; ${panelType.note}
}
.dsh-memory-activity-notices[data-warning='true'] {
  border-color: color-mix(in srgb, ${warningEdge} 38%, ${tone.edge});
  background: color-mix(in srgb, ${tone.warning} 6%, ${tone.raised}); color: ${tone.primary};
}
.dsh-memory-activity-notices span { word-break: keep-all; }
.dsh-memory-activity-section { min-width: 0; }
.dsh-memory-activity-section + .dsh-memory-activity-section {
  padding-top: ${space.field}; border-top: ${divider};
}
.dsh-memory-activity-head {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: ${space.tight} ${space.related}; margin-bottom: 6px;
}
.dsh-memory-activity-head h4 { margin: 0; ${type.section} color: ${tone.primary}; }
.dsh-memory-activity-count { ${panelType.note} color: ${tone.muted}; word-break: keep-all; }
.dsh-memory-activity-count strong { ${panelType.label} color: ${tone.primary}; }
.dsh-memory-activity-section .dsh-memory-quiet {
  padding: ${space.inset} 0 ${space.tight};
}
.dsh-memory-activity-section .dsh-memory-quiet strong { ${panelType.body} color: ${secondaryInk}; }
.dsh-memory-now {
  min-height: 112px; display: grid; grid-template-columns: minmax(0, 1fr) 100px;
  align-content: start; gap: 6px ${space.related};
}
.dsh-memory-now h4 { display: grid; gap: 5px; align-self: end; }
.dsh-memory-now-state { display: flex; align-items: center; gap: 11px; ${panelType.state} color: ${tone.primary}; }
.dsh-memory-now-state::before {
  content: ''; flex: none; width: 9px; height: 9px; margin-inline-start: 3px; border-radius: 50%;
  background: ${accentInk}; box-shadow: 0 0 0 4px color-mix(in srgb, ${tone.accent} 15%, ${tone.raised});
}
.dsh-memory-now:is([data-state='unknown'], [data-state='disabled'], [data-state='unconfigured']) .dsh-memory-now-state::before {
  background: ${tone.muted}; box-shadow: 0 0 0 4px ${groove};
}
.dsh-memory-now:is([data-stale='true'], [data-state='stale'], [data-state='degraded'], [data-state='blocked']) .dsh-memory-now-state::before {
  background: ${warningEdge}; box-shadow: 0 0 0 4px color-mix(in srgb, ${tone.warning} 15%, ${tone.raised});
}
.dsh-memory-now:is([data-unavailable='true'], [data-state='error'], [data-state='failed'], [data-state='timeout']) .dsh-memory-now-state::before {
  background: ${errorEdge}; box-shadow: 0 0 0 4px color-mix(in srgb, ${tone.error} 15%, ${tone.raised});
}
.dsh-memory-now-detail {
  display: grid; gap: ${space.tight}; ${panelType.reading} color: ${tone.muted};
}
.dsh-memory-now-action { ${type.label} color: ${tone.primary}; }
.dsh-memory-reason { white-space: pre-line; text-wrap: pretty; }
.dsh-memory-now:is([data-stale='true'], [data-unavailable='true']) .dsh-memory-reason {
  color: ${tone.primary}; text-wrap: balance;
}
.dsh-memory-now:is([data-stale='true'], [data-unavailable='true']) .dsh-memory-now-action {
  ${panelType.reading} color: ${tone.muted};
}
.dsh-memory-now :is(.dsh-memory-dial, .dsh-memory-share-note) {
  grid-column: 2; grid-row: 1 / 3; align-self: center; width: 100%;
}
.dsh-memory-share-note {
  display: grid; gap: 2px; text-align: center; ${panelType.note} color: ${tone.muted};
}
.dsh-memory-share-note strong { ${panelType.section} color: ${tone.primary}; }
.dsh-memory-feedback {
  grid-column: 1 / -1; display: flex; flex-wrap: wrap; align-items: center; gap: ${space.tight} ${space.inset};
  margin-top: 6px; padding-top: ${space.inset}; border-top: ${divider}; ${panelType.note} color: ${secondaryInk};
}
.dsh-memory-feedback .dsh-memory-distribution-track { flex: 1; }
.dsh-memory-feedback strong { margin-inline-start: auto; text-align: end; ${panelType.label} color: ${tone.primary}; }
.dsh-memory-feedback-counts {
  flex: 0 0 100%; display: flex; flex-wrap: wrap; gap: ${space.tight} ${space.inset}; font-variant-numeric: tabular-nums;
}
.dsh-memory-feedback-counts b { ${panelType.section} color: ${tone.primary}; }
.dsh-memory-feedback-counts .dsh-memory-chart-note { flex-basis: 100%; }
.dsh-memory-now .dsh-memory-sync { display: none; grid-column: 1 / -1; }
.dsh-memory-event-meta, .dsh-memory-quiet span {
  ${panelType.note} color: ${tone.muted};
}
.dsh-memory-recent-head {
  display: flex; align-items: center; justify-content: space-between; gap: ${space.related}; min-height: 40px;
}
.dsh-memory-recent-head h4 {
  display: flex; flex-wrap: wrap; align-items: baseline; column-gap: ${space.related}; min-width: 0;
}
.dsh-memory-recent-range { ${type.note} color: ${tone.muted}; word-break: keep-all; }
.dsh-memory-recent-meta > span { display: inline-block; max-width: 100%; }
.dsh-memory-recent-meta > span:last-child { display: block; }
.dsh-memory-reason-toggle {
  display: inline-flex; justify-content: center; align-items: start;
  padding: 0 ${space.tight}; border: 0; border-radius: 6px;
  background: none; color: ${tone.primary}; cursor: pointer; white-space: nowrap;
  text-decoration: underline; text-underline-offset: 3px;
}
.dsh-memory-reason-toggle:hover { background: ${tone.hover}; }
.dsh-memory-reason-toggle:active { background: ${tone.active}; }
.dsh-memory-events, .dsh-memory-anomalies { list-style: none; padding: 0; margin: 0; }
.dsh-memory-recent .dsh-memory-events { margin-top: 6px; }
.dsh-memory-events li {
  display: grid; grid-template-columns: 60px minmax(0, 1fr) fit-content(32%);
  grid-template-areas: 'rail result time' 'rail reason reason';
  grid-template-rows: auto 1fr; align-items: start; gap: 3px 10px; padding-block: 10px;
}
.dsh-memory-event-meta {
  grid-area: rail; align-self: stretch; display: flex; flex-direction: column; align-items: center; gap: 4px;
}
.dsh-memory-events li:not(:last-child) .dsh-memory-event-meta::after {
  content: ''; flex: 1; border-inline-start: 1px solid ${tone.edge}; margin-bottom: -15px;
}
.dsh-memory-event-time {
  grid-area: time; text-align: end; ${panelType.note} line-height: 22px; color: ${tone.muted};
}
.dsh-memory-chip {
  display: inline-flex; align-items: center; justify-content: center; justify-self: start; gap: 4px;
  min-height: 24px; max-width: 100%; padding: 1px 7px; border: ${divider}; border-radius: 7px;
  background: color-mix(in srgb, ${tone.base} 46%, ${tone.raised}); color: ${tone.muted};
  ${panelType.note} font-weight: 550;
}
.dsh-memory-chip-brand { ${chipTone(tone.accent)} }
.dsh-memory-chip-promotion { ${chipTone(progressStart)} }
.dsh-memory-chip-warning { ${chipTone(tone.warning)} }
.dsh-memory-chip-error { ${chipTone(tone.error)} }
.dsh-memory-event-batch { text-align: center; text-wrap: balance; }
.dsh-memory-event-body { grid-area: result; ${panelType.reading} color: ${secondaryInk}; text-wrap: pretty; }
.dsh-memory-event-body > span { display: block; }
.dsh-memory-event-body strong {
  ${panelType.body} font-weight: 600; color: ${tone.primary};
}
.dsh-memory-event-reason {
  grid-area: reason; ${panelType.reading} color: ${tone.muted};
  display: grid; grid-template-columns: minmax(0, 1fr); grid-auto-flow: column; grid-auto-columns: max-content;
  column-gap: ${space.tight}; align-items: start;
}
.dsh-memory-event-reason > span { min-width: 0; white-space: pre-line; }
.dsh-memory-event-reason > span[data-expanded='false'] {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2;
  max-height: 2lh; overflow: hidden;
}
.dsh-memory-runtime-page {
  display: flex; flex-direction: column; gap: ${space.inset}; padding-bottom: ${space.figure};
}
:is(.dsh-memory-runtime-page, .dsh-memory-library-page) > .dsh-memory-page-state {
  padding: ${space.related} ${space.inset}; border-radius: 10px; ${panelType.reading}
  border: 1px solid color-mix(in srgb, ${warningEdge} 38%, ${tone.edge});
  background: color-mix(in srgb, ${tone.warning} 6%, ${tone.raised});
}
.dsh-memory-recovery h4 { margin: 0; ${panelType.section} color: ${tone.primary}; }
.dsh-memory-evidence, details.dsh-memory-setting-group {
  border: 1px solid ${tone.edge}; border-radius: 12px;
  background: color-mix(in srgb, ${tone.raised} 68%, ${tone.surface}); box-shadow: ${highlight}, ${contact};
}
.dsh-memory-disclosure {
  display: grid; grid-template-columns: minmax(0, 1fr) ${space.figure};
  align-items: center; gap: ${space.tight} ${space.related}; padding: ${space.inset} var(--obs-gutter, ${space.field});
  list-style: none; border-radius: inherit; cursor: pointer; ${type.label} color: ${tone.primary};
}
.dsh-memory-disclosure::-webkit-details-marker { display: none; }
.dsh-memory-disclosure > .dsh-memory-icon {
  grid-area: 1 / -2; justify-self: center; color: ${tone.muted};
}
details[open] > .dsh-memory-disclosure { border-bottom-left-radius: 0; border-bottom-right-radius: 0; }
details[open] > .dsh-memory-disclosure > .dsh-memory-icon { transform: rotate(90deg); }
.dsh-memory-disclosure:hover { background: ${tone.hover}; }
.dsh-memory-disclosure:active { background: ${tone.active}; }
.dsh-memory-disclosure:is(:hover, :active, :focus-visible) > .dsh-memory-icon { color: ${tone.primary}; }
.dsh-memory-disclosure-copy { display: grid; gap: ${space.related}; }
.dsh-memory-disclosure strong, .dsh-memory-settings-head h4 {
  display: flex; align-items: center; gap: ${space.related};
}
.dsh-memory-disclosure strong { ${panelType.section} }
.dsh-memory-disclosure strong .dsh-memory-icon, .dsh-memory-settings-head .dsh-memory-icon { color: ${accentInk}; }
.dsh-memory-recovery strong .dsh-memory-icon { color: ${warningEdge}; }
.dsh-memory-anomaly-lead { ${type.finding} text-wrap: pretty; }
.dsh-memory-anomaly-lead .dsh-memory-chip { vertical-align: middle; }
.dsh-memory-anomalies, .dsh-memory-runtime-group { margin-inline: var(--obs-gutter); }
.dsh-memory-anomalies li, .dsh-memory-runtime-group {
  border-top: ${divider}; padding-block: ${space.inset};
}
.dsh-memory-anomalies strong, .dsh-memory-runtime-group h5 {
  display: block; margin: 0 0 ${space.related}; ${type.label} color: ${tone.primary};
}
.dsh-memory-runtime-page .dsh-memory-facts { gap: 6px; }
.dsh-memory-runtime-page .dsh-memory-facts > div {
  display: grid; grid-template-columns: min(34%, 96px) minmax(0, 1fr); column-gap: ${space.related};
}
.dsh-memory-runtime-page .dsh-memory-facts dt { text-wrap: balance; }
.dsh-memory-runtime-page .dsh-memory-facts dd { white-space: pre-line; }
.dsh-memory-evidence .dsh-memory-note {
  display: grid; gap: ${space.tight}; padding: ${space.inset} var(--obs-gutter); border-top: ${divider};
  background: ${groove}; border-radius: 0 0 11px 11px;
}
.dsh-memory-quiet, .dsh-memory-empty {
  display: grid; grid-template-columns: minmax(0, 1fr); row-gap: ${space.tight};
  padding-block: ${space.tight} ${space.related}; text-wrap: pretty;
}
.dsh-memory-recovery .dsh-memory-quiet span:first-of-type { ${panelType.reading} }
.dsh-memory-quiet strong { color: ${tone.primary}; ${panelType.finding} text-wrap: balance; }
.dsh-memory-empty-title { color: var(--dsw-alias-label-primary); ${panelType.body} }
.dsh-memory-library-page {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: 22px; padding-bottom: ${space.figure};
}
.dsh-memory-page-state {
  margin: 0; padding-block: ${space.inset}; ${panelType.body} color: ${tone.primary}; text-wrap: pretty;
}
.dsh-memory-longterm-block {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: ${space.related}; min-width: 0;
}
.dsh-memory-longterm-head {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: ${space.tight} ${space.related};
}
.dsh-memory-longterm-head h4 { margin: 0; ${panelType.section} color: ${tone.primary}; }
.dsh-memory-chart-conclusion {
  min-width: 0; margin: 0; ${panelType.reading} color: ${tone.primary}; text-wrap: pretty;
}
.dsh-memory-chart-conclusion > span { display: inline-block; max-width: 100%; }
.dsh-memory-backlog, .dsh-memory-chart-note {
  margin: 0; ${panelType.note} color: ${tone.muted};
}
.dsh-memory-backlog {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px ${space.related};
}
.dsh-memory-backlog span:last-child { color: ${secondaryInk}; font-weight: 550; }
.dsh-memory-composition {
  display: grid; grid-template-columns: 42% minmax(0, 1fr); align-items: center;
  gap: ${space.inset} ${space.field}; margin-top: ${space.tight};
}
.dsh-memory-composition .dsh-memory-dial { width: 100%; }
.dsh-memory-composition .dsh-memory-dial strong { font-size: 26px; line-height: 32px; }
.dsh-memory-composition .dsh-memory-chart-conclusion { grid-column: 1 / -1; }
.dsh-memory-recall { padding-inline: 2px; }
.dsh-memory-recall .dsh-memory-chart-conclusion { color: ${secondaryInk}; }
.dsh-memory-recall-window { display: grid; gap: 2px; padding-top: ${space.related}; border-top: ${divider}; }
.dsh-memory-sources .dsh-memory-longterm-head h4 {
  display: flex; align-items: center; gap: ${space.related}; ${type.label}
}
.dsh-memory-sources-unavailable {
  padding: 1px 7px; border: ${divider}; border-radius: 6px; ${panelType.note} color: ${secondaryInk};
}
.dsh-memory-sources .dsh-memory-chart-note { margin-inline-start: 25px; }
.dsh-memory-dial { position: relative; margin: 0; max-width: 100%; aspect-ratio: 1; }
.dsh-memory-dial svg { display: block; width: 100%; height: 100%; fill: none; }
.dsh-memory-dial figcaption {
  position: absolute; inset: 0; display: grid; place-content: center; text-align: center;
  ${panelType.note} color: ${tone.muted};
}
.dsh-memory-dial strong { display: block; font-size: 22px; line-height: 26px; font-weight: 640; color: ${tone.primary}; }
.dsh-memory-ring-track { stroke: ${groove}; }
.dsh-memory-ring-ticks { stroke: ${tone.muted}; stroke-opacity: .42; }
.dsh-memory-dial [data-category='effective'] { stroke: ${tone.accent}; }
.dsh-memory-dial [data-category='dormant'] { stroke: ${tone.muted}; }
.dsh-memory-dial [data-category='isolated'] { stroke: ${warningEdge}; }
.dsh-memory-dial [data-category='disputed'] { stroke: ${errorEdge}; }
.dsh-memory-distribution {
  display: grid; grid-template-columns: max-content minmax(0, 1fr) max-content;
  gap: 6px ${space.related}; min-width: 0; ${panelType.reading} font-variant-numeric: tabular-nums;
}
.dsh-memory-independent-counts {
  grid-template-columns: max-content minmax(0, 1fr) fit-content(32%); gap: 0 ${space.inset};
}
.dsh-memory-distribution-row {
  display: grid; grid-column: 1 / -1; grid-template-columns: subgrid;
  align-items: center; min-width: 0; min-height: 30px;
}
.dsh-memory-legend-label { display: flex; align-items: center; gap: 6px; color: ${secondaryInk}; }
.dsh-memory-composition .dsh-memory-legend-label::before {
  content: ''; flex: none; width: 7px; height: 7px; border-radius: 50%; background: ${tone.accent};
}
.dsh-memory-composition .dsh-memory-distribution-track { grid-column: 1 / -1; height: 4px; }
.dsh-memory-distribution-track {
  display: block; min-width: 0; height: 6px; border-radius: 4px; background: ${groove}; box-shadow: ${insetTrack};
}
.dsh-memory-distribution-fill {
  display: block; height: 100%; border-radius: inherit; box-shadow: ${highlight};
  background: linear-gradient(90deg, ${progressStart}, ${tone.accent} 58%, ${accentInk});
}
.dsh-memory-distribution-row[data-category='dormant'] .dsh-memory-legend-label::before,
.dsh-memory-distribution-row[data-category='dormant'] .dsh-memory-distribution-fill { background: ${tone.muted}; }
.dsh-memory-distribution-row[data-category='isolated'] .dsh-memory-legend-label::before,
.dsh-memory-distribution-row[data-category='isolated'] .dsh-memory-distribution-fill { background: ${warningEdge}; }
.dsh-memory-distribution-row[data-category='disputed'] .dsh-memory-legend-label::before,
.dsh-memory-distribution-row[data-category='disputed'] .dsh-memory-distribution-fill { background: ${errorEdge}; }
.dsh-memory-distribution-value, .dsh-memory-distribution-share { min-width: 0; text-align: end; }
.dsh-memory-distribution-value { ${panelType.section} }
.dsh-memory-distribution-share, .dsh-memory-distribution-value[data-unknown='true'] { ${panelType.note} color: ${tone.muted}; }
.dsh-memory-independent-counts .dsh-memory-distribution-row { min-height: 39px; }
.dsh-memory-independent-counts .dsh-memory-icon { color: ${tone.muted}; }
.dsh-memory-independent-counts .dsh-memory-distribution-value { grid-column: -2; overflow-wrap: anywhere; }
.dsh-memory-independent-counts .dsh-memory-distribution-value[data-unknown='true'] { grid-column: 2 / -1; }
.dsh-memory-independent-counts .dsh-memory-distribution-track { height: 8px; }
.dsh-memory-count-scale { grid-column: 2 / -1; ${panelType.note} color: ${tone.muted}; }
@media (max-width: 359px) {
  .dsh-memory-sheet { --obs-gutter: 12px; }
}
@media (max-width: 279px) {
  .dsh-memory-sheet { --obs-gutter: 8px; }
}
@media (max-height: 663px) {
  .dsh-memory-events[data-expanded='false'] li:nth-child(n+3) { display: none; }
}
@container obs-body (width < 344px) {
  .dsh-memory-nav-tab { gap: 4px; }
}
@container obs-body (width < 320px) {
  .dsh-memory-head { column-gap: 6px; padding-top: 12px; }
  .dsh-memory-head .dsh-memory-mark { width: 25px; }
  .dsh-memory-head-actions { gap: 0; }
  .dsh-memory-now h4 { align-self: center; }
  .dsh-memory-now :is(.dsh-memory-dial, .dsh-memory-share-note) { grid-row: 1; }
  .dsh-memory-now-detail { grid-column: 1 / -1; }
  .dsh-memory-events li {
    min-height: 84px; grid-template-rows: auto auto 1fr;
    grid-template-columns: 60px minmax(0, 1fr); grid-template-areas: 'rail result' 'rail time' 'rail reason';
  }
  .dsh-memory-event-time { text-align: start; line-height: 18px; }
  .dsh-memory-recent-head { flex-wrap: wrap; row-gap: ${space.tight}; }
  .dsh-memory-recent-head h4 { flex: 1 1 4em; }
  .dsh-memory-events[data-expanded='false'] li:nth-child(n+3) { display: none; }
  .dsh-memory-composition { grid-template-columns: minmax(0, 1fr); }
  .dsh-memory-composition .dsh-memory-dial { width: min(120px, 100%); justify-self: center; }
  .dsh-memory-composition .dsh-memory-distribution { column-gap: ${space.tight}; }
  .dsh-memory-sources .dsh-memory-chart-note { margin-inline-start: 0; }
}
@container obs-body (width < 300px) {
  .dsh-memory-nav { grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: repeat(2, 1fr); border-radius: 20px; }
  .dsh-memory-sheet[data-page] .dsh-memory-nav::after { inset-inline-start: 0; width: 50%; }
  .dsh-memory-sheet:is([data-page='activity'], [data-page='runtime']) .dsh-memory-nav::after { inset-inline-start: 50%; }
  .dsh-memory-sheet:is([data-page='library'], [data-page='runtime']) .dsh-memory-nav::after { grid-row: 2 / 3; }
  .dsh-memory-nav-tab .dsh-memory-icon { display: none; }
}
@media (max-height: 513px) {
  .dsh-memory-events[data-expanded='false'] li:nth-child(n+2) { display: none; }
}
@container obs-body (width < 256px) {
  .dsh-memory-head-info { display: contents; }
  .dsh-memory-head .dsh-memory-sync { grid-column: 2 / -1; }
  .dsh-memory-sheet[data-page='overview'] .dsh-memory-head .dsh-memory-sync { visibility: hidden; }
  .dsh-memory-now .dsh-memory-sync { display: block; }
  .dsh-memory-independent-counts { grid-template-columns: max-content minmax(0, 1fr); gap: ${space.tight} ${space.related}; }
  .dsh-memory-independent-counts .dsh-memory-distribution-track { grid-area: 2 / 1 / 3 / -1; }
  .dsh-memory-independent-counts .dsh-memory-count-scale { grid-column: 1 / -1; }
  .dsh-memory-runtime-page .dsh-memory-facts > div { grid-template-columns: minmax(0, 1fr); row-gap: 0; }
  .dsh-memory-events[data-expanded='false'] li:nth-child(n+2) { display: none; }
}
@media (pointer: coarse) {
  .dsh-memory-head-actions button, .dsh-memory-console .dsh-memory-action, .dsh-memory-search-input {
    min-width: 44px; min-height: 44px;
  }
  .dsh-memory-nav-tab, .dsh-memory-page-link { min-height: 44px; }
}
.dsh-memory-facts {
  display: grid; gap: ${space.tight}; margin: 0; ${panelType.note}
}
.dsh-memory-facts > div { min-width: 0; align-items: baseline; }
.dsh-memory-facts dt { color: var(--dsw-alias-label-secondary); }
.dsh-memory-facts dd { min-width: 0; margin: 0; ${panelType.body} text-wrap: pretty; }
.dsh-memory-sources .dsh-memory-facts {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 9em), 1fr)); column-gap: ${space.related};
}
.dsh-memory-sources .dsh-memory-facts > div {
  display: flex; flex-wrap: wrap; justify-content: space-between; column-gap: ${space.tight};
}
.dsh-memory-sources dd { ${panelType.reading} }
.dsh-memory-cardhead {
  margin: 0; padding-bottom: ${space.related}; border-bottom: ${divider};
  display: flex; flex-wrap: wrap; align-items: baseline; gap: ${space.related};
  ${panelType.section} color: ${tone.primary};
}
.dsh-memory-cardcount {
  margin-left: auto;
  /* secondary for the same reason as .dsh-memory-note: tertiary is below AA
     on the light card. */
  color: var(--dsw-alias-label-secondary); ${panelType.reading}
}
.dsh-memory-rows { display: flex; flex-direction: column; gap: 10px; }
.dsh-memory-item { display: grid; grid-template-columns: minmax(0, 1fr); gap: ${space.related}; }
.dsh-memory-item + .dsh-memory-item { padding-top: 10px; border-top: ${divider}; }
.dsh-memory-body {
  ${panelType.body} color: ${tone.primary};
  white-space: pre-wrap; overflow-wrap: anywhere;
}
.dsh-memory-row {
  display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center;
  gap: 2px ${space.related};
}
.dsh-memory-item .dsh-memory-action {
  grid-area: 1 / 2 / 3 / 3; align-self: start; border: ${divider}; border-radius: 10px;
  color: ${tone.primary}; background: ${tone.surface}; box-shadow: ${highlight};
}
.dsh-memory-item .dsh-memory-action[aria-expanded='true'] {
  background: ${tone.active}; color: ${tone.primary}; box-shadow: ${insetTrack};
}
.dsh-memory-rowname {
  min-width: 0; overflow-wrap: anywhere;
  color: ${tone.primary}; ${type.label}
}
.dsh-memory-rowname mark {
  background: color-mix(in srgb, ${tone.accent} 16%, ${tone.raised});
  color: ${tone.primary}; text-decoration: underline; text-decoration-color: ${accentInk}; text-underline-offset: 2px;
  border-radius: 3px; font-weight: 600;
}
.dsh-memory-rowmeta {
  grid-column: 1; min-width: 0; overflow-wrap: anywhere;
  ${panelType.note} color: ${tone.muted};
}
.dsh-memory-action {
  flex: none; color: ${tone.primary}; ${panelType.reading}
  background: none; cursor: pointer; border: 0; border-radius: 8px;
  padding: ${space.tight} ${space.related};
}
.dsh-memory-action:hover:not(:disabled) {
  background: ${tone.hover};
}

.dsh-memory-settings {
  container: obs-settings / inline-size;
  box-sizing: border-box; width: 100%; min-width: 0; max-width: 640px;
  padding: ${space.inset} var(--obs-gutter, min(4%, ${space.figure})) ${space.figure};
  display: flex; flex-direction: column; gap: ${space.inset};
}
.dsh-memory-settings-head {
  display: flex; flex-wrap: wrap; align-items: center; gap: ${space.tight} ${space.related};
}
.dsh-memory-settings-head h4 { margin: 0; ${type.section} color: ${tone.primary}; }
.dsh-memory-settings-head .dsh-memory-action { margin-inline-start: auto; }
.dsh-memory-settings-main {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: ${space.related};
  padding: var(--obs-gutter, ${space.field});
}
.dsh-memory-settings-main p { margin: 0; ${type.reading} color: ${secondaryInk}; text-wrap: pretty; }
.dsh-memory-settings-policy { display: grid; gap: 2px; }
.dsh-memory-settings-policy strong { ${type.section} color: ${tone.primary}; }
.dsh-memory-settings-main .dsh-memory-settings-warning {
  padding: 6px ${space.related}; border-radius: 8px; color: ${tone.primary};
  background: color-mix(in srgb, ${tone.warning} 9%, ${tone.raised});
  border: 1px solid color-mix(in srgb, ${warningEdge} 36%, ${tone.edge});
}
.dsh-memory-settings-main .dsh-memory-setting-group {
  margin-top: ${space.tight}; padding-top: ${space.inset}; border-top: ${divider};
}
.dsh-memory-setting-group h5 { margin: 0 0 ${space.inset}; ${type.label} color: ${tone.primary}; }
.dsh-memory-disclosure .dsh-memory-setting-summary,
.dsh-memory-setting-source, .dsh-memory-setting-restore {
  min-width: 0; color: ${tone.muted}; ${type.note} text-wrap: pretty;
}
.dsh-memory-setting-source[data-overridden='true'] { color: ${secondaryInk}; font-weight: 550; }
.dsh-memory-setting-group[data-edited='true'] .dsh-memory-setting-summary {
  color: color-mix(in srgb, ${tone.accent} 32%, ${tone.primary}); font-weight: 550;
}
.dsh-memory-setting-group[data-invalid='true'] { border-color: ${errorEdge}; }
.dsh-memory-setting-group[data-invalid='true'] .dsh-memory-setting-summary { color: ${tone.primary}; font-weight: 600; }
.dsh-memory-disclosure:is(:hover, :active, :focus-visible) .dsh-memory-setting-summary { color: ${tone.primary}; }
.dsh-memory-setting-group .dsh-memory-disclosure { row-gap: 2px; }
.dsh-memory-setting-group-label, .dsh-memory-setting-summary { grid-column: 1; }
.dsh-memory-setting-group .dsh-memory-disclosure > .dsh-memory-icon { grid-row: 1 / span 2; }
details.dsh-memory-setting-group .dsh-memory-setting-row {
  margin-inline: var(--obs-gutter, ${space.field}); border-top: ${divider}; padding-block: ${space.field};
}
.dsh-memory-setting-row {
  display: grid; grid-template-columns: minmax(0, 1fr); align-items: center;
  gap: 6px ${space.inset};
}
.dsh-memory-settings-main .dsh-memory-setting-row + .dsh-memory-setting-row {
  border-top: ${divider}; margin-top: ${space.field}; padding-top: ${space.field};
}
.dsh-memory-setting-copy, .dsh-memory-setting-restore {
  display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 0 ${space.related};
}
.dsh-memory-setting-label { ${type.label} }
.dsh-memory-setting-hint, .dsh-memory-setting-restore, .dsh-memory-setting-row .dsh-memory-settings-error {
  grid-column: 1 / -1;
}
.dsh-memory-setting-hint {
  font-size: 13px; line-height: 20px; color: ${secondaryInk}; text-wrap: pretty;
}
.dsh-memory-setting-choice { position: relative; min-width: 0; }
.dsh-memory-setting-choice select {
  appearance: none; padding-inline-end: 32px; font-weight: 500; cursor: pointer;
}
.dsh-memory-setting-choice .dsh-memory-icon {
  position: absolute; inset-inline-end: 10px; top: 50%; transform: translateY(-50%) rotate(90deg);
  color: ${tone.muted};
}
.dsh-memory-setting-choice select:disabled + .dsh-memory-icon { opacity: .55; }
.dsh-memory-setting-control {
  display: block; min-width: 0; box-sizing: border-box; width: 100%; min-height: 36px;
  padding: ${space.tight} ${space.inset};
  color: ${tone.primary}; background: ${groove}; box-shadow: ${insetTrack};
  border: 1px solid ${controlEdge}; border-radius: 9px;
}
@media (forced-colors: none) {
  .dsh-memory-setting-control[type='number'] { appearance: textfield; }
  .dsh-memory-setting-control::-webkit-inner-spin-button,
  .dsh-memory-setting-control::-webkit-outer-spin-button { appearance: none; margin: 0; }
}
.dsh-memory-setting-control:enabled:hover { border-color: ${tone.primary}; }
.dsh-memory-setting-control:disabled {
  color: ${tone.muted}; background: none; box-shadow: none; border: ${divider}; cursor: default;
}
.dsh-memory-settings .dsh-memory-setting-control[aria-invalid='true'] { border-color: ${tone.error}; }
.dsh-memory-setting-check { display: flex; align-items: center; gap: ${space.related}; min-height: 36px; }
.dsh-memory-setting-check input {
  display: grid; place-items: center; flex: none; width: 18px; height: 18px; padding: 0;
  border: 1px solid ${controlEdge}; border-radius: 5px; background: ${groove}; box-shadow: ${insetTrack};
}
.dsh-memory-setting-check input:checked {
  border-color: ${accentInk}; background: ${accentInk}; box-shadow: ${highlight};
}
.dsh-memory-setting-check input:checked::after {
  content: ''; width: 5px; height: 9px; border: solid ${tone.base}; border-width: 0 2px 2px 0;
  transform: translateY(-1px) rotate(45deg);
}
.dsh-memory-setting-check input:enabled:hover { border-color: ${tone.primary}; }
.dsh-memory-setting-check input:disabled { opacity: .55; }
.dsh-memory-setting-check:has(:enabled), .dsh-memory-setting-check input:enabled { cursor: pointer; }
.dsh-memory-setting-check:has(:disabled) { color: ${tone.muted}; }
.dsh-memory-settings button { box-sizing: border-box; min-height: 36px; max-width: 100%; }
.dsh-memory-settings .dsh-memory-action:active:not(:disabled) { background: ${tone.active}; }
.dsh-memory-settings .dsh-memory-setting-reset {
  margin-inline-start: auto; border: none; background: none; color: ${tone.primary}; cursor: pointer;
  padding: ${space.tight} 0; ${type.reading} text-decoration: underline; text-underline-offset: 3px;
}
.dsh-memory-setting-reset:enabled:hover { text-decoration-thickness: 2px; }
.dsh-memory-settings .dsh-memory-setting-reset:disabled, .dsh-memory-action:disabled {
  color: ${tone.muted}; text-decoration: none; cursor: default;
}
.dsh-memory-settings-state, .dsh-memory-settings-error, .dsh-memory-settings-notice { margin: 0; }
.dsh-memory-settings > p { text-wrap: pretty; }
.dsh-memory-settings-error, .dsh-memory-settings-notice {
  padding: ${space.related} ${space.inset}; border: 1px solid ${tone.edge}; border-radius: 9px;
  background: ${tone.raised}; color: ${tone.primary}; ${type.reading}
}
.dsh-memory-settings-error { border-color: ${errorEdge}; }
.dsh-memory-settings-notice { box-shadow: ${highlight}; }
.dsh-memory-settings-actions:not(:empty) {
  display: flex; flex-wrap: wrap; justify-content: flex-end; gap: ${space.related};
  padding-top: ${space.tight};
}
.dsh-memory-settings-actions:empty { display: none; }
.dsh-memory-settings .dsh-memory-settings-save {
  padding: ${space.tight} ${space.field}; border: 1px solid ${tone.edge}; border-radius: 9px;
  color: ${tone.raised}; background: ${tone.primary}; font-weight: 500; cursor: pointer;
  box-shadow: ${highlight}, ${contact};
}
.dsh-memory-settings-save:enabled:hover:not(:active) { background: ${secondaryInk}; }
.dsh-memory-settings-save:enabled:active { box-shadow: ${insetTrack}; }
.dsh-memory-settings .dsh-memory-settings-save:disabled {
  color: ${tone.muted}; border: ${divider}; background: ${tone.surface}; box-shadow: none; cursor: default;
}
@container obs-settings (width < 320px) {
  .dsh-memory-setting-copy, .dsh-memory-setting-restore {
    flex-direction: column; align-items: flex-start; row-gap: 2px;
  }
  .dsh-memory-settings-actions:not(:empty) {
    flex-direction: column; align-items: stretch;
  }
  .dsh-memory-settings-actions > :is(.dsh-memory-action, .dsh-memory-settings-save) {
    width: 100%;
  }
}
@container obs-settings (width >= 320px) {
  .dsh-memory-setting-row:not(:has(input[type='text'])) {
    grid-template-columns: minmax(0, 1fr) min(54%, 11em);
  }
  .dsh-memory-setting-row:not(:has(input[type='text'])) .dsh-memory-setting-copy {
    flex-direction: column; align-items: flex-start;
  }
}
@container obs-settings (width >= 460px) {
  .dsh-memory-setting-group .dsh-memory-disclosure { grid-template-columns: max-content minmax(0, 1fr) ${space.figure}; }
  .dsh-memory-setting-group .dsh-memory-disclosure > .dsh-memory-icon { grid-row: 1; }
  .dsh-memory-disclosure .dsh-memory-setting-summary { grid-column: 2; text-align: end; }
}
@media (pointer: coarse) {
  .dsh-memory-settings button, .dsh-memory-setting-control, .dsh-memory-setting-check { min-height: 44px; }
}
@media (forced-colors: active) {
  .dsh-memory-settings :is(input, select), .dsh-memory-sheet input { appearance: auto; }
  .dsh-memory-setting-choice select { padding-inline-end: ${space.related}; }
  .dsh-memory-setting-choice .dsh-memory-icon, .dsh-memory-setting-check input:checked::after { display: none; }
  .dsh-memory-nav-tab[aria-selected='true'] { text-decoration: underline; text-underline-offset: 3px; }
  .dsh-memory-distribution-fill { border: 1px solid currentColor; }
}

.dsh-memory-recovery .dsh-memory-quiet span, .dsh-memory-health .dsh-memory-chart-note,
.dsh-memory-settings-state { color: ${secondaryInk}; }

/* ── An opened search hit ───────────────────────────────────────────
   The whole note, not the digest: opening a document is a request to read it.
   The path is printed above it so the note can be taken to an editor. */
.dsh-memory-doc {
  padding: ${space.inset}; border: ${divider}; border-radius: 9px;
  background: ${groove}; box-shadow: ${insetTrack}; line-height: 1.65;
}
.dsh-memory-doc[aria-busy='true'] { color: ${tone.muted}; ${panelType.reading} }
.dsh-memory-docpath {
  display: block; margin-bottom: ${space.related}; padding-bottom: ${space.related};
  border-bottom: ${divider};
  ${panelType.note} color: ${tone.muted}; overflow-wrap: anywhere;
}

.dsh-memory-empty-hint {
  ${panelType.note} color: ${tone.muted}; font-style: normal;
}
.dsh-memory-skeleton { display: flex; flex-direction: column; gap: ${space.related}; }
.dsh-memory-skeleton-row {
  height: 12px; display: block; border-radius: 6px;
  background: var(--dsw-alias-bg-layer-3);
}
.dsh-memory-skeleton-row:nth-child(2) { width: 82%; }
.dsh-memory-skeleton-row:nth-child(3) { width: 64%; }
.dsh-memory-failure {
  /* NEUTRAL fill, error semantics carried by stroke + glyph + label.
     Round 2 filled this banner with the host's translucent
     interactive-bg-hover-danger and painted state-error-primary text on it:
     3.96:1 dark / 4.14:1 light, both under AA body text. A banner is the
     primary information carrier exactly when the user most needs to read it,
     so sub-AA body text is not defensible. The host ships no soft error
     surface token, and that absence is itself the signal — it does not want
     coloured body text on a coloured fill.
     So: bg-layer-3 for the fill, state-error-primary for the 1px stroke and
     the glyph, label-primary for the words. Three carriers of "error"
     (colour, stroke, icon) and a body ratio of 11.57:1 dark / 18.90:1 light
     against the fill. See the error-banner contrast block in
     test/client-console, which resolves these values from the host bundle. */
  background: var(--dsw-alias-bg-layer-3);
  border: 1px solid var(--dsw-alias-state-error-primary);
  color: var(--dsw-alias-label-primary); ${panelType.body}
  display: flex; align-items: center; flex-wrap: wrap; gap: ${space.related};
  padding: ${space.related} ${space.inset}; border-radius: 8px;
}
.dsh-memory-failure-glyph {
  /* The colour carrier that lets the body text stay neutral. Not decorative:
     remove it and the "error" signal drops to the stroke alone. */
  flex: none; line-height: 1;
  color: var(--dsw-alias-state-error-primary);
}
.dsh-memory-failure-text { flex: 1 1 9em; min-width: 0; overflow-wrap: anywhere; }

.dsh-memory-trigger, .dsh-memory-bar,
:is(.dsh-memory-sheet, .dsh-memory-settings) :is(button, input, select, summary) {
  transition: background-color ${ease}, color ${ease}, border-color ${ease}, box-shadow ${ease};
}
.dsh-memory-nav::after { transition: inset-inline-start ${ease}, width ${ease}; }
.dsh-memory-disclosure > .dsh-memory-icon { transition: transform ${ease}, color ${ease}; }
@media (prefers-reduced-motion: reduce) {
  .dsh-memory-trigger, .dsh-memory-bar, .dsh-memory-nav::after, .dsh-memory-disclosure > .dsh-memory-icon,
  :is(.dsh-memory-sheet, .dsh-memory-settings) :is(button, input, select, summary) { transition: none; }
}
`

let styleSeq = 0

export function adoptStyles(): () => void {
  const token = String(++styleSeq)
  const style = document.createElement('style')
  style.textContent = PANEL_CSS
  style.setAttribute('data-dsh-memory', token)
  document.head.appendChild(style)
  return () => {
    const el = document.head.querySelector(`style[data-dsh-memory='${token}']`)
    if (el) el.remove()
  }
}
