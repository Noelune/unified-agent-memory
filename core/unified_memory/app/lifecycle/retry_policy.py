"""Per-vault retry policy. The queue owns the clock and persists these transitions."""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from ...domain.conflict import entry_key
from ...infra import taskqueue
from ..govern.queue import read_conflicts


RETRYABLE, WAITING_HUMAN, FAILED_PERMANENT, DONE = "retryable", "waiting_human", "failed_permanent", "done"
QUARANTINED, WAITING_EVIDENCE = "quarantined", "waiting_evidence"
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 300
BACKOFF_CAP_S = 6 * 3600
CIRCUIT_THRESHOLD = 3
COOLDOWN_S = 30 * 60


def iso(timestamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(timestamp))


def backoff_seconds(attempts: int) -> int:
    exponent = min(BACKOFF_CAP_S.bit_length(), max(0, attempts - 1))
    return min(BACKOFF_CAP_S, BACKOFF_BASE_S << exponent)


def backlog_starts(vault: Path) -> list[str]:
    path = taskqueue.queue_path(vault)
    if path.is_symlink():
        raise ValueError('retry queue unavailable')
    if not path.is_file():
        return []
    starts = []
    for key, item in taskqueue.load(vault)['items'].items():
        if item.get('key') != key or item.get('status') not in (
                RETRYABLE, WAITING_HUMAN, WAITING_EVIDENCE, QUARANTINED, FAILED_PERMANENT, DONE):
            raise ValueError('invalid retry entry')
        if item['status'] != DONE:
            starts.append(item['first_at'])
    return starts


def retry_deadline(data: dict, now: float, blocked: set[str] | None = None) -> float | None:
    deadlines = []
    for item in data["items"].values():
        if item.get("status") != RETRYABLE:
            continue
        dependency = item.get("dependency", item["kind"])
        if blocked and blocked.intersection((item["kind"], dependency)):
            continue
        circuit = data.get("circuits", {}).get(dependency, {})
        times = [value for value in (item.get("next_after_ts"), circuit.get("open_until_ts")) if value is not None]
        if any(type(value) not in (int, float) for value in times):
            return None
        if times and max(times) > now:
            deadlines.append(max(times))
    return min(deadlines, default=None)


def wake_deadline(vault: Path, busy: int, now: float, blocked: set[str] | None, all_due: bool) -> float | None:
    """Earliest future retry slot, or soon for a transient dependency lock."""
    if not all_due:
        return None
    deadlines = []
    deadline = retry_deadline(taskqueue.load(vault), now, blocked)
    if deadline is not None:
        deadlines.append(deadline)
    if busy:
        deadlines.append(now + 60)
    return min(deadlines) if deadlines else None


def retry_status(ok: int, bad: int, busy: int, results: list[dict]) -> str:
    """Roll one retry pass into the lifecycle status catchup expects."""
    if bad and ok:
        return "partial"
    if bad:
        return "failed"
    if busy:
        return "partial" if ok else "deferred"
    return ("ok" if ok or any(row['result'] == 'wake' for row in results) else "nothing_due")


def due(vault: Path, now: float, *, schedule: dict | None = None) -> bool:
    """Read-only, including for old queues and expired circuits."""
    data = taskqueue.load(vault)
    if schedule is not None:
        schedule["next_due_ts"] = retry_deadline(data, now)
    for item in data["items"].values():
        if item.get("status") == WAITING_HUMAN:
            return True
        if item.get("status") != RETRYABLE or (item.get("next_after_ts") or 0) > now:
            continue
        circuit = data.get("circuits", {}).get(item.get("dependency", item["kind"]), {})
        if (circuit.get("open_until_ts") or 0) <= now and circuit.get("last_probe_ts", -1) < now:
            return True
    return False


def schedule(item: dict, status: str, now: float) -> None:
    if status == RETRYABLE and item["attempts"] >= min(MAX_ATTEMPTS, item.get("max_attempts", MAX_ATTEMPTS)):
        status = FAILED_PERMANENT
        item["reason"] = item["reason"][:180] + " (retry cap reached)"
    if status == FAILED_PERMANENT:
        item["sealed_at"] = iso(now)
    after = now + backoff_seconds(item["attempts"]) if status == RETRYABLE else None
    item.update(status=status, next_after_ts=after, next_attempt_after=iso(after) if after else None)


