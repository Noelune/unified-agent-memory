import { activityPage } from './activity-page.ts'
import type { catchupObservation } from './catchup-boot.ts'
import type { DoctorPayload } from './route-doctor.ts'
import type { StatusSnapshot } from './status-snapshot.ts'
import type { PluginConfig } from './types.ts'

export const AUTONOMY_PATH = '/api/dsh-unified-agent-memory/autonomy'

const INDEX_VERIFY_SECONDS = 24 * 60 * 60
const impacts = new Map([
  ['index', '索引与检索'], ['embeddings', '向量检索'], ['canonical', '正文质量'], ['inbox', '待处理提交'],
  ['conflicts', '争议处理'], ['drift', '事实核验'], ['sync', '同步冲突'], ['classification', '事实分类'],
  ['index-scope', '索引范围'], ['orphans', '索引保留'],
])

function indexCondition({ index, observation }: StatusSnapshot) {
  if (!index) return 'unavailable'
  if (index.missingFiles || index.staleFiles) return 'incomplete'
  if (index.missingFiles === null || index.staleFiles === null) return 'coverage_unknown'
  if (!observation) return 'verification_unknown'
  if (index.verifiedAt === null) return index.empty ? 'empty' : 'verification_unknown'
  const age = Date.parse(observation.generatedAt) / 1000 - index.verifiedAt
  if (age < 0) return 'invalid_time'
  return age >= INDEX_VERIFY_SECONDS ? 'verification_expired' : 'verified'
}

function indexAnomalies({ index }: StatusSnapshot) {
  const findings = []
  if (index?.missingFiles) findings.push({ code: 'index-missing-files', impact: 'incomplete_retrieval' })
  if (index?.staleFiles) findings.push({ code: 'index-stale-files', impact: 'stale_retrieval' })
  if (index?.fts5 === false) findings.push({ code: 'fts5-unavailable', impact: 'full_text_unavailable' })
  return findings.length
    ? findings.map(finding => ({ ...finding, since: null, action: null, verdict: null }))
    : null
}

