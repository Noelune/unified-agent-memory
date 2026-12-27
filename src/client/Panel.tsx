/**
 * dsh-unified-agent-memory — sidebar console shell.
 *
 * Renders a glyph trigger in the sidebar footer that opens a floating sheet.
 * The sheet is the main panel shell around the four-tab {@link Console}; this
 * module owns the chrome around it (trigger, overlay layer, header, update
 * action, click-outside, styles injection).
 *
 * @module src/client/Panel
 */

import { h, useEffect, useRef, useState } from '../deps.ts'
import { Console } from './Console.tsx'
import { loadSettings, sameSettingValue, saveSettings } from './settings.ts'
import type { SettingsField, SettingsKey, SettingsValue } from '../route-settings.ts'
import { adoptStyles } from './styles.ts'
import { runUpdate, setActiveTab, setOpen, useMemoryOpen, useMemoryState, usePanelState, useUpdateProgress } from './store.ts'
import { panelSummary, updateBadge, updateLine, updateNotice } from './view.ts'
import type { PanelTab } from './types.ts'

type Child = ReturnType<typeof h> | string | number | boolean | null | undefined

const triggerRef: { current: HTMLButtonElement | null } = { current: null }

// ── Icon glyph with optional update dot ─────────────────────────────

function MemoryGlyph({ size = 16, hasUpdate = false }: { size?: number; hasUpdate?: boolean }) {
  return h(
    'span',
    { style: { position: 'relative', display: 'inline-flex', width: size, height: size } },
    h(
      'svg',
      {
        width: size, height: size,
        viewBox: '0 0 16 16',
        fill: 'none', stroke: 'currentColor',
        strokeWidth: 1.3, strokeLinecap: 'round', strokeLinejoin: 'round',
        'aria-hidden': 'true',
      },
      h('path', { d: 'M3 2.5h10v3H3z' }),
      h('path', { d: 'M3 8.5h10v3H3z' }),
      h('path', { d: 'M5.5 1.5v2M10.5 1.5v2M5.5 7.5v2M10.5 7.5v2' }),
    ),
    hasUpdate
      ? h('span', {
          style: {
            position: 'absolute', top: '-1px', right: '-2px',
            width: '6px', height: '6px', borderRadius: '50%',
            background: 'var(--dsw-alias-state-error-primary)',
          },
        })
      : null,
  )
}

// ── Sheet ───────────────────────────────────────────────────────────

/**
 * Format a payload field for display, keeping "not reported" visually distinct
 * from a legitimate falsy value (false / 0 / empty string).
 */
function show(v: unknown, fallback = '—'): string {
  if (v === null || v === undefined || v === '') return fallback
  if (typeof v === 'boolean') return v ? 'on' : 'off'
  return String(v)
}

function PanelSummary() {
  const panel = usePanelState()
  const items = panelSummary({
    status: panel.status,
    conflicts: panel.conflicts.list,
    stats: panel.stats,
    doctor: panel.doctor,
  })

  return h('div', { className: 'dsh-memory-summary', 'aria-label': '记忆系统摘要' },
    ...items.map(function (item) {
      return h('button', {
        key: item.key,
        type: 'button',
        className: 'dsh-memory-summary-item',
        'data-tone': item.tone,
        onClick: openSummaryTab(item.tab as PanelTab),
        title: '打开「' + item.label + '」',
      },
        h('span', { className: 'dsh-memory-summary-label' }, item.label),
        h('strong', { className: 'dsh-memory-summary-value' }, item.value),
        h('span', { className: 'dsh-memory-summary-detail' }, item.detail),
      )
    }),
  )
}

function openSummaryTab(tab: PanelTab): () => void {
  return function () { setActiveTab(tab) }
}

type DraftSettings = Record<string, SettingsValue | string>

function settingsGroups(fields: SettingsField[]): Array<{ key: SettingsField['group']; label: string; fields: SettingsField[] }> {
  const groups: Array<{ key: SettingsField['group']; label: string; fields: SettingsField[] }> = [
    { key: 'connection', label: '连接与路径', fields: [] },
    { key: 'lifecycle', label: '写入身份与生命周期', fields: [] },
    { key: 'recall', label: '自动召回', fields: [] },
  ]
  fields.forEach(function (field) {
    const group = groups.find(function (item) { return item.key === field.group })
    if (group) group.fields.push(field)
  })
  return groups
}

