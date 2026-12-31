import { h, useEffect, useState } from '../deps.ts'
import { NS, SETTINGS_SAVED, WRITE_CONFIRMATION, sameSettingValue } from './settings.ts'
import type { SettingsKey, SettingsValue } from './settings.ts'
import { RESTORE, canWrite, commitSettings, planSettings, readSnapshot } from './settings-scope.ts'
import type { SettingsEdits, SettingsScopeBinderLike, SettingsScopeLike } from './settings-scope.ts'
import { SettingsForm, settingsHeader } from './SettingsForm.tsx'
import type { SettingsFormProps } from './SettingsForm.tsx'
import { adoptStyles } from './styles.ts'

const LOADING = '正在读取有效配置…'
const UNAVAILABLE = '当前宿主不支持插件设置卡。'
const UNREADABLE = '暂时无法读取有效配置，请稍后重试。'
const CONFLICT = '设置已在其他位置更新，请刷新并核对草稿后再保存。'
type CardView = SettingsFormProps | string

export function connectSettingsCard(settingsScope: SettingsScopeBinderLike | undefined, render: (view: CardView) => void) {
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
    const writable = canWrite(snapshot)
    if (!writable) confirmed = false
    if (snapshot.status === 'loading') return render(LOADING)
    if (snapshot.status !== 'ready' || !snapshot.value) return render(UNREADABLE)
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
      error: conflict ? CONFLICT : error,
      notice: !writable ? '当前宿主设置只读。' : confirmed ? WRITE_CONFIRMATION : notice,
      change: edit,
      restore: (field) => edit(field.key, RESTORE),
      onRefresh: conflict || error ? refresh : undefined,
      save,
    })
  }

  function refresh() {
    if (closed || saving) return
    const current = readSnapshot(scope)
    if (!canWrite(current)) return update()
    const { draft, invalid } = planSettings(current, edits)
    for (const key of Object.keys(edits) as SettingsKey[]) {
      if (!Object.hasOwn(draft, key) && !invalid[key]) delete edits[key]
    }
    revision = Object.keys(edits).length ? current.revision : undefined
    confirmed = conflict = false
    error = null
    notice = '已刷新，请核对草稿后再保存。'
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
      } else if (result === 'conflict') conflict = true
      else if (result === 'single-only') error = '当前宿主不支持批量保存，请一次只修改一项。'
      else error = '设置保存失败，请刷新后重试。'
    } finally {
      saving = false
      update()
    }
  }

  if (!settingsScope) {
    render(UNAVAILABLE)
    return
  }
  let unsubscribe: (() => void) | undefined
  try {
    scope = settingsScope.bind({ namespace: NS })
    unsubscribe = scope.subscribe(update)
    update()
  } catch {
    unsubscribe?.()
    render(UNAVAILABLE)
    return
  }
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
  const [view, setView] = useState<CardView>(LOADING)
  useEffect(() => adoptStyles(), [])
  useEffect(() => connectSettingsCard(props.settingsScope, setView), [props.settingsScope])
  const onClose = props.onClose ?? props.close
  if ((view === UNAVAILABLE || view === UNREADABLE) && props.fallback) return props.fallback
  if (typeof view === 'string') {
    return h('section', { className: 'dsh-memory-settings' },
      settingsHeader(onClose),
      h('div', { className: 'dsh-memory-settings-main' },
        h('p', { className: 'dsh-memory-settings-state', role: 'status' }, view),
      ),
    )
  }
  return h(SettingsForm, { ...view, onClose })
}
