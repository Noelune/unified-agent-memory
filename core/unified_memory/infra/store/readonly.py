# -*- coding: utf-8 -*-
"""readonly — open the per-vault index without writing a single byte.

``get_conn`` creates the database, runs DDL and switches the journal to WAL,
so every reader that goes through it is a writer as far as the filesystem is
concerned. Dry-run and validation paths need a reader that is not:

  * no database file → ``None`` (callers fall back to their non-index path;
    nothing is created);
  * no ``-wal`` file → ``immutable=1``: SQLite reads the main file as-is and
    creates no ``-wal``/``-shm`` side files (``mode=ro`` alone would create
    and leave both behind on a WAL database);
  * a ``-wal`` file exists (a writer is live or crashed before checkpoint) →
    ``mode=ro``: the side files already exist, so the read adds no file, and
    the committed WAL frames are visible.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from .claims import forget_stats_on, inventory_facts
from .search_index import _IndexScan, _VERIFY_INTERVAL_S
from .schema import index_db_for


def open_readonly(vault: Path) -> sqlite3.Connection | None:
    """A read-only connection to ``vault``'s index, or None when absent/unusable."""
    db_path = index_db_for(vault)
    if not db_path.is_file():
        return None
    wal = db_path.with_name(db_path.name + "-wal")
    flag = "mode=ro" if wal.exists() else "immutable=1"
    uri = f"file:{quote(db_path.as_posix(), safe='/:')}?{flag}"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return conn


def _days_ago(timestamp: float, now: float | None = None) -> float:
    return max(0.0, ((now or time.time()) - timestamp) / 86400)


def orphan_index_report(vault: Path) -> list[dict]:
    """Index DBs under the index dir whose source vault no longer exists.

    A DB is orphaned when it has no docs rows, or when none of the vault paths
    it indexed still exist. The current vault's DB is always excluded, so a
    healthy install reports zero. (Moved verbatim from health._orphan_indexes.)
    """
    current = index_db_for(vault).resolve()
    root = current.parent
    found: list[dict] = []
    for db in sorted(root.glob("index-*.db")):
        try:
            if db.is_symlink() or db.resolve() == current:
                continue
        except OSError:
            continue
        try:
            conn = sqlite3.connect(f"file:{quote(db.as_posix(), safe='/:')}?immutable=1", uri=True)
            try:
                rows = conn.execute("SELECT path FROM docs").fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            rows = None
        if not rows:
            orphaned = True
        else:
            orphaned = not any(Path(str(row[0])).exists() for row in rows)
        if not orphaned:
            continue
        try:
            info = db.stat()
        except OSError:
            found.append({'path': str(db), 'bytes': None, 'ageDays': None, 'status': 'unknown'})
            continue
        found.append({'path': str(db), 'bytes': info.st_size, 'ageDays': round(_days_ago(info.st_mtime), 1),
                      'status': 'unconfirmed' if rows else 'unknown'})
    return found


def index_revision(vault: Path) -> str | None:
    database = index_db_for(vault)
    if not database.is_file():
        return None
    parts = []
    for path in (database, database.with_name(database.name + '-wal')):
        if path.is_symlink():
            raise ValueError('redirected inventory index')
        try:
            info = path.stat()
        except FileNotFoundError:
            parts.append('-')
        else:
            # Windows ctime semantics and dev/ino widths differ across runtimes; align mtime to NTFS 100 ns ticks.
            parts.append(f'{info.st_size}:{info.st_mtime_ns // 100 * 100}')
    return hashlib.sha256('|'.join(parts).encode()).hexdigest()


