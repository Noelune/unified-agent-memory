import { h, useEffect, useState } from '../deps.ts'
import { NS, SETTINGS_SAVED, WRITE_CONFIRMATION, sameSettingValue } from './settings.ts'
import type { SettingsKey, SettingsValue } from './settings.ts'
import { RESTORE, canWrite, commitSettings, planSettings, readSnapshot } from './settings-scope.ts'
import type { SettingsEdits, SettingsScopeBinderLike, SettingsScopeLike } from './settings-scope.ts'
import { SettingsForm, settingsHeader } from './SettingsForm.tsx'
import type { SettingsFormProps } from './SettingsForm.tsx'
import { adoptStyles } from './styles.ts'

const LOADING = '正在读取有效配置…'
const UNAVAILABLE = '当前宿主不支持插件设置卡，请从全局设置的插件管理进入。'
const UNREADABLE = '暂时无法读取有效配置，请稍后重试。'
const CONFLICT = '设置已在其他位置更新，请按当前宿主快照核对草稿后再保存。'
type CardView = SettingsFormProps | string
type CardState = { view: CardView; retry?: () => void }

export function connectSettingsCard(settingsScope: SettingsScopeBinderLike | undefined, render: (view: CardView, retry?: () => void) => void) {
  if (!settingsScope) {
    render(UNAVAILABLE)
    return
  }
  const binder = settingsScope
  let scope: SettingsScopeLike
  let edits: SettingsEdits = {}
  let revision: number | undefined
  let confirmed = false
  let conflict = false
  let saving = false
  let closed = false
  let error: string | null = null
  let notice: string | null = null

  function update() {
    if (closed) return
    const snapshot = readSnapshot(scope)
    if (saving && (snapshot.status !== 'ready' || !snapshot.value)) return
    const writable = canWrite(snapshot)
    if (!writable) confirmed = false
    if (snapshot.status === 'loading') return render(LOADING)
    if (snapshot.status !== 'ready' || !snapshot.value) return render(UNREADABLE, bind)
    if (!saving && revision !== undefined && revision !== snapshot.revision) {
      conflict = true
      confirmed = false
    }
    const plan = planSettings(snapshot, edits)
    const dirty = plan.ops.length > 0 && !Object.keys(plan.invalid).length
    function edit(key: SettingsKey, next: SettingsValue | typeof RESTORE) {
      if (closed || saving || conflict || !writable) return
      const field = plan.fields.find((item) => item.key === key)
      if (!field) return
      if (next !== RESTORE && sameSettingValue(field, next, snapshot.formValue?.[key])) delete edits[key]
      else edits[key] = next
      revision = Object.keys(edits).length ? snapshot.revision : undefined
      confirmed = false
      error = notice = null
      update()
    }
    render({
      fields: plan.fields, draft: plan.draft, reset: plan.reset, invalid: plan.invalid,
      saving, dirty, readOnly: !writable || conflict, confirmWrite: confirmed,
      error: error ?? (conflict ? CONFLICT : null),
      notice: !writable ? '当前宿主设置只读。' : confirmed ? WRITE_CONFIRMATION : notice,
      change: edit,
      restore: (field) => edit(field.key, RESTORE),
      onRefresh: conflict || error ? refresh : undefined,
      runtimeStatus: snapshot.runtimeStatus,
      onRetryRuntime: scope.retryRuntime,
      save,
    })
  }

  function refresh() {
    if (closed || saving) return
    const current = readSnapshot(scope)
    if (!canWrite(current) || !current.value) return update()
    const { draft, invalid } = planSettings(current, edits)
    for (const key of Object.keys(edits) as SettingsKey[]) {
      if (!Object.hasOwn(draft, key) && !invalid[key]) delete edits[key]
    }
    revision = Object.keys(edits).length ? current.revision : undefined
    confirmed = conflict = false
    error = null
    notice = '已按当前宿主快照核对，请检查草稿后再保存。'
    update()
  }

  async function save() {
    if (closed || saving || conflict || revision === undefined) return
    const current = readSnapshot(scope)
    if (!canWrite(current) || current.revision !== revision) return update()
    const plan = planSettings(current, edits)
    if (!plan.ops.length || Object.keys(plan.invalid).length) return update()
    error = notice = null
    if (plan.needsConfirmation && !confirmed) {
      confirmed = true
      return update()
    }
    confirmed = false
    saving = true
    update()
    try {
      const result = await commitSettings(scope, plan.ops, revision)
      if (closed) return
      if (result === 'saved') {
        edits = {}
        revision = undefined
        notice = SETTINGS_SAVED
      } else if (result === 'unconfirmed') {
        conflict = true
        error = '未确认恢复自动值，请按当前宿主快照核对草稿。'
      } else if (result === 'conflict') conflict = true
      else if (result === 'single-only') error = '当前宿主不支持批量保存，请一次只修改一项。'
      else error = '设置保存失败，请核对当前宿主快照后重试。'
    } finally {
      saving = false
      update()
    }
  }

  let unsubscribe: (() => void) | undefined
  let generation = 0
  function bind() {
    if (closed || saving) return
    const current = ++generation
    unsubscribe?.()
    unsubscribe = undefined
    try {
      scope = binder.bind({ namespace: NS })
      unsubscribe = scope.subscribe(() => {
        if (generation === current) update()
      })
      update()
    } catch {
      generation++
      unsubscribe?.()
      unsubscribe = undefined
      render(UNREADABLE, bind)
    }
  }
  bind()
  return () => {
    closed = true
    unsubscribe?.()
  }
}

export function SettingsCard(props: {
  settingsScope?: SettingsScopeBinderLike
  onClose?: () => void
  close?: () => void
  fallback?: ReturnType<typeof h>
}) {
  const [{ view, retry }, setState] = useState<CardState>({ view: LOADING })
  useEffect(() => adoptStyles(), [])
  useEffect(() => connectSettingsCard(props.settingsScope, (view, retry) => setState({ view, retry })), [props.settingsScope])
  const onClose = props.onClose ?? props.close
  if (view === UNAVAILABLE && props.fallback) return props.fallback
  if (typeof view === 'string') {
    return h('section', { className: 'dsh-memory-settings' },
      settingsHeader(onClose),
      h('div', { className: 'dsh-memory-settings-main' },
        h('p', { className: 'dsh-memory-settings-state', role: 'status' }, view),
        retry && h('button', { type: 'button', onClick: retry }, '重新读取设置'),
      ),
    )
  }
  return h(SettingsForm, { ...view, onClose })
}
