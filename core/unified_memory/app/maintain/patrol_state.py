"""Doctor incident tracking, rechecks and read-only projection data."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from uuid import uuid4

from ...infra import taskqueue
from ...infra.store import index_db_for
from ...infra.store.audit import record_audit
from ...infra.vault import indexed_files
from .findings import GOVERNANCE, REVIEWS, ROUTES, Finding, digest, duplicate_gap


CLOSED = {"verified", "not-reproduced", "superseded"}


def state_path(vault: Path) -> Path:
    return taskqueue.state_dir() / ("doctor-" + taskqueue.vault_tag(vault)) / "patrol.json"


def projection_path(vault: Path) -> Path:
    return index_db_for(vault).with_name(f"doctor-{taskqueue.vault_tag(vault)}.json")


def _linked(case: dict) -> bool:
    receipt = case.get("receipt")
    return bool(receipt and case.get("attemptId") and case.get("incidentId")
                and all(receipt.get(key) == case.get(key) for key in ("attemptId", "incidentId", "version", "action", "result")))


def incident(case: dict) -> dict:
    linked = _linked(case)
    receipt_id = digest([case["incidentId"], case["version"], case["attemptId"]]) if linked else None
    rechecked = linked and case.get("recheckedAttempt") == case["attemptId"]
    status = case["status"]
    result = case.get("result") if linked else None
    action = None
    if status in ("blocked", "frozen"):
        action = status
    elif result in ("ran", "reviewed", "classified", "unchanged", "failed", "partial"):
        action = case["action"]
    elif case.get("attemptId") and not linked:
        action = "claimed"
    verdict = status if status in ("frozen", "blocked", "not-reproduced") else None
    if rechecked:
        verdict = status
    elif action == "claimed":
        verdict = "pending"
    return {"code": case["code"], "scope": ROUTES.get(case["code"], ("unknown",))[0],
            "incidentId": case.get("incidentId"), "since": case.get("since"),
            "receiptId": receipt_id, "recheckId": receipt_id if rechecked else None,
            "action": action, "outcome": result, "verdict": verdict}


def snapshot(report: dict, checked: str, cases: dict) -> dict:
    issues = []
    for issue in report["issues"]:
        code = issue["code"]
        outcomes = {case["status"] for case in cases.values() if case["code"] == code and case.get("after")}
        handling = next((status for status in ("frozen", "blocked", "failed") if status in outcomes), "pending")
        issues.append({"code": code, "severity": issue.get("severity", "warn"), "handling": handling,
                       "message": code, "hint": ""})
    result = {"ok": report.get("ok", False), "checkedAt": checked, "issues": issues}
    result["modelCalls"] = {"drift": report.get("driftModelCalls")}
    if "embeddings" in report:
        result["embeddings"] = report["embeddings"]
        if report["embeddings"].get("reason") in ("not-configured", "circuit-open", "projection-unavailable",
                                                  "provider-unavailable") and not any(
                issue["code"] == "embedding-coverage" for issue in issues):
            issues.append({"code": "embedding-unavailable", "severity": "info", "handling": "degraded",
                           "message": report["embeddings"]["reason"], "hint": ""})
    if "memories" in report.get("index", {}):
        result["index"] = {name: report["index"][name] for name in ("memories", "vectors")}
        for section in ("inbox", "conflicts", "orphanIndexes"):
            result[section] = {"count": report[section]["count"]}
        duplicates = report['canonical']['duplicateLines']
        result['canonical'] = {'duplicateCount': len(duplicates) if duplicates is not None else None}
    return result


def begin_attempt(case: dict, baseline: dict) -> None:
    case.update(attempted=True, attemptId=uuid4().hex, baseline=baseline, status="checking")
    for key in ("receipt", "result", "recheckedAttempt"):
        case.pop(key, None)


def record_result(case: dict, result: str) -> None:
    case["result"] = result
    case["receipt"] = {key: case[key] for key in ("attemptId", "incidentId", "version", "action", "result")}
    if result == "failed":
        case["status"] = "failed"


def vectors_complete(report: dict) -> bool:
    index = report.get('index', {})
    vectors = report.get('embeddings', {})
    return bool(index.get('activeVersion') and not index.get('stale') and not index.get('unreadable')
                and index.get('missingVectors') == 0 and vectors.get('status') == 'ready'
                and vectors.get('activeVersion') == index['activeVersion']
                and vectors.get('eligible') == index.get('eligibleVectors')
                and vectors.get('eligible') is not None and vectors.get('covered') == vectors['eligible'])


def observe(cases: dict, items: list[Finding], now: str, *, confirmed: bool = False) -> None:
    for item in items:
        case = cases.get(item.operation)
        if not case or case["status"] in CLOSED:
            active = next((other for other in cases.values() if other["identity"] == item.identity
                           and other["status"] not in CLOSED), None)
            case = cases[item.operation] = {
                "code": item.code, "object": digest(item.target), "identity": item.identity,
                "version": item.version, "action": item.action, "before": item.count,
                "firstSeen": now, "status": "pending", "attempted": bool(case and case.get("attempted")),
                "incidentId": active.get("incidentId") if active else uuid4().hex,
                "since": active.get("since") if active else None,
            }
        elif "incidentId" not in case or "since" not in case:
            case.update(incidentId=uuid4().hex, since=None, legacy=True)
        case["executor"] = item.executor
        if confirmed and not case.get("since") and not case.get("legacy"):
            case["since"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        case["lastSeen"] = now
        if item.action == "freeze":
            case["status"] = "frozen"


def verify(cases: dict, items: list[Finding], report: dict, now: str) -> None:
    counts = {item.identity: item.count for item in items}
    versions = {item.identity: item.operation for item in items}
    for operation, case in cases.items():
        if case["status"] in CLOSED:
            continue
        edited = case['action'] == 'deduplicate' and case.get('changed')
        if not edited and versions.get(case["identity"], operation) != operation:
            case["status"] = "superseded"
            continue
        case["checkedAt"] = now
        if _linked(case):
            case["recheckedAttempt"] = case["attemptId"]
        case["after"] = counts.get(case["identity"], 0)
        baseline = case.get("baseline", {})
        case["added"] = sorted({item.code for item in items if item.identity != case["identity"]
                                and item.count > baseline.get(item.identity, 0)}) if baseline else []
        if edited:
            gap = duplicate_gap(report, case['object'])
            case['after'] = max(gap, case['after']) if gap is not None else None
            if (gap is None or report.get('index', {}).get('stale') != 0
                    or any(other['action'] == 'refresh-index' and other['status'] == 'failed' for other in cases.values())):
                case['status'] = 'pending-recovery'
                continue
            if case.get('result') == 'failed':
                case['status'] = 'pending-recovery'
                continue
        if case['action'] == 'embed':
            index = report.get('index', {})
            version = index.get('activeVersion')
            if version and digest(version) != case['version']:
                case['status'] = 'superseded'
                continue
            case['after'] = index.get('missingVectors', counts.get(case['identity']))
            if version:
                case.update(committedBatches=index.get('committedBatches'), committedRows=index.get('committedRows'))
            if not vectors_complete(report) or case['identity'] in counts:
                if case['status'] not in ('failed', 'blocked', 'frozen'):
                    case['status'] = 'pending'
                continue
        if case["after"] or case["added"]:
            if case["action"] in REVIEWS and _linked(case) and case.get("result") != "failed":
                case["status"] = REVIEWS[case["action"]]
            elif case["status"] not in ("frozen", "blocked", "failed"):
                case["status"] = "pending"
        else:
            case["status"] = "verified" if _linked(case) and case["result"] == "ran" else "not-reproduced"
            case.pop("baseline", None)


def previous_freezes(vault: Path, cases: dict) -> set[str]:
    """An unavailable recheck cannot lift a previous write restriction."""
    held = {case['object'] for case in cases.values() if case['status'] in ('frozen', 'pending-recovery')}
    if not held:
        return set()
    candidates = {"backfill", "forget", "queue"} | {name for route in ROUTES.values() for name in route}
    for path in indexed_files(vault):
        candidates.update((path.name, str(path), path.relative_to(vault).as_posix()))
    return {target for target in candidates if digest(target) in held}

def case_receipts(vault: Path, cases: dict, checked: str, index_frozen: bool) -> None:
    """Write one audit receipt per case this patrol actually checked."""
    for operation, case in cases.items():
        if index_frozen or case.get("checkedAt") != checked:
            continue
        if case["status"] == "verified":
            record_audit(vault, "maintenance", "recover", "doctor", operation=operation,
                         object_key=operation, outcome="verified", reason_code="recheck_passed",
                         event_key="verified:" + operation + case["incidentId"])
        elif case["status"] == "pending" and case.get("result") == "ran":
            # A governance action that ran and is still pending is an unresolved
            # decision (for example a deferred conflict), not a failed repair.
            # Writing recheck_failed here produced a permanent, misleading
            # '修复失败' activity entry on every catchup while the conflict queue
            # was simply waiting for its next review deadline.
            if case.get("action") not in GOVERNANCE:
                record_audit(vault, "maintenance", "repair", "doctor", operation=operation,
                             object_key=operation, outcome="failed", reason_code="recheck_failed",
                             event_key="recheck:" + operation + checked)
        elif case["status"] == "blocked":
            record_audit(vault, "maintenance", "repair", "doctor", operation=operation,
                         object_key=operation, outcome="deferred", reason_code="blocked",
                         event_key="blocked:" + operation + case.get("incidentId", checked))


def finished_check(run_id: str, result: str, scope: str = "patrol") -> dict:
    return {"runId": run_id, "finishedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "scope": scope, "result": result}