def inventory_index(vault: Path, day: str, now: float) -> tuple[set[str], dict[str, set[str]]] | None:
    conn = open_readonly(vault)
    if conn is None:
        return None
    try:
        conn.execute('BEGIN')
        versions = {str(path): str(version) for path, version in _IndexScan(vault)._file_versions().items()}
        rows = conn.execute('SELECT d.path, v.version, v.verified_at FROM docs d LEFT JOIN doc_versions v '
                            'ON d.path=v.path AND d.digest=v.digest').fetchall()
        if len(rows) != len(versions) or any(row['version'] is None or versions.get(row['path']) != row['version']
                                            or not 0 <= now - row['verified_at'] < _VERIFY_INTERVAL_S for row in rows):
            return None
        return inventory_facts(conn, set(versions), day)
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        return None
    finally:
        conn.close()


def index_state(vault: Path) -> str:
    """"missing" / "readable" / "unreadable" — for reports, without writing."""
    conn = open_readonly(vault)
    if conn is None:
        return "missing" if not index_db_for(vault).is_file() else "unreadable"
    conn.close()
    return "readable"


def _activity_range(conn: sqlite3.Connection, vault: Path) -> dict:
    scope = hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]
    try:
        row = conn.execute("""SELECT covered_since, last_change_at FROM activity_observation
                            WHERE scope_id=? AND observed_at <= strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')""",
                           (scope,)).fetchone()
    except sqlite3.Error:
        row = None
    return {"activity_covered_since": row[0] if row else None, "last_change_at": row[1] if row else None}


def recall_exclusions(vault: Path, doc: Path, anchors: set[str], day: str) -> tuple[set[str], set[str]]:
    if not index_db_for(vault).exists():
        return set(), set()
    conn = open_readonly(vault)
    if conn is None:
        raise ValueError('claim state unavailable')
    try:
        inactive = {row['line'] for row in conn.execute(
            "SELECT line FROM memories WHERE doc = ? AND (status IS NOT 'active' OR superseded_by IS NOT NULL)",
            (str(doc),),
        )}
        retired = set()
        if anchors:
            placeholders = ','.join('?' * len(anchors))
            retired = {row['id'] for row in conn.execute(
                f"SELECT id FROM claims WHERE id IN ({placeholders}) AND "
                "(status IS NOT 'active' OR valid_from > ? OR valid_to <= ?)", (*anchors, day, day),
            )}
        return inactive, retired
    except sqlite3.Error as error:
        raise ValueError('claim state unavailable') from error
    finally:
        conn.close()


def recall_window(conn, vault: Path, end: datetime, *, observed_since: str | None = None,
                  as_of: datetime | None = None) -> dict | None:
    """The request start owns the window, even when a later delivery completes it."""
    if end.tzinfo is None or (as_of is not None and (as_of.tzinfo is None or as_of < end)):
        return None
    end = end.astimezone(timezone.utc).replace(microsecond=end.microsecond // 1000 * 1000)
    start = end - timedelta(hours=24)
    observed = (as_of or end).astimezone(timezone.utc)
    scope = hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]
    since = None
    try:
        audit_since = _activity_range(conn, vault)['activity_covered_since']
        if observed_since and audit_since:
            bound = datetime.fromisoformat(observed_since)
            if bound.tzinfo and bound <= end:
                since = max(bound.astimezone(timezone.utc), datetime.fromisoformat(audit_since))
    except (ValueError, TypeError):
        since = None
    complete = since is not None and since <= start
    try:
        rows = conn.execute("""SELECT agent, operation_id, action, occurred_at FROM audit
            WHERE scope_id=? AND action LIKE 'recall:%' AND outcome='verified'
            AND occurred_at >= ? AND occurred_at <= ? ORDER BY id""",
            (scope, start.isoformat(timespec='milliseconds'), observed.isoformat(timespec='milliseconds')))
        requests = {}
        for agent, operation, action, timestamp in rows:
            instant = datetime.fromisoformat(timestamp)
            if not agent or not operation or instant.tzinfo is None:
                complete = False
                continue
            key = (agent, operation)
            stage = action.removeprefix('recall:')
            if stage == 'initiated' and start <= instant < end:
                requests.setdefault(key, {'initiated': instant})
                continue
            stages = requests.get(key)
            if not stages or not stages['initiated'] <= instant <= observed:
                continue
            if stage == 'confirmed' and ('admitted' not in stages or instant < stages['admitted']):
                stages['unverified'] = instant
                continue
            if stage in ('adopted', 'not_adopted') or stage.startswith('source:'):
                if 'confirmed' not in stages or instant < stages['confirmed']:
                    continue
            stages.setdefault(stage, instant)
    except (sqlite3.Error, TypeError, ValueError):
        return None
    return _recall_summary(requests, complete, scope, start, end, observed)


