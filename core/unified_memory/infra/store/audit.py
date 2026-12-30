# -*- coding: utf-8 -*-
"""audit — the hash-chained audit log (moved verbatim from index.py, B2).

Every write path appends here: submit, promote, supersede, decide, forget,
repair, digest. ``memory audit --verify`` recomputes the chain; a row edited
after the fact breaks it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from uuid import uuid4

from .readonly import open_readonly
from .schema import get_conn, index_db_for


_batch = ContextVar("activity_batch", default=None)
_REASONS = {"submitted", "duplicate", "extracted", "accepted", "decision", "postponed", "decay",
            "deduplicated", "write_failed", "unavailable", "repair_applied", "recheck_passed",
            "recheck_failed", "blocked", "budget", "no_change"}
_COLUMNS = ("batch_id", "event_id", "operation_id", "attempt_id", "scope_id", "object_id",
            "occurred_at", "outcome", "reason_code")
_FACT_CHANGES = {"submit", "digest", "promote", "demote", "delete", "forget", "restore", "recover",
                 "repair", "duplicate-facts", "decide:用新", "decide:保留旧", "decide:并存"}
_OBSERVATIONS = {"read", "search", "check", "inspect", "verify", "submit-duplicate", "decide:跳过", "decide:暂缓"}


def execution_batch(function):
    @wraps(function)
    def run(*args, **kwargs):
        if _batch.get() is not None:
            return function(*args, **kwargs)
        previous = _batch.set(uuid4().hex)
        try:
            return function(*args, **kwargs)
        finally:
            _batch.reset(previous)
    return run


def _identity(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def audit_entry_hash(
    prev_hash: str | None, at: str, agent: str, action: str, target: str, detail: str,
    receipt: tuple = (),
) -> str:
    """Chain hash for one audit row (see record_audit)."""
    parts = [prev_hash or "", at, agent, action, target, detail]
    if receipt and receipt[1] is not None:
        parts.append(json.dumps(receipt, separators=(",", ":")))
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _append_audit_row(
    conn: sqlite3.Connection, agent: str, action: str, target: str, detail: str, receipt: tuple,
) -> None:
    """Insert one audit row inside the CALLER's transaction.

    The chain read and the insert share the caller's transaction so two
    concurrent writers cannot fork the chain. Migration code calls this
    directly (record_audit would re-enter get_conn mid-migration).
    """
    at = datetime.fromisoformat(receipt[6]).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    _ensure_activity_range(conn)
    previous = conn.execute("SELECT * FROM activity_observation WHERE scope_id=?", (receipt[4],)).fetchone()
    prev = conn.execute(
        "SELECT entry_hash FROM audit ORDER BY id DESC LIMIT 1"
    ).fetchone()
    prev_hash = prev["entry_hash"] if prev is not None else None
    inserted = conn.execute(
        "INSERT INTO audit (at, agent, action, target, detail, prev_hash, entry_hash, "
        "batch_id, event_id, operation_id, attempt_id, scope_id, object_id, occurred_at, outcome, reason_code) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            at,
            agent,
            action,
            target,
            detail,
            prev_hash,
            audit_entry_hash(prev_hash, at, agent, action, target, detail, receipt),
            *receipt,
        ),
    )
    _advance_activity(conn, inserted.lastrowid, action, receipt, previous)


def _ensure_activity_range(conn: sqlite3.Connection) -> None:
    if conn.execute("""SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger' AND tbl_name='audit'
                        AND name IN ('activity_range_delete','activity_range_update','activity_range_insert')""").fetchone()[0] == 3:
        return
    conn.execute("""CREATE TABLE IF NOT EXISTS activity_range (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1), scope_id TEXT NOT NULL,
        first_id INTEGER NOT NULL, last_id INTEGER NOT NULL, covered_since TEXT NOT NULL,
        observed_at TEXT NOT NULL, last_change_at TEXT)""")
    conn.execute("DELETE FROM activity_range")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS activity_range_delete AFTER DELETE ON audit
        BEGIN DELETE FROM activity_range WHERE last_id >= OLD.id AND first_id <= OLD.id; END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS activity_range_update AFTER UPDATE ON audit
        BEGIN DELETE FROM activity_range WHERE last_id >= OLD.id AND first_id <= OLD.id; END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS activity_range_insert AFTER INSERT ON audit
        BEGIN DELETE FROM activity_range; END""")
    conn.execute("""CREATE VIEW IF NOT EXISTS activity_observation AS
        SELECT scope_id, first_id, last_id, covered_since, observed_at, last_change_at FROM activity_range
        WHERE last_id = (SELECT MAX(id) FROM audit) AND first_id <= last_id
          AND (SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger' AND tbl_name='audit'
               AND name IN ('activity_range_delete','activity_range_update','activity_range_insert')) = 3
          AND covered_since = strftime('%Y-%m-%dT%H:%M:%f+00:00', covered_since)
          AND observed_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', observed_at)
          AND covered_since <= observed_at
          AND (last_change_at IS NULL OR (last_change_at <= observed_at
               AND last_change_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', last_change_at)))""")