function settingInput(
  field: SettingsField,
  disabled: boolean,
  value: SettingsValue | string,
  onChange: (value: SettingsValue | string) => void,
): Child {
  if (field.kind === 'select') {
    const props = {
      disabled,
      className: 'dsh-memory-setting-control',
      value: String(value),
      onChange: function (event: unknown) {
        const target = (event as { target?: { value?: string } }).target
        onChange(String(target?.value ?? ''))
      },
    }
    const options = (field.options ?? []).map(function (option) {
      return h('option', { key: option, value: option }, option)
    })
    return h('select', props, options)
  }
  if (field.kind === 'checkbox') {
    return h('label', { className: 'dsh-memory-setting-check' },
      h('input', {
        disabled,
        type: 'checkbox',
        checked: value === true,
        onChange: function (event: unknown) {
          const target = (event as { target?: { checked?: boolean } }).target
          onChange(target?.checked === true)
        },
      }),
      h('span', null, value === true ? '已开启' : '已关闭'),
    )
  }
  return h('input', {
    disabled,
    className: 'dsh-memory-setting-control',
    type: field.kind === 'number' ? 'number' : 'text',
    value: String(value ?? ''),
    min: field.min,
    max: field.max,
    onChange: function (event: { target?: { value?: string } }) {
      onChange(String(event.target?.value ?? ''))
    },
  })
}

function MemorySettingsSection(props: { onClose?: () => void }): Child {
  const [fields, setFields] = useState<SettingsField[]>([])
  const [draft, setDraft] = useState<DraftSettings>({})
  const [reset, setReset] = useState<Record<string, boolean>>({})
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadNonce, setLoadNonce] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [confirmWrite, setConfirmWrite] = useState(false)
  const aliveRef = useRef(true)
  const savingRef = useRef(false)

  function applySnapshot(next: SettingsField[]): void {
    const values: DraftSettings = {}
    next.forEach(function (field) { values[field.key] = field.value })
    setFields(next)
    setDraft(values)
    setReset({})
    setConfirmWrite(false)
  }

  useEffect(function () {
    aliveRef.current = true
    const controller = new AbortController()
    loadSettings(controller.signal).then(function (result) {
      if (controller.signal.aborted || !aliveRef.current) return
      setLoading(false)
      if (!result.ok) { setError(result.error); return }
      applySnapshot(result.fields)
    })
    return function () {
      controller.abort()
      aliveRef.current = false
    }
  }, [loadNonce])

  function retryLoad(): void {
    if (loading || saving) return
    setLoading(true)
    setError(null)
    setNotice(null)
    setLoadNonce(function (n) { return n + 1 })
  }

  function change(key: string, value: SettingsValue | string): void {
    if (saving) return
    setConfirmWrite(false)
    setDraft(function (previous) { return { ...previous, [key]: value } })
    setReset(function (previous) {
      if (!previous[key]) return previous
      const next = { ...previous }
      delete next[key]
      return next
    })
    setNotice(null)
    setError(null)
  }

  function restore(field: SettingsField): void {
    if (saving) return
    setConfirmWrite(false)
    setDraft(function (previous) { return { ...previous, [field.key]: field.fallback } })
    setReset(function (previous) { return { ...previous, [field.key]: true } })
    setNotice(null)
    setError(null)
  }

  function dirty(): boolean {
    return fields.some(function (field) {
      return Boolean(reset[field.key]) || !sameSettingValue(field, draft[field.key])
    })
  }

  function save(): void {
    if (saving || savingRef.current || !dirty()) return
    const catchup = draft.catchupMode
    if (catchup === 'write' && fields.find(function (field) { return field.key === 'catchupMode' })?.value !== 'write' && !confirmWrite) {
      setConfirmWrite(true)
      setNotice('写入模式会执行生命周期写入；再次点击保存确认。')
      return
    }
    const values: Partial<Record<SettingsKey, SettingsValue | string>> = {}
    const resetKeys: SettingsKey[] = []
    fields.forEach(function (field) {
      if (reset[field.key]) resetKeys.push(field.key)
      else if (!sameSettingValue(field, draft[field.key])) values[field.key] = draft[field.key]
    })
    savingRef.current = true
    setSaving(true)
    setError(null)
    setNotice(null)
    saveSettings(values, resetKeys, confirmWrite).then(function (result) {
      savingRef.current = false
      if (!aliveRef.current) return
      setSaving(false)
      if (!result.ok) { setError(result.error); return }
      applySnapshot(result.fields)
      setNotice('已保存到宿主插件配置。')
    }, function () {
      savingRef.current = false
      if (!aliveRef.current) return
      setSaving(false)
      setError('设置保存失败')
    })
  }

  if (loading) {
    return h('section', { className: 'dsh-memory-settings' },
      h('header', { className: 'dsh-memory-settings-head' },
        props.onClose
          ? h('button', { type: 'button', className: 'dsh-memory-action', onClick: props.onClose }, '返回面板')
          : null,
        h('h4', null, '记忆系统设置'),
      ),
      h('p', { className: 'dsh-memory-settings-state' }, '正在读取有效配置…'),
    )
  }
  if (error && fields.length === 0) {
    return h('section', { className: 'dsh-memory-settings' },
      h('header', { className: 'dsh-memory-settings-head' },
        props.onClose
          ? h('button', { type: 'button', className: 'dsh-memory-action', onClick: props.onClose }, '返回面板')
          : null,
        h('h4', null, '记忆系统设置'),
      ),
      h('p', { className: 'dsh-memory-settings-error' }, error),
      h('button', { type: 'button', className: 'dsh-memory-action', onClick: retryLoad }, '重试'),
    )
  }

  return h('section', { className: 'dsh-memory-settings' },
    h('header', { className: 'dsh-memory-settings-head' },
      props.onClose
        ? h('button', { type: 'button', className: 'dsh-memory-action', onClick: props.onClose }, '返回面板')
        : null,
      h('div', null,
        h('h4', null, '记忆系统设置'),
        h('p', null, '保存目标是宿主插件配置；环境变量和自动值不会被改写。'),
      ),
    ),
    fields.length === 0
      ? h('p', { className: 'dsh-memory-settings-state' }, '暂无可编辑的设置。')
      : null,
    ...settingsGroups(fields).map(function (group) {
      return h('div', { key: group.key, className: 'dsh-memory-setting-group' },
        h('h5', null, group.label),
        ...group.fields.map(function (field) {
          const value = draft[field.key] ?? field.value
          return h('div', { key: field.key, className: 'dsh-memory-setting-row' },
            h('div', { className: 'dsh-memory-setting-copy' },
              h('label', { className: 'dsh-memory-setting-label' }, field.label),
              h('span', { className: 'dsh-memory-setting-source' }, field.source + (field.overridden ? ' · 已覆盖' : '')),
            ),
            settingInput(field, saving, value, function (next) { change(field.key, next) }),
            h('button', {
              type: 'button',
              className: 'dsh-memory-setting-reset',
              disabled: saving || !field.overridden || Boolean(reset[field.key]),
              onClick: restoreSetting(field, restore),
            }, '恢复自动值'),
          )
        }),
      )
    }),
    error ? h('p', { className: 'dsh-memory-settings-error' }, error) : null,
    notice ? h('p', { className: 'dsh-memory-settings-notice' }, notice) : null,
    h('footer', { className: 'dsh-memory-settings-actions' },
      props.onClose
        ? h('button', { type: 'button', className: 'dsh-memory-action', disabled: saving, onClick: props.onClose }, '取消')
        : null,
      h('button', {
        type: 'button',
        className: 'dsh-memory-update-action',
        disabled: saving || !dirty(),
        onClick: save,
      }, saving ? '保存中…' : confirmWrite ? '确认保存' : '保存设置'),
    ),
  )
}

