"""Per-vault, at-most-once background repairs with independent doctor verification."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Callable
from uuid import uuid4

from ...domain.facts import active_fact_lines
from ...infra import journal, taskqueue, write_guard
from ...infra.lock import file_lock
from ...infra.providers import embed
from ...infra.store import update_index, vacuum_index
from ...infra.store.audit import execution_batch, record_audit
from ...infra.store.ledger import refresh_ledger
from ...infra.vault import atomic_write, indexed_files, read_maybe, situation_dir, unindexed_notes
from ..govern.review import classify
from ..lifecycle import tasks
from . import health, repair
from . import patrol_state
from .patrol_state import finished_check, incident as _incident, projection_path, state_path
from .findings import GOVERNANCE, REVIEWS, ROUTES, Finding, digest, duplicate_gap, findings


PROJECTIONS = {"embed": "embeddings", "refresh-index": "index"}
RECHECK = "doctor:recheck"
Govern = Callable[[set[str], set[str]], dict]


def _load(vault: Path) -> dict:
    path = state_path(vault)
    if not path.exists():
        return {"version": 1, "cases": {}}
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("version") != 1 or not isinstance(state.get("cases"), dict):
        raise ValueError("invalid patrol state")
    return state


def snapshot(vault: Path) -> dict | None:
    """Never start a scan, create a directory or fall back to a live doctor."""
    try:
        return _load(vault).get("snapshot")
    except (OSError, ValueError, AttributeError):
        return None


def _save(vault: Path, state: dict) -> None:
    atomic_write(state_path(vault), json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n")


def _publish(vault: Path, snapshot: dict, cases: list[dict], check: dict, reason: str | None) -> bool:
    path = projection_path(vault)
    marker = path.with_suffix(".pending")
    data = {name: snapshot[name] for name in ("ok", "index", "canonical", "inbox", "conflicts", "orphanIndexes")
            if name in snapshot}
    data.update(vaultId=taskqueue.vault_tag(vault), runId=check["runId"], result=check["result"],
                reason=reason, incidents=[_incident(case) for case in cases],
                issues=[{"code": row["code"], "severity": row["severity"]} for row in snapshot["issues"]])
    finished = dt.datetime.fromisoformat(check["finishedAt"])
    envelope = {"ok": True, "command": "doctor", "generatedAt": finished.isoformat().replace("+00:00", "Z"),
                "expiresAt": (finished + dt.timedelta(hours=1)).isoformat().replace("+00:00", "Z"), "data": data}
    try:
        atomic_write(marker, check["runId"])
        atomic_write(path, json.dumps(envelope, ensure_ascii=False, separators=(",", ":")))
        marker.unlink()
        return True
    except OSError:
        return False


def _execute(vault: Path, item: Finding, progress: dict | None = None) -> str:
    if item.action == "refresh-index":
        update_index(vault, force=True)
        refresh_ledger(vault)
    elif item.action == "vacuum":
        if not vacuum_index(vault):
            return "failed"
    elif item.action == "embed":
        outcome = embed.embed_missing(vault, update=False, active_only=True)
        if progress is not None:
            progress.update(embedded=outcome.get('embedded'), batches=outcome.get('batches'))
        if not outcome["ok"]:
            raise OSError("embedding projection failed")
        if not outcome["embedded"]:
            return "unchanged"
    elif item.action == "deduplicate":
        if not repair.repair_duplicates(vault, item.path, item.version, operation=item.operation, receipt=progress):
            if progress is not None:
                progress.update(changed=0, skipped=item.count)
            return "unchanged"
    elif item.action == "review-classification":
        text = read_maybe(situation_dir(vault) / health.UNCLASSIFIED_FILE)
        return "classified" if any(classify(line) != "other" for line in active_fact_lines(text)) else "unchanged"
    elif item.action == "review-scope":
        unindexed_notes(vault)
        return "reviewed"
    elif item.action == "review-retention":
        health.orphan_index_report(vault)
        return "reviewed"
    else:
        raise ValueError("unsupported repair")
    return "ran"


class ProjectionUnavailable(RuntimeError):
    error_class = "unavailable"


class RepairUnverified(RuntimeError):
    error_class = "quarantined"


def _attempt(vault: Path, item: Finding, now: float, case: dict) -> str:
    payload = {"operation": item.operation}
    if item.action in PROJECTIONS:
        outcome = tasks.execute(vault, "doctor:" + item.action, payload, lambda row: _execute(vault, item, case),
                                dependency=PROJECTIONS[item.action], now=now)
        if item.action == "embed" and outcome["result"] != "ok":
            case["degradation"] = "projection-failed" if outcome["result"] == "failed" else outcome["result"]
        return outcome.get("output", "failed")
    try:
        result = _execute(vault, item, case)
    except Exception:
        result = "failed"
    if result == "failed":
        tasks.record_failure(vault, RECHECK, payload, "transient", "repair needs verification", now=now)
    return result


def _receipt(vault: Path, operation: str, outcome: str, reason: str, event_key: str | None = None) -> None:
    action = "recover" if outcome in ("verified", "recovered") else "repair"
    record_audit(vault, "maintenance", action, "doctor", operation=operation, object_key=operation,
                 outcome=outcome, reason_code=reason, event_key=event_key)


def _claim(vault: Path, state: dict, item: Finding, baseline: dict, now: float) -> None:
    case = state["cases"][item.operation]
    if item.action == 'deduplicate':
        case.update(planned=item.count, operation=item.operation)
    patrol_state.begin_attempt(case, baseline)
    _save(vault, state)
    try:
        result = _attempt(vault, item, now, case)
    except (OSError, taskqueue.QueueCorrupt):
        result = "failed"
    patrol_state.record_result(case, result)
    _save(vault, state)
    if case["result"] == "failed":
        _receipt(vault, item.operation, "failed", "write_failed")
    elif case["result"] == "ran" and item.action != "deduplicate":
        _receipt(vault, item.operation, "executed", "repair_applied")


def _finish_projections(vault: Path, state: dict, now: float, frozen: set[str], confirmed: list[Finding]) -> dict:
    """Reconcile committed edits before sending any newly eligible facts to the provider."""
    report = health.doctor(vault, refresh=False)
    known = {row.operation for row in confirmed}
    cases = state["cases"]
    for action in ("refresh-index", "embed"):
        items = findings(report)
        item = next((row for row in items if row.action == action), None)
        if not item:
            continue
        if item.operation not in known:
            report = health.doctor(vault, refresh=False)
            items = findings(report)
            if item not in items:
                return report
        frozen.update(row.target for row in items if row.action == "freeze")
        patrol_state.observe(cases, [item], dt.datetime.fromtimestamp(now).isoformat(), confirmed=True)
        case = cases[item.operation]
        if item.blocked(vault, frozen):
            case["status"] = "blocked"
            break
        if action == "embed":
            if (embed.circuit_open() or case.get('result') == 'failed'
                    or (case.get('result') and not case.get('embedded'))):
                break
        elif case["attempted"]:
            break
        _claim(vault, state, item, {row.identity: row.count for row in items}, now)
        report = health.doctor(vault, refresh=False)
        if case["result"] == "failed":
            break
    return report


@execution_batch
def _retry_stage(vault: Path, action: str, payload: dict) -> None:
    operation = payload["operation"]
    try:
        result = _retry_target(vault, action, payload)
    except ProjectionUnavailable:
        _receipt(vault, operation, "deferred", "blocked")
        raise
    except Exception:
        _receipt(vault, operation, "failed", "recheck_failed" if action == "recheck" else "write_failed")
        raise
    if result == "ran":
        _receipt(vault, operation, "recovered", "repair_applied")


def _retry_target(vault: Path, action: str, payload: dict) -> str | None:
    """Re-read the target. Never replay a claimed canonical edit or a vacuum."""
    report = health.doctor(vault, refresh=False)
    items = findings(report)
    current = next((row for row in items if row.operation == payload["operation"]), None)
    if action == "recheck":
        case = _load(vault)['cases'].get(payload['operation'])
        if current or (case and case['action'] == 'deduplicate' and (
                duplicate_gap(report, case['object']) != 0 or report.get('index', {}).get('stale') != 0
                or any(row.count > case.get('baseline', {}).get(row.identity, 0) for row in items))):
            raise RepairUnverified("repair still unverified; same version cannot be replayed")
        return
    frozen = {row.target for row in items if row.action == "freeze"}
    if "index" in frozen or action in frozen or (current and current.blocked(vault, frozen)):
        raise ProjectionUnavailable("projection frozen")
    if action == "embed" and (not embed.configured() or embed.circuit_open()
                              or any(row.code == "index-stale" for row in items)):
        raise ProjectionUnavailable("embedding unavailable")
    if current is None:
        if action == 'embed' and not patrol_state.vectors_complete(report):
            raise ProjectionUnavailable('embedding coverage not verified')
        if action == "refresh-index" and not report.get("index", {}).get("stale"):
            refresh_ledger(vault)
            _verify_index_retry(vault)
        return
    if current.action != action:
        raise ProjectionUnavailable("projection changed")
    result = _execute(vault, current)
    if action == 'refresh-index':
        _verify_index_retry(vault)
    if action == 'embed':
        checked = health.doctor(vault, refresh=False)
        index = checked.get('index', {})
        if (not patrol_state.vectors_complete(checked) or digest(index['activeVersion']) != current.version
                or any(row.action == 'embed' for row in findings(checked))):
            raise ProjectionUnavailable('embedding coverage not verified')
    return result


def _verify_index_retry(vault: Path) -> None:
    checked = health.doctor(vault, refresh=False)
    if checked.get('index', {}).get('stale') != 0 or any(row.target == 'index' and row.action == 'freeze'
                                                         for row in findings(checked)):
        raise ProjectionUnavailable('index repair not verified')


def retry_handlers(vault: Path) -> dict:
    return {"doctor:" + action: lambda payload, action=action: _retry_stage(vault, action, payload)
            for action in (*PROJECTIONS, "recheck")}


def retry_probes(vault: Path) -> dict:
    def readable(_payload):
        return not any(row.action == "freeze" and row.target == "index"
                       for row in findings(health.doctor(vault, refresh=False)))

    def embedding(_payload):
        return embed.configured() and not embed.circuit_open() and bool(embed.embed_one("health check"))

    return {"index": readable, RECHECK: readable, "embeddings": embedding}


def retry_routes(vault: Path) -> dict:
    handlers, probes = retry_handlers(vault), retry_probes(vault)
    return {kind: tasks.RetryRoute('dispatch._attempt', 'dispatch._retry_stage', dependency,
            'recheck' if kind == RECHECK else 'projection', 'same operation independently rechecked',
            handlers[kind], probes[dependency])
            for kind, dependency in [('doctor:' + action, dep) for action, dep in PROJECTIONS.items()] + [(RECHECK, RECHECK)]}


def _dispatch(vault: Path, state: dict, confirmed: list[Finding], items: list[Finding], govern: Govern,
              now: float) -> dict:
    frozen = {item.target for item in items if item.action == "freeze"}
    unresolved = {case['object'] for case in state['cases'].values() if case['action'] == 'deduplicate'
                  and case['status'] not in patrol_state.CLOSED and (case.get('changed') or case['status'] == 'pending-recovery')}
    if unresolved:
        frozen.update(str(path) for path in indexed_files(vault) if digest(str(path)) in unresolved)
    baseline = {item.identity: item.count for item in items}
    routed = []
    edited = False
    with write_guard.restrict(vault, frozen):
        for item in sorted(confirmed, key=lambda row: row.action == "refresh-index"):
            case = state["cases"][item.operation]
            if item.action in ("freeze", "embed") or case["attempted"]:
                continue
            if edited and item.action == "refresh-index":
                continue
            if item.blocked(vault, frozen):
                case["status"] = "blocked"
                continue
            if item.action in GOVERNANCE:
                routed.append(item)
                continue
            _claim(vault, state, item, baseline, now)
            if item.action == "deduplicate" and case["result"] == "ran":
                edited = True
        for item in routed:
            patrol_state.begin_attempt(state["cases"][item.operation], baseline)
        _save(vault, state)
        outcomes = govern({item.action for item in routed}, frozen)
        for operation, case in state['cases'].items():
            if (case['action'] in PROJECTIONS and case.get('result') == 'failed' and case['status'] not in patrol_state.CLOSED
                    and tasks.is_done(vault, 'doctor:' + case['action'], {'operation': operation})):
                case['status'] = 'checking'
                patrol_state.record_result(case, 'ran')
        for item in routed:
            case = state["cases"][item.operation]
            if item.target == item.scope and item.action in outcomes:
                patrol_state.record_result(case, outcomes[item.action])
        _save(vault, state)
        report = _finish_projections(vault, state, now, frozen, confirmed)
        return {**report, "driftModelCalls": outcomes.get("driftModelCalls"),
                "jobsComplete": outcomes.get("jobsComplete"), "runReason": outcomes.get("runReason")}


@execution_batch
def run(vault: Path, now: dt.datetime, govern: Govern) -> dict:
    """One worker per vault. The ordinary lifecycle jobs consume routed work once."""
    directory = state_path(vault).parent
    directory.mkdir(parents=True, exist_ok=True)
    with file_lock(directory):
        with file_lock(vault):
            journal.recover(vault)
        state = _load(vault)
        run_id = uuid4().hex
        try:
            return _patrol(vault, now, govern, state, run_id)
        except Exception as error:
            error.check_receipt = finished_check(run_id, "failed")
            protected = [case for case in state['cases'].values() if case['action'] == 'deduplicate'
                         and case.get('changed') and case['status'] not in patrol_state.CLOSED]
            if protected:
                for case in protected:
                    case.update(status='pending-recovery', after=None)
                _save(vault, state)
            try:
                atomic_write(projection_path(vault).with_suffix(".pending"), run_id)
            except OSError:
                pass
            raise


def _patrol(vault: Path, now: dt.datetime, govern: Govern, state: dict, run_id: str) -> dict:
    cases = state["cases"]
    checked = dt.datetime.now(dt.timezone.utc).isoformat()
    first = []
    try:
        first = findings(health.doctor(vault, refresh=False))
        current = findings(health.doctor(vault, refresh=False)) if first else []
    except Exception:
        frozen = patrol_state.previous_freezes(vault, cases) | {item.target for item in first if item.action == "freeze"}
        with write_guard.restrict(vault, frozen):
            govern(set(), frozen)
        raise
    patrol_state.observe(cases, first + current, checked)
    initial = {item.operation for item in first}
    confirmed = [item for item in current if item.operation in initial]
    patrol_state.observe(cases, confirmed, checked, confirmed=True)
    report = _dispatch(vault, state, confirmed, current, govern, now.timestamp())
    remaining = findings(report)
    patrol_state.observe(cases, remaining, checked)
    current_operations = {item.operation for item in current}
    patrol_state.observe(cases, [item for item in remaining if item.operation in current_operations], checked, confirmed=True)
    patrol_state.verify(cases, remaining, report, checked)
    vectors = report.get("embeddings", {})
    for item in remaining:
        if item.action == "embed" and vectors.get("reason") == "missing-vectors":
            case = cases[item.operation]
            if case.get("degradation"):
                vectors["reason"] = case["degradation"]
            elif case["status"] == "blocked":
                vectors["reason"] = "frozen"
    check = finished_check(run_id, "complete")
    state["snapshot"] = patrol_state.snapshot(report, check["finishedAt"], cases)
    state["snapshot"]["runId"] = run_id
    _save(vault, state)
    index_frozen = any(item.action == "freeze" and item.target == "index" for item in current + remaining)
    for operation, case in cases.items():
        if index_frozen or case.get("checkedAt") != checked:
            continue
        if case["status"] == "verified":
            _receipt(vault, operation, "verified", "recheck_passed", "verified:" + operation + case["incidentId"])
        elif case["status"] == "pending" and case.get("result") == "ran":
            _receipt(vault, operation, "failed", "recheck_failed", "recheck:" + operation + checked)
        elif case["status"] == "blocked":
            _receipt(vault, operation, "deferred", "blocked", "blocked:" + operation + case.get("incidentId", checked))
    results = [{name: value for name, value in case.items() if name not in ("identity", "baseline")}
               for case in cases.values() if case.get("checkedAt") == checked]
    failed = any(item["status"] == "failed" and item["action"] != "embed" for item in results)
    if failed:
        check["result"] = "failed"
    elif (not report.get("ok") or remaining or vectors.get("status") != "ready" or report.get("jobsComplete") is False
          or any(item["status"] not in ("verified", "not-reproduced") for item in results)):
        check["result"] = "partial"
    published = _publish(vault, state["snapshot"], results, check, report.get("runReason"))
    return {"status": "failed" if failed else "ran", "published": published,
            "cases": results, "issues": len(remaining), "embeddings": vectors, "check": check}