def _advance_activity(conn: sqlite3.Connection, row_id: int, action: str, receipt: tuple,
                      previous: sqlite3.Row | None) -> None:
    scope, occurred, outcome = receipt[4], receipt[6], receipt[7]
    event = datetime.fromisoformat(occurred)
    now = datetime.now(timezone.utc)
    if (not scope or not receipt[1] or event.utcoffset() is None or event > now
            or (outcome in {"executed", "recovered"} and action not in _FACT_CHANGES and action not in _OBSERVATIONS)):
        return
    stamp = now.isoformat(timespec="milliseconds")
    if previous and previous["observed_at"] > stamp:
        return
    if previous and previous["last_id"] != row_id - 1:
        previous = None
    first = previous["first_id"] if previous else row_id
    since = previous["covered_since"] if previous else stamp
    last = previous["last_change_at"] if previous else None
    if action in _FACT_CHANGES and outcome in {"executed", "recovered"}:
        last = max(last or "", event.astimezone(timezone.utc).isoformat(timespec="milliseconds"))
    conn.execute("INSERT INTO activity_range VALUES (1, ?, ?, ?, ?, ?, ?)",
                 (scope, first, row_id, since, stamp, last))


def record_audit(vault: Path, agent: str, action: str, target: str, detail: str = "", *,
                 operation: str | None = None, object_key: str | None = None, event_key: str | None = None,
                 outcome: str = "executed", reason_code: str | None = None, occurred_at: datetime | None = None) -> bool:
    """Append one hash-chained audit row (its own transaction).

    Every write path calls this: submit, promote, supersede, decide, forget,
    repair, digest. ``memory audit --verify`` recomputes the chain; a row
    edited after the fact breaks it. Failures here must never undo the write
    being audited, so errors are swallowed after printing a warning.
    """
    if outcome not in {"executed", "failed", "deferred", "recovered", "verified", "unchanged"}:
        raise ValueError("invalid activity outcome")
    scope = hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]
    event = _identity(scope, event_key) if event_key else uuid4().hex
    receipt = (
        _batch.get() or uuid4().hex, event, _identity(scope, operation) if operation else None,
        uuid4().hex, scope, _identity(scope, object_key or target) if object_key or target else None,
        (occurred_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="milliseconds"), outcome,
        reason_code if reason_code in _REASONS else None,
    )
    try:
        conn = get_conn(vault)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if event_key:
                saved = conn.execute(
                    "SELECT action, operation_id, object_id, outcome FROM audit WHERE scope_id=? AND event_id=?",
                    (scope, event),
                ).fetchone()
                if saved is not None:
                    return tuple(saved) == (action, receipt[2], receipt[5], outcome)
            _append_audit_row(conn, agent, action, target, detail, receipt)
            conn.commit()
            return True
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        print("warning: audit row not written", file=sys.stderr)
        return False


def recall_trace() -> dict | None:
    if os.environ.get('UNIFIED_MEMORY_RECALL_MODE') != 'write':
        return None
    try:
        trace = json.loads(os.environ.get('UNIFIED_MEMORY_RECALL_TRACE', ''))
    except ValueError:
        return None
    return trace if isinstance(trace, dict) else None