export function MemorySettings() {
  return h(MemorySettingsSection, null)
}

function openSettings(setter: (open: boolean) => void): () => void {
  return function () { setter(true) }
}

function restoreSetting(field: SettingsField, restore: (field: SettingsField) => void): () => void {
  return function () { restore(field) }
}

/**
 * The main panel. Registered as its own occupant of `shell.overlay`, so it
 * reads the shared store rather than receiving props from the trigger.
 *
 * The old read-only KV groups (vault path / pythonPath / corePath) stay out of
 * the panel. Live version state is shown here because
 * it has an explicit update action; health facts remain in {@link Console}.
 */
export function MemoryPanel() {
  const { data, fetchError } = useMemoryState()
  const progress = useUpdateProgress()
  const [settingsOpen, setSettingsOpen] = useState(false)
  const titleRef = useRef<HTMLHeadingElement | null>(null)
  const updateDialog = useRef<HTMLDialogElement | null>(null)
  useEffect(function () { titleRef.current?.focus() }, [])
  // The npm check reports what the registry has; the sheet used to render only
  // the installed version, so "an update exists" was a 6px dot on the sidebar
  // glyph and a tooltip. Someone who never hovered it had no way to learn the
  // number, let alone what to do about it.
  const notice = updateNotice(data?.latestVersion, data?.updateAvailable)
  // The note is the phase's sentence when an install has run, and the notice's
  // own sentence otherwise. See `updateLine` for why the phase wins.
  const line = updateLine(notice, progress)
  const badge = updateBadge(notice, progress)

  return h('section', {
    className: 'dsh-memory-sheet',
    role: 'dialog',
    'aria-label': 'Unified Memory 面板',
    'aria-live': 'polite',
  },
    h('header', { className: 'dsh-memory-head' },
      h('div', { className: 'dsh-memory-head-main' },
        h('h3', { className: 'dsh-memory-title', ref: titleRef, tabIndex: -1 }, 'Unified Memory'),
        h('span', { className: 'dsh-memory-subtitle' }, '记忆系统'),
      ),
      h('div', { className: 'dsh-memory-head-actions' },
        h('span', {
          className: 'dsh-memory-ver',
          'data-update': notice.next ? 'true' : 'false',
        },
          'v' + show(data?.version),
          notice.next ? h('span', { className: 'dsh-memory-ver-next' }, ' → v' + notice.next) : null,
        ),
        badge.installs
          ? h('button', {
              type: 'button',
              className: 'dsh-memory-update-action',
              onClick: function () { updateDialog.current?.showModal() },
              disabled: progress.phase === 'running',
              title: badge.title,
            }, badge.label ?? '安装更新')
          : null,
        h('button', {
          type: 'button',
          className: 'dsh-memory-settings-action',
          onClick: openSettings(setSettingsOpen),
        }, '设置'),
      ),
    ),

    badge.installs && notice.next
      ? h('dialog', {
          className: 'dsh-memory-update-dialog',
          ref: updateDialog,
          'aria-label': '确认安装更新',
          onKeyDown: function (event: { key: string; stopPropagation(): void }) {
            if (event.key === 'Escape') event.stopPropagation()
          },
        },
          h('strong', null, '确认安装更新？'),
          h('p', null, 'Unified Memory：v' + show(data?.version) + ' → v' + notice.next),
          h('p', null, '安装将替换当前插件版本，重启 DSH 后生效。'),
          h('div', { className: 'dsh-memory-confirm-row' },
            h('button', {
              type: 'button', className: 'dsh-memory-act',
              onClick: function () { updateDialog.current?.close() },
            }, '取消'),
            h('button', {
              type: 'button', className: 'dsh-memory-act dsh-memory-act-primary',
              onClick: function () {
                if (!updateDialog.current?.open) return
                updateDialog.current.close()
                void runUpdate()
              },
            }, '确认安装'),
          ),
        )
      : null,
    h('main', { className: 'dsh-memory-panel-body' },
      settingsOpen
        ? h(MemorySettingsSection, { onClose: function () { setSettingsOpen(false) } })
        : h('div', null,
            h(PanelSummary, null),
            h(Console, { status: data ?? null }),
          ),
    ),

    line
      ? h('div', { className: 'dsh-memory-panel-notice dsh-memory-note', 'data-phase': progress.phase }, line)
      : null,

    fetchError
      ? h('div', { className: 'dsh-memory-panel-notice dsh-memory-note', 'data-tone': 'warn' },
          '状态读取失败 — 请检查宿主连接。',
        )
      : null,
  )
}

