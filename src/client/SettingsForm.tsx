import { h } from '../deps.ts'
import { validateSetting } from '../settings-validation.ts'
import { MemoryIcon } from './Icons.tsx'
import type { SettingsField, SettingsKey, SettingsValue } from './settings.ts'
import type { ScopeSnapshot } from './settings-scope.ts'

const GROUPS = [
  { id: 'common', label: '常用 · 自主范围', keys: ['catchupMode', 'recall'] },
  { id: 'behavior', label: '召回行为', keys: ['recallMinQueryChars', 'recallInstructions'] },
  { id: 'budget', label: '召回预算', keys: ['recallLimit', 'recallMaxChars', 'recallTimeoutMs'] },
  { id: 'environment', label: '库、来源与运行环境', keys: ['vaultPath', 'agentName', 'pythonPath', 'corePath'] },
] as const

const HINTS: Record<SettingsKey, string> = {
  catchupMode: '仅检查时，到期补跑不写入记忆库，不影响其他写入或召回。',
  recall: '按需时根据消息主题决定是否召回。关闭不会删除记忆或停止补跑。',
  recallMinQueryChars: '短于此长度的消息不触发召回。设为 0 只取消长度限制。',
  recallInstructions: '控制是否附带记忆使用说明，不影响检索。',
  recallLimit: '每次最多取回的记忆条数，实际可能更少。',
  recallMaxChars: '只限制召回片段的字符数，不限制整轮输入。',
  recallTimeoutMs: '检索等待上限。超时不代表没有匹配的记忆。',
  vaultPath: '仅切换记忆库时指定绝对路径。修改路径不会建库或迁移记忆。',
  agentName: '用于区分提交来源，只影响后续写入。',
  pythonPath: '仅在宿主找不到解释器时指定命令名或可执行文件路径。',
  corePath: '仅自定义部署需要指定记忆核心目录的绝对路径。',
}

function displayValue(key: SettingsKey, value: SettingsValue): string {
  switch (key) {
    case 'catchupMode': return value === 'write' ? '自动执行' : value === 'check' ? '仅检查' : '无效值'
    case 'recall':
      if (value === 'auto') return '按需'
      if (value === 'always') return '每个合格轮次'
      return value === 'off' ? '关闭' : '无效值'
    case 'recallMinQueryChars': return `最短 ${value} 字符`
    case 'recallInstructions': return value ? '附带规则' : '不附带规则'
    case 'recallLimit': return `最多 ${value} 条`
    case 'recallMaxChars': return `${value} 字符`
    case 'recallTimeoutMs': return `${Number(value) / 1000} 秒`
    case 'vaultPath': return value === '' ? '未连接' : String(value)
    default: return String(value)
  }
}

function revealInvalid(group: HTMLDetailsElement | null) {
  if (group) group.open = true
}