def record_recall(vault: Path, trace: dict | None, stage: str, reason: str = '', *, at: datetime | None = None) -> bool:
    """Store only bounded, scoped request metadata; an attempt is not another request."""
    if not trace or set(trace) != {'scopeId', 'agentId', 'requestId', 'startedAt'}:
        return False
    if (trace['scopeId'] != hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]
            or any(not isinstance(trace[key], str) or not re.fullmatch('[a-f0-9]{64}', trace[key])
                   for key in ('agentId', 'requestId'))):
        return False
    if stage not in {'initiated', 'normal', 'degraded', 'no_candidates', 'admitted', 'blocked', 'offered',
                     'confirmed', 'rejected', 'search_failed', 'recheck_failed', 'host_failed',
                     'adopted', 'not_adopted', 'source:canonical', 'source:knowledge'}:
        return False
    if reason not in {'', 'lexical_only', 'circuit_open', 'query_unavailable', 'vector_error', 'graph_error'}:
        return False
    try:
        started = datetime.fromisoformat(trace['startedAt'])
        observed = at or datetime.now(timezone.utc)
        if started.tzinfo is None or observed.tzinfo is None or started > observed:
            return False
        agent = trace['agentId']
        operation = 'recall:' + agent + ':' + trace['requestId']
        return record_audit(vault, agent, 'recall:' + stage, 'automatic', reason,
                            operation=operation, object_key=agent, event_key=operation + ':' + stage,
                            occurred_at=started if stage == 'initiated' else observed, outcome='verified')
    except (OSError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        return False


def record_host_receipt(vault: Path, trace: dict | None, stage: str) -> bool:
    if stage not in {'blocked', 'offered', 'confirmed', 'rejected', 'search_failed', 'recheck_failed', 'host_failed'}:
        return False
    if stage != 'confirmed' and not record_recall(vault, trace, 'initiated'):
        return False
    if not record_recall(vault, trace, stage):
        return False
    raw = os.environ.get('UNIFIED_MEMORY_RECALL_FEEDBACK')
    if stage != 'confirmed' or not raw:
        return True
    try:
        feedback = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(feedback, dict) or not feedback.keys() <= {'adopted', 'injectedSources'}:
        return False
    sources = feedback.get('injectedSources', [])
    if not isinstance(sources, list) or any(source not in ('canonical', 'knowledge') for source in sources):
        return False
    if 'adopted' in feedback:
        if type(feedback['adopted']) is not bool:
            return False
        if not record_recall(vault, trace, 'adopted' if feedback['adopted'] else 'not_adopted'):
            return False
    return all(record_recall(vault, trace, 'source:' + source) for source in sorted(set(sources)))


def _read_rows(vault: Path, limit: int, *, ascending: bool = False) -> list[dict]:
    if not index_db_for(vault).is_file():
        return []
    conn = open_readonly(vault)
    if conn is None:
        raise sqlite3.DatabaseError("audit unavailable")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(audit)")}
        if not columns:
            return []
        selected = [name if name in columns else "NULL AS " + name for name in (
            "id", "at", "agent", "action", "target", "detail", "prev_hash", "entry_hash", *_COLUMNS,
        )]
        order = "ASC" if ascending else "DESC"
        query = "SELECT " + ", ".join(selected) + " FROM audit ORDER BY id " + order + " LIMIT ?"
        return [dict(row) for row in conn.execute(query, (int(limit) if limit and limit > 0 else -1,))]
    finally:
        conn.close()


def audit_rows(vault: Path, limit: int = 0) -> list[dict]:
    """Audit rows, newest first (bounded fetch; filters happen in the caller)."""
    return _read_rows(vault, limit)


def audit_verify(vault: Path) -> tuple[bool, str]:
    """Recompute the hash chain from the first entry.

    Rows written before the chain existed carry NULL hashes; they are history,
    not tampering, and verification starts strict at the first chained row.
    """
    prev: str | None = None
    for row in _read_rows(vault, 0, ascending=True):
        if row["entry_hash"] is None:
            continue
        want = audit_entry_hash(
            prev, row["at"], row["agent"], row["action"], row["target"], row["detail"],
            tuple(row[name] for name in _COLUMNS),
        )
        if row["prev_hash"] != prev or row["entry_hash"] != want:
            return False, f"entry #{row['id']} does not follow the chain"
        prev = row["entry_hash"]
    return True, ""
