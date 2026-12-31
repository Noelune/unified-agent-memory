import { SETTINGS_KEYS, validateSetting } from '../settings-validation.ts'
import { SETTING_SOURCES, type SettingSource } from '../settings-fields.ts'
import { sameSettingValue, settingField } from './settings.ts'
import type { SettingsKey, SettingsValue } from './settings.ts'

type Values = Partial<Record<SettingsKey, SettingsValue>>
export const RESTORE = Symbol('restore')
export type SettingsEdits = Partial<Record<SettingsKey, SettingsValue | typeof RESTORE>>
export type SettingsOp =
  | { op: 'set'; path: [SettingsKey]; value: SettingsValue }
  | { op: 'unset'; path: [SettingsKey] }

export interface ScopeSnapshot {
  status: 'loading' | 'ready' | 'unavailable'
  value?: Values
  formValue?: Values
  base?: Values
  user?: Values
  revision?: number
  sources?: { revision: number; fields: Partial<Record<SettingsKey, SettingSource>> }
  writable: boolean
  mode?: 'host' | 'memory'
}

export interface SettingsScopeLike {
  getSnapshot(): ScopeSnapshot
  subscribe(listener: () => void): () => void
  set(key: SettingsKey, value: SettingsValue, expectedRevision: number): Promise<void>
  unset(key: SettingsKey, expectedRevision: number): Promise<void>
  mutate?(ops: SettingsOp[], expectedRevision: number): Promise<void>
}

export interface SettingsScopeBinderLike {
  bind(spec: { namespace: string }): SettingsScopeLike
}

export function readSnapshot(scope: SettingsScopeLike): ScopeSnapshot {
  try {
    return scope.getSnapshot()
  } catch {
    return { status: 'unavailable', writable: false }
  }
}

export function canWrite(snapshot: ScopeSnapshot): snapshot is ScopeSnapshot & { revision: number } {
  return snapshot.status === 'ready' && snapshot.writable && snapshot.mode !== 'memory'
    && Number.isSafeInteger(snapshot.revision) && Number(snapshot.revision) >= 0
}

function reportedSource(snapshot: ScopeSnapshot, key: SettingsKey) {
  const { revision, sources } = snapshot
  if (snapshot.status !== 'ready' || revision === undefined || !Number.isSafeInteger(revision) || revision < 0
    || sources?.revision !== revision || !sources.fields || !Object.hasOwn(sources.fields, key)) return undefined
  const source = sources.fields[key]
  return source && SETTING_SOURCES.includes(source) ? source : undefined
}

function overrideState(user: Values | undefined, key: SettingsKey) {
  if (!user || typeof user !== 'object' || Array.isArray(user)) return null
  if (!Object.hasOwn(user, key)) return false
  return user[key] == null ? null : true
}

export function planSettings(snapshot: ScopeSnapshot, edits: SettingsEdits) {
  const draft: Values = {}
  const reset: Partial<Record<SettingsKey, boolean>> = {}
  const invalid: Partial<Record<SettingsKey, string>> = {}
  const ops: SettingsOp[] = []
  const fields = SETTINGS_KEYS.flatMap((key) => {
    const current = snapshot.value?.[key]
    if (current === undefined) return []
    const overridden = overrideState(snapshot.user, key)
    const base = snapshot.base?.[key]
    const field = settingField(key, current, base, overridden, reportedSource(snapshot, key))
    const edit = edits[key]
    if (edit === RESTORE && overridden) {
      if (base === undefined) {
        invalid[key] = '宿主未提供自动值，暂时无法恢复。'
      } else {
        draft[key] = base
        reset[key] = true
        ops.push({ op: 'unset', path: [key] })
      }
    } else if (edit !== undefined && edit !== RESTORE && !sameSettingValue(field, edit, snapshot.formValue?.[key])) {
      draft[key] = edit
      const checked = validateSetting(key, edit)
      if (typeof checked === 'object') invalid[key] = checked.error
      else ops.push({ op: 'set', path: [key], value: checked })
    }
    return [field]
  })
  const needsConfirmation = draft.catchupMode === 'write' && (snapshot.formValue ?? snapshot.value)?.catchupMode !== 'write'
  return { fields, draft, reset, invalid, ops, needsConfirmation }
}

function accepted(snapshot: ScopeSnapshot, ops: SettingsOp[]): boolean {
  return ops.every((change) => {
    const [key] = change.path
    const present = Object.hasOwn(snapshot.user ?? {}, key)
    if (change.op === 'set') return present && snapshot.user?.[key] === change.value
    // DSH 0.4.1 SettingsForms normalises an unset of a defaulted field into
    // an explicit set of the inherited value: the user layer still has the
    // key after a successful restore. Treat that canonical form as accepted
    // too, otherwise 'restore automatic value' always reports a false conflict
    // on the first save and a false failure after refresh.
    if (!present) return true
    return Object.hasOwn(snapshot.base ?? {}, key) && Object.is(snapshot.user?.[key], snapshot.base?.[key])
  })
}

export async function commitSettings(scope: SettingsScopeLike, ops: SettingsOp[], revision: number) {
  const before = readSnapshot(scope)
  if (!canWrite(before) || before.revision !== revision) return 'conflict'
  if (!ops.length) return 'failed'
  try {
    if (ops.length > 1) {
      if (!scope.mutate) return 'single-only'
      await scope.mutate(ops, revision)
    } else {
      const change = ops[0]
      if (change.op === 'unset') await scope.unset(change.path[0], revision)
      else await scope.set(change.path[0], change.value, revision)
    }
  } catch (error) {
    const code = (error as { code?: unknown } | null)?.code
    if (readSnapshot(scope).revision !== revision || /conflict|revision|409/i.test(`${code} ${error}`)) return 'conflict'
    return 'failed'
  }
  const after = readSnapshot(scope)
  if (after.status !== 'ready' || after.revision === undefined || after.revision <= revision) return 'failed'
  return accepted(after, ops) ? 'saved' : 'conflict'
}