function settingInput(
  field: SettingsField,
  attributes: { disabled: boolean; 'aria-label': string; 'aria-invalid'?: boolean },
  value: SettingsValue,
  onChange: (value: SettingsValue) => void,
) {
  if (field.kind === 'select') {
    const props = {
      ...attributes,
      className: 'dsh-memory-setting-control',
      value: String(value),
      onChange: function (event: unknown) {
        const target = (event as { target?: { value?: string } }).target
        onChange(String(target?.value ?? ''))
      },
    }
    const options = (field.options ?? []).map(function (option) {
      return h('option', { key: option, value: option }, displayValue(field.key, option))
    })
    if (!field.options?.includes(String(value))) {
      options.unshift(h('option', { key: 'invalid', value: String(value), disabled: true }, '无效值'))
    }
    return h('div', { className: 'dsh-memory-setting-choice' },
      h('select', props, options), h(MemoryIcon, { name: 'chevron' }),
    )
  }
  if (field.kind === 'checkbox') {
    return h('label', { className: 'dsh-memory-setting-check' },
      h('input', {
        ...attributes,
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
    ...attributes,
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

export interface SettingsFormProps {
  fields: SettingsField[]
  draft: Partial<Record<SettingsKey, SettingsValue>>
  reset: Partial<Record<SettingsKey, boolean>>
  saving: boolean
  dirty: boolean
  confirmWrite: boolean
  error: string | null
  notice: string | null
  readOnly?: boolean
  invalid?: Partial<Record<SettingsKey, string>>
  onClose?: () => void
  onRefresh?: () => void
  runtimeStatus?: ScopeSnapshot['runtimeStatus']
  onRetryRuntime?: () => void
  change: (key: SettingsKey, value: SettingsValue) => void
  restore: (field: SettingsField) => void
  save: () => void
}

export function settingsHeader(onClose?: () => void, saving = false) {
  return h('header', { className: 'dsh-memory-settings-head' },
    h('h4', null, h(MemoryIcon, { name: 'settings', size: 18 }), '记忆系统设置'),
    onClose ? h('button', { type: 'button', className: 'dsh-memory-action', disabled: saving, onClick: onClose }, '返回面板') : null,
  )
}

export function SettingsForm(props: SettingsFormProps) {
  const { fields, draft, reset, saving, confirmWrite, error, notice, change, restore, save } = props
  const disabled = saving || Boolean(props.readOnly)
  const byKey = new Map(fields.map(field => [field.key, field]))
  const catchup = byKey.get('catchupMode')
  const recall = byKey.get('recall')
  const hasDraft = Object.keys(draft).length > 0
  const policy = [
    catchup && '补跑' + displayValue(catchup.key, catchup.value),
    recall && '召回' + displayValue(recall.key, recall.value),
  ].filter(Boolean).join(' · ')
  const invalid = { ...props.invalid }
  for (const { key, value } of fields) {
    if (invalid[key] || draft[key] !== undefined || (key === 'vaultPath' && value === '')) continue
    const checked = validateSetting(key, value)
    if (typeof checked === 'object') invalid[key] = checked.error
  }

  function row(field: SettingsField) {
    const { key, source, overridden, fallback } = field
    const label = key === 'catchupMode' ? '到期补跑' : key === 'recall' ? '自动召回' : field.label
    return h('div', { key, className: 'dsh-memory-setting-row' },
      h('div', { className: 'dsh-memory-setting-copy' },
        h('span', { className: 'dsh-memory-setting-label' }, label),
        h('span', { className: 'dsh-memory-setting-source', 'data-overridden': overridden },
          source === '来源未知' ? '来源未知（缺少当前版本的来源记录）'
            : overridden && source !== '已覆盖' ? `${source} · 已覆盖` : source),
      ),
      settingInput(field, {
        disabled, 'aria-label': label, 'aria-invalid': invalid[key] ? true : undefined,
      }, draft[key] ?? field.value, next => change(key, next)),
      invalid[key] ? h('span', { role: 'alert', className: 'dsh-memory-settings-error' }, invalid[key]) : null,
      h('span', { className: 'dsh-memory-setting-hint' }, HINTS[key]),
      overridden && !props.readOnly ? h('div', { className: 'dsh-memory-setting-restore' },
        fallback === undefined && !props.runtimeStatus ? '宿主未提供自动值，暂时无法恢复。' : [
          h('span', { key: 'value' }, fallback === undefined || props.runtimeStatus ? '自动值未核实，暂时无法恢复。'
            : (reset[key] ? '待恢复自动值：' : '自动值：') + displayValue(key, fallback)),
          h('button', {
            key: 'reset', type: 'button', className: 'dsh-memory-setting-reset',
            'aria-label': label + '：恢复自动值', disabled: disabled || Boolean(props.runtimeStatus) || Boolean(reset[key]),
            onClick: () => restore(field),
          }, '恢复自动值'),
        ],
      ) : null,
    )
  }

  function groupView(group: typeof GROUPS[number]) {
    const items = group.keys.flatMap(key => byKey.get(key) ?? [])
    if (!items.length) return null
    const attributes = { key: group.id, className: 'dsh-memory-setting-group' }
    if (group.id === 'common') return h('div', attributes, h('h5', null, group.label), ...items.map(row))

    const hasError = items.some(field => invalid[field.key])
    const edited = items.some(field => draft[field.key] !== undefined)
      || (group.id !== 'environment' && draft.recall !== undefined)
    let summary: string
    if (hasError) summary = '请检查输入'
    else if (group.id === 'environment') {
      const overrides = items.filter(field => field.overridden === true).length
      const incomplete = items.some(field => field.overridden === null)
      const missing = '覆盖情况未知（宿主未完整上报）'
      summary = overrides ? `${overrides} 项已覆盖` : incomplete ? missing : '未覆盖'
      if (overrides && incomplete) summary += ` · 其余${missing}`
    } else if ((draft.recall ?? recall?.value) === 'off') summary = '召回已关闭，保留原值'
    else summary = items.map(field => displayValue(field.key, draft[field.key] ?? field.value)).join(' · ')

    return h('details', {
      ...attributes, ref: hasError ? revealInvalid : undefined, 'data-invalid': hasError, 'data-edited': edited,
    },
      h('summary', { className: 'dsh-memory-disclosure' },
        h('span', { className: 'dsh-memory-setting-group-label' }, group.label),
        h('span', { className: 'dsh-memory-setting-summary' }, (edited ? '未保存 · ' : '') + summary),
        h(MemoryIcon, { name: 'chevron' }),
      ),
      ...items.map(row),
    )
  }

  const common = groupView(GROUPS[0])
  const disconnected = !props.runtimeStatus && byKey.get('vaultPath')?.value === ''
  return h('section', { className: 'dsh-memory-settings' },
    settingsHeader(props.onClose, saving),
    props.runtimeStatus ? h('p', { role: 'status', className: 'dsh-memory-settings-warning' },
      props.runtimeStatus === 'loading' ? '正在核实运行值与来源，当前显示宿主配置。'
        : props.runtimeStatus === 'timeout' ? '读取运行值超时，当前显示宿主配置。' : '运行值与来源未核实，当前显示宿主配置。',
      props.runtimeStatus !== 'loading' && props.onRetryRuntime
        ? h('button', { type: 'button', className: 'dsh-memory-action', disabled: saving, onClick: props.onRetryRuntime }, '重新读取运行值')
        : null,
    ) : null,
    common || hasDraft || disconnected ? h('div', { className: 'dsh-memory-settings-main' },
      policy ? h('p', { className: 'dsh-memory-settings-policy' },
        h('span', null, props.runtimeStatus ? '宿主配置：' : '当前有效配置：'), h('strong', null, policy),
      ) : null,
      hasDraft ? h('p', null, '更改尚未保存。只保存改动项，不改写环境变量或自动值。') : null,
      disconnected ? h('p', { className: 'dsh-memory-settings-warning' }, '记忆库未连接，暂不能自动补跑或召回。') : null,
      common,
    ) : null,
    fields.length === 0
      ? h('p', { className: 'dsh-memory-settings-state' }, '暂无可编辑的设置。')
      : null,
    ...GROUPS.slice(1).map(groupView),
    error ? h('p', { role: 'alert', className: 'dsh-memory-settings-error' }, error) : null,
    notice ? h('p', { role: 'status', className: 'dsh-memory-settings-notice' }, notice) : null,
    h('footer', { className: 'dsh-memory-settings-actions' },
      props.onRefresh
        ? h('button', { type: 'button', className: 'dsh-memory-action', disabled: saving, onClick: props.onRefresh }, '核对当前宿主快照')
        : null,
      props.onClose
        ? h('button', { type: 'button', className: 'dsh-memory-action', disabled: saving, onClick: props.onClose }, '取消')
        : null,
      props.readOnly ? null : h('button', {
        type: 'button',
        className: 'dsh-memory-settings-save',
        disabled: disabled || !props.dirty,
        onClick: save,
      }, saving ? '保存中…' : confirmWrite ? '确认保存' : '保存设置'),
    ),
  )
}