def _recall_summary(requests: dict, complete: bool, scope: str, start: datetime, end: datetime,
                    observed: datetime) -> dict | None:
    if not requests and not complete:
        return None
    confirmed = 0
    adopted = 0
    feedback = 0
    sources = {}
    resolved = True
    fallback = False
    normal = True
    for events in requests.values():
        stages = events.keys()
        if {'admitted', 'confirmed'} <= stages:
            confirmed += 1
            if ('adopted' in stages) != ('not_adopted' in stages):
                feedback += 1
                adopted += int('adopted' in stages)
            for category in ('canonical', 'knowledge'):
                if 'source:' + category in stages:
                    sources[category] = sources.get(category, 0) + 1
        elif ('offered' in stages or 'unverified' in stages or 'host_failed' in stages) and 'rejected' not in stages:
            resolved = False
        elif not stages & {'blocked', 'no_candidates', 'rejected', 'search_failed', 'recheck_failed'}:
            resolved = False
        if stages & {'degraded', 'search_failed', 'recheck_failed', 'host_failed'}:
            fallback = True
        if 'normal' not in stages or not stages & {'offered', 'confirmed', 'blocked', 'rejected', 'no_candidates'}:
            normal = False
    return {'scopeId': scope, 'from': start.isoformat(timespec='milliseconds'), 'to': end.isoformat(timespec='milliseconds'),
            'asOf': observed.isoformat(timespec='milliseconds'), 'coverage': 'complete' if complete else 'partial',
            'unit': 'requests', 'initiated': len(requests), 'injected': confirmed if resolved else None,
            'adopted': adopted if adopted or (resolved and feedback and feedback == confirmed) else None,
            'feedbackRequests': feedback or None,
            'feedbackCoverage': feedback / confirmed if complete and resolved and confirmed and feedback else None,
            'bySource': [{'category': category, 'injected': sources[category]} for category in sorted(sources)] or None,
            'degraded': True if fallback else False if complete and requests and normal else None}


def index_snapshot(vault: Path) -> dict | None:
    conn = open_readonly(vault)
    if conn is None:
        return None
    try:
        conn.execute("BEGIN")
        row = conn.execute(
            """SELECT (SELECT COUNT(*) FROM docs) AS files,
                      (SELECT COUNT(*) FROM memories) AS memories,
                      (SELECT COUNT(*) FROM embeddings) AS vectors,
                      (SELECT MIN(v.verified_at)
                         FROM docs AS d
                         JOIN doc_versions AS v
                           ON v.path = d.path AND v.digest = d.digest) AS verified_at,
                      EXISTS(SELECT 1 FROM pragma_module_list WHERE name = 'fts5') AS fts5"""
        ).fetchone()
        snapshot = dict(row)
        snapshot.update(_activity_range(conn, vault))
        snapshot['recall_window'] = recall_window(conn, vault, datetime.now(timezone.utc),
                                                  observed_since=os.environ.get('UNIFIED_MEMORY_RECALL_SINCE'))
        snapshot["doc_paths"] = [
            item["path"] for item in conn.execute("SELECT path FROM docs")
        ]
        return snapshot
    except sqlite3.Error:
        return None
    finally:
        conn.close()


class ReadonlyForgetStats:
    """``forget_stats`` over one read-only connection for a whole scan."""

    def __init__(self, vault: Path):
        self._conn = open_readonly(vault)

    def __call__(self, _vault: Path, doc: str, bare: str) -> tuple[float, int, str] | None:
        if self._conn is None:
            return None
        return forget_stats_on(self._conn, doc, bare)

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