export function MemorySheet() {
  return h(MemoryPanel, null)
}

// ── Sidebar trigger (registered in sidebar.footer.action) ──────────

export interface MemoryButtonProps {
  wide?: boolean
}

/**
 * The small inline action beside Settings.
 *
 * The text label is drawn only in the wide sidebar. The rail seat is a 36px
 * icon, so four characters there would either wrap or push the neighbouring
 * actions over; the rail keeps the 6px dot and the tooltip.
 */
export function MemoryTrigger(props: MemoryButtonProps) {
  const wide = props.wide === true
  const open = useMemoryOpen()
  const { data } = usePanelState().status
  const progress = useUpdateProgress()
  const notice = updateNotice(data?.latestVersion, data?.updateAvailable)
  const badge = updateBadge(notice, progress)

  return h('button', {
    className: 'dsh-memory-trigger',
    ref: triggerRef,
    type: 'button',
    'aria-expanded': open,
    'aria-label': 'Unified Memory 面板',
    'data-wide': wide ? 'row' : 'rail',
    'data-open': open ? 'true' : 'false',
    title: badge.installs ? '打开记忆面板查看更新' : badge.title,
    onClick: function () {
      if (open) setOpen(false)
      else setOpen(true)
    },
  },
    h(MemoryGlyph, { size: wide ? 14 : 16, hasUpdate: badge.installs }),
    wide && badge.label !== null
      ? h('span', { className: 'dsh-memory-badge' }, badge.label)
      : null,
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
      if (event.key !== 'Escape' || event.defaultPrevented) return
      event.preventDefault()
      setOpen(false)
      triggerRef.current?.focus()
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
