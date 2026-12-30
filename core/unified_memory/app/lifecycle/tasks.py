# -*- coding: utf-8 -*-
"""tasks — ``memory queue`` / ``memory retry`` over core's retry queue (P3).

Item (one per idempotency key; storage in ``infra/taskqueue.py``):

    key                sha256(kind + canonical JSON payload)[:24]
    kind               what to re-run, e.g. ``adapter:tdai-sync``
    payload            the original input (references only — no fact text)
    status             retryable | waiting_evidence | quarantined | failed_permanent | done
    error_class        transient | needs_human | permanent
    reason             scrubbed failure text (≤200 chars)
    first_at / last_attempt_at / next_attempt_after (local ISO time)
    attempts / max_attempts

Recording the same failure twice updates ONE item (attempts+1), so repeated
input cannot grow the queue. ``retryable`` items back off exponentially
(5 min doubling, capped at 6 h) and become ``failed_permanent`` at the cap.
Legacy ``waiting_human`` items are classified before automatic execution.
Nothing in this module adjudicates or writes canonical notes. A ``done``
item is never re-run.

``memory queue`` is read-only and also shows the existing queues it does not
own: the conflict queue (awaiting adjudication), the hook queue awaiting digest,
and interrupted promotion claims.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from ...domain.conflict import entry_key
from ...infra import hookstate, taskqueue
from ...infra.vault import situation_dir
from ..govern import source_tx
from ..govern.queue import read_conflicts
from . import retry_policy as policy
from .contract import scrub
from .retry_policy import (
    BACKOFF_BASE_S, BACKOFF_CAP_S, CIRCUIT_THRESHOLD, COOLDOWN_S, DONE, FAILED_PERMANENT,
    MAX_ATTEMPTS, QUARANTINED, RETRYABLE, WAITING_EVIDENCE, WAITING_HUMAN, backoff_seconds, iso as _iso,
    backlog_starts, due,
)

ERROR_CLASS_STATUS = {"transient": RETRYABLE, "needs_human": WAITING_HUMAN, "permanent": FAILED_PERMANENT,
                      "quarantined": QUARANTINED}


class UnsafeReplay(RuntimeError):
    error_class = 'quarantined'


@dataclass(frozen=True)
class RetryRoute:
    producer: str
    owner: str
    dependency: str
    boundary: str
    evidence: str
    handler: Callable | None = None
    probe: Callable | None = None
    version: str | None = None


OWNER_JOBS = {
    "promote": ("progress.plan", "promotion receipt or daily stamp"),
    "adjudicate": ("decision_tx", "verified transaction stage"),
    "forget": ("demote", "weekly stamp"),
    "drift": ("verify_drift", "daily stamp"),
    "backfill": ("ensure_backfilled", "backfill marker and projection"),
    "queue-digest": ("digest", "queue completion marker"),
    "archive-digest": ("archive_digest_batch", "versioned chunk cursor"),
}


def wake_payload(vault: Path, target: str, version: str, stage: str) -> dict:
    return {"vault": taskqueue.vault_tag(vault), "target": hashlib.sha256(target.encode()).hexdigest(),
            "version": hashlib.sha256(version.encode()).hexdigest(), "stage": stage}


def wake_failure(vault: Path, job: str, payload: dict, now: float | None = None) -> None:
    if job not in OWNER_JOBS:
        raise ValueError("unknown recovery owner")
    kind = "wake:" + job
    now = time.time() if now is None else now
    record_failure(vault, kind, payload, "transient", "owner stage incomplete", now, dependency=kind)


def settle_wakes(vault: Path, job: str, *, now: float | None = None, target: str | None = None,
                 version: str | None = None, stale: bool = False) -> None:
    now = time.time() if now is None else now
    kind = "wake:" + job
    identity = wake_payload(vault, target or '', version or '', '')
    def matching(data):
        for item in data['items'].values():
            if item.get('kind') != kind or item.get('status') != RETRYABLE:
                continue
            payload = item['payload']
            if payload.get('vault') != identity['vault'] or (target and payload.get('target') != identity['target']):
                continue
            if version and payload.get('version') != identity['version']:
                continue
            yield item
    if not any(matching(taskqueue.load(vault))):
        return
    with taskqueue.locked():
        data = taskqueue.load(vault)
        for item in matching(data):
            if stale:
                item.update(classification='source_changed', error_class='quarantined', reason='source no longer matches')
                policy.schedule(item, QUARANTINED, now)
            else:
                item['done_at'] = _iso(now)
                policy.schedule(item, DONE, now)
        taskqueue.save(vault, data)


def retire_sources(vault: Path, job: str, sources: set[str], *, version: str | None = None) -> int:
    targets = {hashlib.sha256(source.encode()).hexdigest() for source in sources}
    expected = hashlib.sha256(version.encode()).hexdigest() if version else None
    def obsolete(item):
        if item.get('kind') != 'wake:' + job or item.get('status') != RETRYABLE:
            return False
        payload = item['payload']
        if expected:
            return payload['target'] in targets and payload['version'] != expected
        return payload['target'] not in targets
    if not any(map(obsolete, taskqueue.load(vault)['items'].values())):
        return 0
    with taskqueue.locked():
        data = taskqueue.load(vault)
        retired = [item for item in data['items'].values() if obsolete(item)]
        for item in retired:
            item.update(classification='source_changed', error_class='quarantined', reason='source missing or changed')
            policy.schedule(item, QUARANTINED, time.time())
        if retired:
            taskqueue.save(vault, data)
        return len(retired)


def _log_attempt(item: dict, now: float, result: str) -> None:
    attempt = item.pop('pending_attempt', None) or uuid4().hex
    item.setdefault('history', []).append({'id': attempt, 'at': _iso(now), 'result': result})


def idempotency_key(kind: str, payload: dict) -> str:
    canon = json.dumps({"kind": kind, "payload": payload}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24]


def _new(kind: str, payload: dict, dependency: str, now: float) -> dict:
    return {"key": idempotency_key(kind, payload), "kind": kind, "payload": payload,
            "dependency": dependency, "first_at": _iso(now), "attempts": 0, "max_attempts": MAX_ATTEMPTS}


def record_failure(vault: Path, kind: str, payload: dict, error_class: str, reason: str,
                   now: float | None = None, *, dependency: str | None = None, uncertain: bool = False) -> dict:
    """Record one failed attempt; returns the item as stored."""
    now = time.time() if now is None else now
    key = idempotency_key(kind, payload)
    with taskqueue.locked():
        data = taskqueue.load(vault)
        item = data["items"].get(key)
        if item is not None and item.get("status") != RETRYABLE:
            return dict(item)
        if item is None:
            item = _new(kind, payload, dependency or kind, now)
        dependency = item.setdefault("dependency", dependency or kind)
        if error_class not in ("needs_human", "quarantined"):
            item["attempts"] = int(item.get("attempts", 0)) + 1
            _log_attempt(item, now, error_class)
        else:
            item["technical_attempts"] = item["attempts"]
        item["last_attempt_at"] = _iso(now)
        item["error_class"] = error_class
        item["reason"] = scrub(reason, vault)[:200]
        if error_class == "transient" and not kind.startswith('wake:'):
            policy.failed(data, dependency, now)
        if uncertain:
            item["delivery_unknown"] = True
            item["classification"] = "delivery_unknown"
            error_class = item['error_class'] = 'quarantined'
        else:
            item.pop("delivery_unknown", None)
        policy.schedule(item, ERROR_CLASS_STATUS.get(error_class, FAILED_PERMANENT), now)
        data["items"][key] = item
        taskqueue.save(vault, data)
    return dict(item)


def record_success(vault: Path, kind: str, payload: dict, now: float | None = None, *,
                   dependency: str | None = None) -> dict | None:
    """Close a queued item; a fresh successful call also breaks a failure streak."""
    now = time.time() if now is None else now
    key = idempotency_key(kind, payload)
    with taskqueue.locked():
        data = taskqueue.load(vault)
        item = data["items"].get(key)
        if item and item.get("status") == DONE:
            return item
        changed = policy.healthy(data, (item or {}).get("dependency") or dependency or kind)
        if item is None:
            if changed:
                taskqueue.save(vault, data)
            return None
        item.update(status=DONE, done_at=_iso(now), last_attempt_at=_iso(now),
                    attempts=int(item.get("attempts", 0)) + 1, next_after_ts=None, next_attempt_after=None)
        _log_attempt(item, now, 'done')
        item.pop("delivery_unknown", None)
        taskqueue.save(vault, data)
    return dict(item)


def mark_delivery(vault: Path, kind: str, payload: dict, pending: bool) -> None:
    """A crashed post-commit retry has an unknown outcome, not permission to send again."""
    key = idempotency_key(kind, payload)
    with taskqueue.locked():
        data = taskqueue.load(vault)
        item = data["items"].get(key)
        if pending and item is None:
            item = _new(kind, payload, kind, time.time())
            item.update(status=RETRYABLE, reason='delivery in progress')
            data['items'][key] = item
        if item and item.get("status") == RETRYABLE:
            if pending:
                item["delivery_unknown"] = True
                item['pending_attempt'] = uuid4().hex
            else:
                item.pop("delivery_unknown", None)
            taskqueue.save(vault, data)


def is_done(vault: Path, kind: str, payload: dict) -> bool:
    item = taskqueue.load(vault)["items"].get(idempotency_key(kind, payload))
    return bool(item and item.get("status") == DONE)


def _public(item: dict) -> dict:
    keep = ("key", "kind", "status", "error_class", "reason", "attempts", "max_attempts",
            "first_at", "last_attempt_at", "next_attempt_after", "done_at", "dependency", "sealed_at",
            "classification", "previous_status", "reclassified_at", "delivery_unknown", "history")
    out = {k: item.get(k) for k in keep if k in item}
    out["payload_keys"] = sorted(item.get("payload", {}))
    return out


def hook_queue_pending(vault: Path) -> int:
    return len(hookstate.pending_entries(vault))


def queue_view(vault: Path) -> tuple[str, dict]:
    """Read-only snapshot of every queue the core knows about."""
    queue = taskqueue.load(vault)
    items = [_public(item) for item in queue["items"].values()]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    conflicts = [{"key": entry_key(e), "at": e.get("at", ""), "status": WAITING_EVIDENCE}
                 for e in read_conflicts(vault)]
    records = situation_dir(vault) / source_tx.STATE_DIRNAME / "records"
    data = {
        "retry_queue": {"counts": counts, "items": sorted(items, key=lambda row: row.get("first_at", "")),
                        "circuits": queue.get("circuits", {})},
        "conflicts_waiting_human": {"count": len(conflicts), "items": conflicts},
        "hook_queue_pending": hook_queue_pending(vault),
        "interrupted_claims": len(list(records.glob("*.json"))) if records.is_dir() else 0,
    }
    open_items = sum(n for status, n in counts.items() if status != DONE)
    busy = open_items or conflicts or data["hook_queue_pending"] or data["interrupted_claims"]
    return ("ok" if busy else "nothing_due"), data


def _defer(vault: Path, kind: str, payload: dict, dependency: str, now: float, after: float) -> None:
    item = _new(kind, payload, dependency, now)
    item.update(status=RETRYABLE, reason="circuit open", next_after_ts=after, next_attempt_after=_iso(after))
    with taskqueue.locked():
        data = taskqueue.load(vault)
        if item["key"] not in data["items"]:
            data["items"][item["key"]] = item
            taskqueue.save(vault, data)


def _attempt(vault: Path, kind: str, payload: dict, dependency: str, handler, now: float) -> dict:
    try:
        output = handler(payload)
    except Exception as exc:
        error_class = getattr(exc, "error_class", "transient")
        if error_class == "unavailable":
            return {"result": "unavailable", "reason": scrub(str(exc), vault)[:200], "error_class": error_class}
        stored = record_failure(vault, kind, payload, error_class, str(exc), now=now, dependency=dependency,
                                uncertain=getattr(exc, "delivery_unknown", False))
        return {"result": "failed", "status": stored["status"], "attempts": stored["attempts"],
                "error_class": error_class, "reason": stored["reason"]}
    record_success(vault, kind, payload, now=now, dependency=dependency)
    return {"result": "ok", "output": output}


def execute(vault: Path, kind: str, payload: dict, handler, *, now: float | None = None,
            dependency: str | None = None, retry_key: str | None = None, probe=None) -> dict:
    """One admission gate for producers, CLI retries and background work."""
    now = time.time() if now is None else now
    dependency = dependency or kind
    key = idempotency_key(kind, payload)
    with taskqueue.executing(vault, dependency, wait=not retry_key) as acquired:
        if not acquired:
            return {"result": "busy"}
        data = taskqueue.load(vault)
        item = data["items"].get(key)
        if retry_key and (retry_key != key or not item):
            return {"result": "refused", "reason": "queue identity changed"}
        if item:
            if item["status"] == DONE:
                return {"result": "already_done"}
            if item["status"] != RETRYABLE or item.get("dependency", dependency) != dependency:
                return {"result": "refused", "status": item["status"]}
            if (item.get("next_after_ts") or 0) > now:
                return {"result": "backoff", "next_attempt_after": item.get("next_attempt_after")}
            if item.get("delivery_unknown"):
                with taskqueue.locked():
                    data = taskqueue.load(vault)
                    current = data["items"][key]
                    if current.get("status") == RETRYABLE:
                        current.update(classification="delivery_unknown", error_class="quarantined")
                        policy.schedule(current, QUARANTINED, now)
                        taskqueue.save(vault, data)
                return {"result": "refused", "status": QUARANTINED}
        circuit = data.get("circuits", {}).get(dependency, {})
        until = circuit.get("open_until_ts")
        if until or circuit.get("last_probe_ts", -1) >= now:
            if not item:
                _defer(vault, kind, payload, dependency, now, max(until or now, now))
            if retry_key and until and until <= now:
                return {"result": policy.probe(vault, dependency, probe, payload, now)}
            return {"result": "circuit_open", "probe_after": circuit.get("probe_after")}
        if handler is None:
            return {"result": "unavailable", "reason": "no handler for this kind in this runtime"}
        return _attempt(vault, kind, payload, dependency, handler, now)


def retry(vault: Path, *, key: str | None, all_due: bool, handlers: dict,
          now: float | None = None, probes: dict | None = None, safe_kinds: set[str] | None = None,
          blocked: set[str] | None = None, registry: dict[str, RetryRoute] | None = None) -> tuple[str, dict]:
    """Re-run one item (``key``) or every due retryable item (``all_due``)."""
    now = time.time() if now is None else now
    if not key and not all_due:
        raise ValueError("retry needs a key or all_due=True")
    migrated = policy.migrate(vault, now, safe_kinds or set(), key)
    queue = taskqueue.load(vault)
    items = queue["items"]
    targets = [item for name, item in items.items() if (name == key if key else item.get("status") == RETRYABLE)]
    if key and not targets:
        return "failed", {"results": [], "_errors": [{"type": "KeyError", "code": "unknown-key",
                                                      "message": "no queue item with that key"}]}
    results = []
    for item in targets:
        kind = item["kind"]
        dependency = item.get("dependency", kind)
        route = (registry or {}).get(kind)
        if blocked and blocked.intersection((kind, dependency)):
            result = {"result": "frozen"}
        elif item.get("status") == RETRYABLE and (item.get("next_after_ts") or 0) > now:
            result = {"result": "backoff", "next_attempt_after": item.get("next_attempt_after")}
        elif registry is not None and item.get('status') == RETRYABLE and not item.get('delivery_unknown'):
            if not route or route.boundary == 'unimplemented':
                result = {'result': 'unavailable', 'reason': 'no implemented owner'}
            elif route.dependency != dependency or item['key'] != idempotency_key(kind, item['payload']):
                result = {'result': 'unavailable', 'reason': 'queue identity changed'}
            elif route.boundary == 'wake':
                if item['payload'].get('vault') == taskqueue.vault_tag(vault):
                    result = {'result': 'wake', 'owner': route.owner, 'stage': item['payload']['stage']}
                else:
                    result = {'result': 'unavailable', 'reason': 'foreign wake'}
            elif route.version and item['payload'].get('version') != route.version:
                record_failure(vault, kind, item['payload'], 'quarantined', 'producer version changed', now)
                result = {'result': 'refused', 'reason': 'producer version changed'}
            elif not route.probe:
                result = {'result': 'probe_unavailable', 'reason': 'no safe probe; delivery suspended'}
            else:
                result = execute(vault, kind, item['payload'], route.handler, now=now, dependency=dependency,
                                 retry_key=item['key'], probe=route.probe)
        else:
            result = execute(vault, kind, item["payload"], handlers.get(kind), now=now, dependency=dependency,
                             retry_key=item["key"], probe=(probes or {}).get(dependency))
        result.pop("output", None)
        results.append({"key": item["key"], "kind": kind, **result})
    ok = sum(1 for result in results if result["result"] == "ok")
    bad = sum(1 for result in results if result["result"] in ("failed", "unavailable", "probe_failed", "probe_unavailable", "refused"))
    probes_run = sum(1 for result in results if result["result"] in ("probe_ok", "probe_failed"))
    data = {"results": results, "ok": ok, "failed": bad, "reclassified": migrated, "probes": probes_run}
    if all_due and all(result["result"] in ("backoff", "frozen") for result in results):
        deadline = policy.retry_deadline(queue, now, blocked)
        if deadline is not None:
            data["next_due_ts"] = deadline
    if bad and ok:
        return "partial", data
    if bad:
        return "failed", data
    return ("ok" if ok or any(row['result'] == 'wake' for row in results) else "nothing_due"), data