export function buildAutonomyPayload(
  snapshot: StatusSnapshot,
  configuredMode: PluginConfig['catchupMode'],
  request: { scope: string; url?: string },
  runtime: ReturnType<typeof catchupObservation> = null,
  doctor: DoctorPayload | null = null,
  catchupDetail: string | null = null,
) {
  const { source, index } = snapshot
  const available = source === 'status' || source === 'index_unavailable'
  const observation = available ? snapshot.observation : null
  const evidence = source === 'status' ? observation?.coverage : null
  const coverage = !evidence ? null : !evidence.complete ? '仅覆盖已接入来源／全局覆盖未知'
    : evidence.expected === 0 ? '本期无适用项'
      : `${evidence.from} 至 ${evidence.to}：已闭环 ${evidence.closed}/${evidence.expected} 个来源版本`
  const live = available ? runtime : null
  const saved = doctor?.ok && !doctor.stale && available ? doctor.patrol : null
  const patrol = saved && (!live?.check || (live.check.scope === 'patrol' && live.check.runId === saved.runId
    && Date.parse(live.check.finishedAt) === Date.parse(saved.finishedAt) && live.check.result === saved.result)) ? saved : null
  const check = live?.check ?? patrol
  const modelCalls = saved?.modelCalls?.drift ?? null
  const verdict = check?.result === 'failed' ? '检查失败' : check?.result === 'partial' ? '检查部分完成'
    : check?.result === 'complete' ? '检查通过' : null
  const condition = indexCondition(snapshot)
  const indexVerified = condition === 'verified' || condition === 'empty'
  const effective = observation?.active ?? (available ? snapshot.reportedActive ?? null : null)
  const inventory = available ? snapshot.inventory : null
  const exceedsActive = effective !== null && inventory?.effectiveFacts != null && inventory.effectiveFacts > effective
  const effectiveFacts = exceedsActive ? null : inventory?.effectiveFacts ?? null
  const comparable = !!inventory?.inventory && inventory.comparable && indexVerified && observation?.active != null && effectiveFacts !== null
  const health = {
    effective, effectiveFacts, comparable, metadataVerified: !!inventory?.inventory, inventory: inventory?.inventory ?? null,
    isolated: inventory?.isolated ?? null, disputed: inventory?.disputed ?? null, dormant: inventory?.dormant ?? null,
    oldestBacklogHours: inventory?.oldestBacklogHours ?? null, backlogState: inventory?.backlogState ?? 'unknown',
  }
  const reportedRecall = available ? snapshot.recall : null
  const recall = {
    metadataVerified: !!reportedRecall?.window, window: reportedRecall?.window ?? null,
    initiated: reportedRecall?.initiated ?? null, injected: reportedRecall?.injected ?? null, adopted: reportedRecall?.adopted ?? null,
    feedbackRequests: reportedRecall?.feedbackRequests ?? null, feedbackCoverage: reportedRecall?.feedbackCoverage ?? null,
    degraded: reportedRecall?.degraded ?? null, bySource: reportedRecall?.bySource ?? null,
  }
  const page = observation?.activity ? activityPage(observation.activity, request.scope, request.url) : null
  const activity = page?.activity ?? null
  const signals = indexAnomalies(snapshot)
  const fromPatrol = patrol && (patrol.incidents.length > 0 || (!signals && patrol.result === 'complete'))
  const anomalies = fromPatrol ? patrol.incidents.map(entry => ({ ...entry, impact: impacts.get(entry.scope) ?? null })) : signals
  const unknown: Record<string, string> = { 'system.inspectionModelCalls': 'inspection_model_calls_unknown' }
  if (modelCalls !== null) delete unknown['system.inspectionModelCalls']
  function missing(key: string, fallback: string) {
    if (!available) unknown[key] = source
    else if (key.startsWith('health.') && snapshot.unknown?.['health.inventory'] === 'scope_mismatch') unknown[key] = 'scope_mismatch'
    else unknown[key] = snapshot.unknown?.[key] ?? fallback
  }
  if (!evidence?.complete) unknown['system.coverage'] = 'capture_coverage_unknown'
  if (!observation) unknown.generatedAt = unknown.batchId = 'no_index_snapshot'
  if (!live) unknown.system = 'runtime_not_reported'
  if (!check) unknown['system.lastCheckAt'] = unknown['system.lastCheckResult'] = 'no_finished_check'
  if (!observation?.activityCoveredSince) unknown.activityCoveredSince = 'continuous_range_unavailable'
  if (!observation?.lastChangeAt) unknown.lastChangeAt = 'committed_change_unknown'
  if (!activity) unknown.activity = page?.activityPage.gap ? 'cursor_gap' : 'audit_unavailable'
  else if (activity.length) {
    if (activity.some(event => event.id === null)) unknown['activity[].id'] = 'invalid_audit_id'
    if (activity.some(event => !event.batchId)) unknown['activity[].batchId'] = 'execution_batch_unavailable'
    if (activity.some(event => event.reason === null)) unknown['activity[].reason'] = 'reason_unavailable'
    if (activity.some(event => !event.at)) unknown['activity[].at'] = 'invalid_audit_time'
  }
  if (!fromPatrol) {
    unknown.anomalies = signals ? 'index_signals_only'
      : configuredMode === 'check' ? 'check_mode_no_patrol'
        : doctor?.reason ?? 'no_matching_patrol'
  }
  if (anomalies?.some(item => !item.since)) unknown['anomalies[].since'] = 'no_incident_history'
  if (anomalies?.some(item => !item.action)) unknown['anomalies[].action'] = 'no_linked_receipt'
  if (anomalies?.some(item => !item.verdict)) unknown['anomalies[].verdict'] = 'no_linked_receipt'
  if (effective === null) missing('health.effective', 'active_count_unavailable')
  else if (!indexVerified || observation?.active == null) unknown['health.effectiveVerification'] = indexVerified ? 'active_count_unverified' : condition
  if (!health.metadataVerified) missing('health.inventory', inventory ? 'inventory_metadata_unverified' : 'not_reported')
  for (const key of ['isolated', 'disputed', 'dormant', 'effectiveFacts'] as const) {
    if (health[key] === null) missing(`health.${key}`, inventory ? 'not_reported' : unknown['health.inventory'] ?? 'not_reported')
  }
  if (exceedsActive) unknown['health.effectiveFacts'] = 'invalid_count'
  if (!comparable) missing('health.comparable', 'incomparable_inventory')
  if (health.backlogState === 'unknown') missing('health.backlogState', 'queue_state_unavailable')
  if (health.oldestBacklogHours === null && health.backlogState !== 'empty') missing('health.oldestBacklogHours', 'queue_times_unavailable')
  if (!reportedRecall) missing('recall', configuredMode === 'check'
    ? 'recall_recording_check_mode' : 'no_attributed_recall_window')
  if (!recall.window) missing('recall.window', unknown.recall ?? 'recall_metadata_unverified')
  const recallReasons = {
    initiated: 'not_reported', injected: 'host_receipt_unavailable', adopted: 'adoption_unconfirmed',
    feedbackRequests: 'feedback_unconfirmed', feedbackCoverage: 'feedback_coverage_unknown', bySource: 'source_attribution_unavailable',
    degraded: recall.initiated === 0 ? 'no_applicable_requests' : 'incomplete_recall_observation',
  }
  for (const key of Object.keys(recallReasons) as (keyof typeof recallReasons)[]) {
    if (recall[key] === null) missing(`recall.${key}`, unknown.recall ?? recallReasons[key])
  }
  return {
    ok: source !== 'invalid_snapshot' && source !== 'read_failed' && source !== 'scope_changed',
    generatedAt: observation?.generatedAt ?? null,
    batchId: observation?.batchId ?? null,
    activityCoveredSince: observation?.activityCoveredSince ?? null,
    lastChangeAt: observation?.lastChangeAt ?? null,
    system: {
      mode: live?.mode ?? null,
      state: source === 'unconfigured' ? 'unconfigured' : live?.state ?? null,
      doing: live?.doing ?? null,
      lastDoing: live?.lastDoing ?? null,
      // A patrol's reason describes the last doctor run, not the current idle
      // runtime. Only fall back to it when the live runtime is absent; an idle
      // runtime must keep reason=null so the panel can show the next-due
      // explanation instead of '无进行中任务 / 原因：补跑巡检'.
      reason: source === 'unconfigured' || source === 'vault_missing' ? source
        : live?.reason ?? null,
      runtimeSource: live?.source ?? null,
      startedAt: live?.startedAt ?? null,
      finishedAt: live?.finishedAt ?? null,
      heartbeatAt: live?.heartbeatAt ?? null,
      lastCheckId: check?.runId ?? null,
      lastCheckAt: check?.finishedAt ?? null,
      lastCheckResult: verdict && check?.scope === 'due' ? `仅核对到期任务：${verdict}` : verdict,
      nextDueAt: live?.nextDueAt ?? null,
      taskDueAt: live?.taskDueAt ?? null,
      coverage,
      ...(evidence ? { coverageEvidence: evidence } : {}),
      inspectionModelCalls: modelCalls,
      configuredMode,
      catchupDetail: catchupDetail && catchupDetail.length <= 200 ? catchupDetail : null,
    },
    activity,
    activityPage: page?.activityPage ?? null,
    anomalies,
    anomalyCheckId: fromPatrol ? patrol.runId : null,
    health, recall,
    sources: {
      anomalies: fromPatrol ? 'doctor_patrol' : signals ? 'index_signals' : null,
      status: source,
      snapshot: observation ? 'index_read_transaction' : null,
      audit: page ? 'recent_local_records' : null,
      effective: effective === null ? null : observation?.active != null ? 'index_active_rows' : 'reported_health',
      inventoryVersion: health.inventory?.version ?? null,
      inventoryScope: health.inventory?.scopeId ?? null,
      inventoryIndexVersion: observation?.indexVersion ?? null,
      recallScope: recall.window?.scopeId ?? null,
      recallIndexVersion: reportedRecall ? observation?.indexVersion ?? null : null,
      indexCondition: condition,
      indexVerifiedAt: index?.verifiedAt ?? null,
    },
    unknown,
  }
}