def failed(data: dict, dependency: str, now: float) -> None:
    circuit = data.setdefault("circuits", {}).setdefault(dependency, {})
    circuit["failures"] = circuit.get("failures", 0) + 1
    if circuit["failures"] >= CIRCUIT_THRESHOLD or circuit.get("recovering"):
        circuit.update(open_until_ts=now + COOLDOWN_S, probe_after=iso(now + COOLDOWN_S), recovering=False)


def healthy(data: dict, dependency: str) -> bool:
    circuit = data.get("circuits", {}).get(dependency)
    if not circuit or circuit.get("open_until_ts"):
        return False
    if not circuit.get("failures") and not circuit.get("recovering"):
        return False
    circuit.update(failures=0, recovering=False)
    return True


def probe(vault: Path, dependency: str, check, payload: dict, now: float) -> str:
    """Called under the dependency claim. A probe never consumes a queued attempt."""
    if check is None:
        return "probe_unavailable"
    with taskqueue.locked():
        data = taskqueue.load(vault)
        circuit = data["circuits"][dependency]
        if not circuit.get("open_until_ts") or circuit["open_until_ts"] > now:
            return "circuit_open"
        circuit.update(open_until_ts=now + COOLDOWN_S, probe_after=iso(now + COOLDOWN_S),
                       last_probe_ts=now, last_probe_at=iso(now), last_probe="checking")
        taskqueue.save(vault, data)
    try:
        passed = check(payload) is True
    except Exception:
        passed = False
    with taskqueue.locked():
        data = taskqueue.load(vault)
        circuit = data["circuits"][dependency]
        circuit["last_probe"] = "ok" if passed else "failed"
        if passed:
            circuit.update(failures=0, open_until_ts=None, probe_after=None, recovering=True)
        taskqueue.save(vault, data)
    return "probe_ok" if passed else "probe_failed"


def _classify(item: dict, now: float, safe_kinds: set[str], conflicts: set[str]) -> None:
    reason = str(item.get("reason_code") or item.get("reason") or "").strip().lower().replace("-", "_")
    item.update(previous_status=WAITING_HUMAN, reclassified_at=iso(now))
    attempts = item.pop("technical_attempts", max(0, item.get("attempts", 0) - 1))
    if item.get("delivery_unknown"):
        item.update(error_class="quarantined", classification="delivery_unknown", attempts=attempts)
        schedule(item, QUARANTINED, now)
        return
    transient = {"transient", "timeout", "timed out", "rate_limit", "rate limited", "rate_limited",
                 "temporary_io", "429", "超时", "限流", "短时读写失败"}
    if reason in transient and item.get("kind") in safe_kinds and not item.get("delivery_unknown"):
        item.update(error_class="transient", classification="technical", attempts=attempts + 1)
        try:
            last = datetime.fromisoformat(item["last_attempt_at"]).timestamp()
        except (KeyError, ValueError, TypeError):
            last = now
        schedule(item, RETRYABLE, last)
        return
    item["attempts"] = attempts
    if reason in {"conflict", "conflicts_pending", "ambiguous", "insufficient_evidence", "insufficient evidence",
                  "冲突", "证据不足", "判断分歧"}:
        payload = item.get("payload") or {}
        reference = str(payload.get("conflict_key") or payload.get("key") or "")
        linked = bool(reference) and reference in conflicts
        item.update(error_class="evidence", classification="adjudication" if linked else "unlinked_evidence")
        schedule(item, WAITING_EVIDENCE if linked else QUARANTINED, now)
    elif reason in {"permanent", "bad input", "invalid_input", "invalid input", "输入无效"}:
        item.update(error_class="permanent", classification="invalid_input")
        schedule(item, FAILED_PERMANENT, now)
    else:
        classification = "unsafe_replay" if reason in transient else "unclassified"
        if reason in {"audit_failed", "version_mismatch", "integrity", "版本不符", "审计失败"}:
            classification = "integrity"
        item.update(error_class="quarantined", classification=classification)
        schedule(item, QUARANTINED, now)


def migrate(vault: Path, now: float, safe_kinds: set[str], key: str | None) -> int:
    """Only a write pass may reclassify legacy rows; never infer commands from prose."""
    def pending(data):
        return [item for name, item in data["items"].items()
                if (not key or key == name) and item.get("status") == WAITING_HUMAN]

    if not pending(taskqueue.load(vault)):
        return 0
    conflicts = {entry_key(entry) for entry in read_conflicts(vault)}
    with taskqueue.locked():
        data = taskqueue.load(vault)
        waiting = pending(data)
        for item in waiting:
            _classify(item, now, safe_kinds, conflicts)
        if waiting:
            taskqueue.save(vault, data)
        return len(waiting)
