# -*- coding: utf-8 -*-
"""tasks — ``memory queue`` / ``memory retry`` over core's retry queue (P3).

Item (one per idempotency key; storage in ``infra/taskqueue.py``):

    key                sha256(kind + canonical JSON payload)[:24]
    kind               what to re-run, e.g. ``adapter:tdai-sync``
    payload            the original input (references only — no fact text)
    status             retryable | waiting_human | failed_permanent | done
    error_class        transient | needs_human | permanent
    reason             scrubbed failure text (≤200 chars)
    first_at / last_attempt_at / next_attempt_after (local ISO time)
    attempts / max_attempts

Recording the same failure twice updates ONE item (attempts+1), so repeated
input cannot grow the queue. ``retryable`` items back off exponentially
(5 min doubling, capped at 6 h) and become ``failed_permanent`` at the cap.
``waiting_human`` items are never retried here — conflicts are ruled on with
``memory decide``; nothing in this module adjudicates or writes canonical
notes. A ``done`` item is never re-run.

``memory queue`` is read-only and also shows the existing queues it does not
own: the conflict queue (waiting for a human), the hook queue awaiting digest,
and interrupted promotion claims.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from ...domain.conflict import entry_key
from ...infra import hookstate, taskqueue
from ...infra.vault import read_maybe, situation_dir
from ..govern import source_tx
from ..govern.queue import read_conflicts
from .contract import scrub

RETRYABLE, WAITING_HUMAN, FAILED_PERMANENT, DONE = "retryable", "waiting_human", "failed_permanent", "done"
ERROR_CLASS_STATUS = {"transient": RETRYABLE, "needs_human": WAITING_HUMAN, "permanent": FAILED_PERMANENT}
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 300
BACKOFF_CAP_S = 6 * 3600


def idempotency_key(kind: str, payload: dict) -> str:
    canon = json.dumps({"kind": kind, "payload": payload}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24]


def backoff_seconds(attempts: int) -> int:
    return int(min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** max(0, attempts - 1)))


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def record_failure(vault: Path, kind: str, payload: dict, error_class: str, reason: str,
                   now: float | None = None) -> dict:
    """Record one failed attempt; returns the item as stored."""
    now = time.time() if now is None else now
    key = idempotency_key(kind, payload)
    with taskqueue.locked():
        data = taskqueue.load(vault)
        item = data["items"].get(key)
        if item is not None and item.get("status") == DONE:
            return dict(item)
        if item is None:
            item = {"key": key, "kind": kind, "payload": payload, "first_at": _iso(now),
                    "attempts": 0, "max_attempts": MAX_ATTEMPTS}
        item["attempts"] = int(item.get("attempts", 0)) + 1
        item["last_attempt_at"] = _iso(now)
        item["error_class"] = error_class
        item["reason"] = scrub(reason, vault)[:200]
        status = ERROR_CLASS_STATUS.get(error_class, FAILED_PERMANENT)
        if status == RETRYABLE and item["attempts"] >= int(item.get("max_attempts", MAX_ATTEMPTS)):
            status = FAILED_PERMANENT
            item["reason"] = (item["reason"] + " (retry cap reached)")[:200]
        item["status"] = status
        item["next_after_ts"] = now + backoff_seconds(item["attempts"]) if status == RETRYABLE else None
        item["next_attempt_after"] = _iso(item["next_after_ts"]) if item["next_after_ts"] else None
        data["items"][key] = item
        taskqueue.save(vault, data)
    return dict(item)


def record_success(vault: Path, kind: str, payload: dict, now: float | None = None) -> dict | None:
    """Mark a queued item done; a success that was never queued writes nothing."""
    now = time.time() if now is None else now
    key = idempotency_key(kind, payload)
    with taskqueue.locked():
        data = taskqueue.load(vault)
        item = data["items"].get(key)
        if item is None or item.get("status") == DONE:
            return item
        item.update(status=DONE, done_at=_iso(now), last_attempt_at=_iso(now),
                    attempts=int(item.get("attempts", 0)) + 1, next_after_ts=None, next_attempt_after=None)
        taskqueue.save(vault, data)
    return dict(item)


def is_done(vault: Path, kind: str, payload: dict) -> bool:
    item = taskqueue.load(vault)["items"].get(idempotency_key(kind, payload))
    return bool(item and item.get("status") == DONE)


def _public(item: dict) -> dict:
    keep = ("key", "kind", "status", "error_class", "reason", "attempts", "max_attempts",
            "first_at", "last_attempt_at", "next_attempt_after", "done_at")
    out = {k: item.get(k) for k in keep if k in item}
    out["payload_keys"] = sorted(item.get("payload", {}))
    return out


def hook_queue_pending(vault: Path) -> int:
    queue, done_file = hookstate.queue_path(vault), hookstate.done_path(vault)
    if not queue.is_file():
        return 0
    done = {ln.strip() for ln in read_maybe(done_file).splitlines() if ln.strip()}
    pending = 0
    for raw in read_maybe(queue).splitlines():
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or not hookstate.entry_matches_vault(vault, entry):
            continue
        path = str(entry.get("path", "")).strip()
        if path and Path(path).is_absolute() and path not in done:
            pending += 1
    return pending


def queue_view(vault: Path) -> tuple[str, dict]:
    """Read-only snapshot of every queue the core knows about."""
    items = [_public(i) for i in taskqueue.load(vault)["items"].values()]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    conflicts = [{"key": entry_key(e), "at": e.get("at", ""), "status": WAITING_HUMAN}
                 for e in read_conflicts(vault)]
    records = situation_dir(vault) / source_tx.STATE_DIRNAME / "records"
    data = {
        "retry_queue": {"counts": counts, "items": sorted(items, key=lambda i: i.get("first_at", ""))},
        "conflicts_waiting_human": {"count": len(conflicts), "items": conflicts},
        "hook_queue_pending": hook_queue_pending(vault),
        "interrupted_claims": len(list(records.glob("*.json"))) if records.is_dir() else 0,
    }
    open_items = sum(n for status, n in counts.items() if status != DONE)
    busy = open_items or conflicts or data["hook_queue_pending"] or data["interrupted_claims"]
    return ("ok" if busy else "nothing_due"), data


def _targets(vault: Path, key: str | None) -> list[dict]:
    items = taskqueue.load(vault)["items"]
    if key:
        return [dict(items[key])] if key in items else []
    return [dict(i) for i in items.values() if i.get("status") == RETRYABLE]


def _retry_one(vault: Path, item: dict, handlers: dict, now: float) -> dict:
    out = {"key": item["key"], "kind": item["kind"]}
    status = item.get("status")
    if status == DONE:
        return {**out, "result": "already_done"}
    if status == WAITING_HUMAN:
        return {**out, "result": "refused", "reason": "waiting for a human ruling (memory decide)"}
    if status == FAILED_PERMANENT:
        return {**out, "result": "refused", "reason": "permanent failure; resubmit the input instead"}
    if (item.get("next_after_ts") or 0) > now:
        return {**out, "result": "backoff", "next_attempt_after": item.get("next_attempt_after")}
    handler = handlers.get(item["kind"])
    if handler is None:
        return {**out, "result": "unavailable", "reason": "no handler for this kind in this runtime"}
    try:
        handler(item["payload"])
    except Exception as exc:  # noqa: BLE001 — the queue records it; nothing is swallowed
        error_class = getattr(exc, "error_class", "transient")
        if error_class == "unavailable":
            # The capability is missing in this runtime; that is not an attempt.
            return {**out, "result": "unavailable", "reason": scrub(str(exc), vault)[:200]}
        stored = record_failure(vault, item["kind"], item["payload"], error_class, str(exc), now=now)
        return {**out, "result": "failed", "status": stored["status"], "attempts": stored["attempts"]}
    record_success(vault, item["kind"], item["payload"], now=now)
    return {**out, "result": "ok"}


def retry(vault: Path, *, key: str | None, all_due: bool, handlers: dict,
          now: float | None = None) -> tuple[str, dict]:
    """Re-run one item (``key``) or every due retryable item (``all_due``)."""
    now = time.time() if now is None else now
    if not key and not all_due:
        raise ValueError("retry needs a key or all_due=True")
    targets = _targets(vault, key)
    if key and not targets:
        return "failed", {"results": [], "_errors": [{"type": "KeyError", "code": "unknown-key",
                                                      "message": "no queue item with that key"}]}
    results = [_retry_one(vault, item, handlers, now) for item in targets]
    ok = sum(1 for r in results if r["result"] == "ok")
    bad = sum(1 for r in results if r["result"] in ("failed", "unavailable"))
    data = {"results": results, "ok": ok, "failed": bad}
    if bad and ok:
        return "partial", data
    if bad:
        return "failed", data
    return ("ok" if ok else "nothing_due"), data
