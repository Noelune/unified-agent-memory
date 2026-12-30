# -*- coding: utf-8 -*-
"""maintain — diagnostics + reversible derived-data pruning (B2).

The storage half of health.py's doctor/gc: index counters, orphan index
databases, retention pruning and VACUUM. Nothing here touches canonical
notes; every statement is a literal inline at its call site.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from .. import journal, vector_scope, write_guard
from ..vault import atomic_create, file_lock
from .claims import vector_progress
from .readonly import open_readonly, orphan_index_report
from .schema import get_conn, index_db_for
from .search_index import INDEX_LOGIC_VERSION

StorageError = sqlite3.Error


def index_counts(vault: Path) -> dict:
    """The doctor's index counters (one connection, all read-only)."""
    conn = get_conn(vault)
    try:
        conn.execute('BEGIN')
        return {**_counts(conn), **_vector_counts(conn, vault)}
    finally:
        conn.close()


def _counts(conn: sqlite3.Connection) -> dict:
    return {
        "journalMode": conn.execute("PRAGMA journal_mode").fetchone()[0],
        "docs": conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0],
        "memories": conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
        "active": conn.execute("SELECT COUNT(*) FROM memories WHERE status = 'active'").fetchone()[0],
        "superseded": conn.execute("SELECT COUNT(*) FROM memories WHERE status = 'superseded'").fetchone()[0],
        "vectors": conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0],
        "accesses": conn.execute("SELECT COUNT(*) FROM access_log").fetchone()[0],
    }


def _unknown_vectors() -> dict:
    return {'activeVersion': None, 'eligibleVectors': None, 'missingVectors': None,
            'committedBatches': None, 'committedRows': None}


def _vector_counts(conn: sqlite3.Connection, vault: Path) -> dict:
    try:
        eligible = vector_scope.vector_filter(vault)
    except (OSError, ValueError, RuntimeError):
        return _unknown_vectors()
    version = hashlib.sha256(INDEX_LOGIC_VERSION.encode())
    total = missing = 0
    for memory_id, line, revision, vector_id in conn.execute(
        "SELECT m.id, m.line, m.version, e.memory_id FROM memories m "
        "LEFT JOIN embeddings e ON m.id = e.memory_id "
        "WHERE m.status = 'active' AND m.superseded_by IS NULL ORDER BY m.id"
    ):
        if eligible(line):
            version.update(f"{memory_id}:{revision}\n".encode())
            total += 1
            missing += vector_id is None
    identity = version.hexdigest()
    progress = vector_progress(conn, identity)
    if progress and progress['rows'] > total - missing:
        progress = None
    return {'activeVersion': identity, 'eligibleVectors': total, 'missingVectors': missing,
            'committedBatches': progress['batches'] if progress else None,
            'committedRows': progress['rows'] if progress else None}


def inspect_index(vault: Path, documents: dict[str, str]) -> dict:
    """Compare one read-only projection to the source digests, without repairing it."""
    path = index_db_for(vault)
    conn = open_readonly(vault)
    if conn is None:
        if path.exists():
            return {"unreadable": True, **_unknown_vectors()}
        return {"stale": max(1, len(documents)), "bytes": 0, **_unknown_vectors()}
    try:
        conn.execute("BEGIN")
        counts = _counts(conn)
        actual = dict(conn.execute("SELECT path, digest FROM docs"))
        stale = sum(actual.get(name) != documents.get(name) for name in actual.keys() | documents.keys())
        temporal = conn.execute("SELECT value FROM index_meta WHERE key = 'temporal_date'").fetchone()
        today = time.strftime("%Y-%m-%d")
        if not temporal or temporal[0] != today:
            stale = max(stale, 1)
            counts["effectiveDate"] = today
        logic = conn.execute("SELECT value FROM index_meta WHERE key = 'logic_version'").fetchone()
        if not logic or logic[0] != INDEX_LOGIC_VERSION:
            stale = max(stale, 1)
            counts['effectiveDate'] = today
        vectors = _unknown_vectors() if stale else _vector_counts(conn, vault)
        return {**counts, "bytes": path.stat().st_size, "stale": stale, **vectors}
    except sqlite3.Error:
        return {"unreadable": True, **_unknown_vectors()}
    finally:
        conn.close()


_ROWS = {
    'access': 'SELECT memory_id, at, event FROM access_log WHERE at < ? ORDER BY memory_id, at, event',
    'cache': 'SELECT query_hash, at, model_id, hex(vector) FROM query_cache WHERE at < ? ORDER BY query_hash',
}


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _cleanup_db(vault: Path, *, write: bool = False):
    path = index_db_for(vault)
    if not path.is_file() or any(Path(str(path) + suffix).is_symlink() for suffix in ('', '-wal', '-shm')):
        raise ValueError('index unavailable')
    if write:
        write_guard.check(vault, 'index')
        conn = sqlite3.connect(f"file:{quote(path.as_posix(), safe='/:')}?mode=rw", uri=True)
    else:
        conn = open_readonly(vault)
    if conn is None:
        raise ValueError('index unavailable')
    return conn


def _eligible_row(conn, table: str, row: list, cutoff: str) -> bool:
    identity, stamp, kind = row[:3]
    if not all(isinstance(value, str) and value.strip() for value in (identity, stamp, kind)):
        return False
    try:
        if datetime.fromisoformat(stamp).date().isoformat() >= cutoff:
            return False
    except ValueError:
        return False
    if table == 'access':
        return kind == 'retrieved' and conn.execute('SELECT 1 FROM memories WHERE id=?', (identity,)).fetchone() is not None
    return bool(row[3]) and len(row[3]) % 8 == 0


def _inventory(conn, cutoffs: dict) -> dict:
    inventory = {}
    for table, cutoff in cutoffs.items():
        rows = [list(row) for row in conn.execute(_ROWS[table], (cutoff,))]
        selected, retained = [], []
        for row in rows:
            (selected if _eligible_row(conn, table, row, cutoff) else retained).append(row)
        inventory[table] = {'rows': selected, 'before': _digest(rows), 'after': _digest(retained),
                            'retained': len(retained), 'cutoff': cutoff}
    return inventory


def _matches(conn, inventory: dict, phase: str) -> bool:
    if phase == 'after' and any(conn.execute('SELECT 1 FROM query_cache WHERE query_hash=?', (row[0],)).fetchone()
                                for row in inventory.get('cache', {}).get('rows', [])):
        return False
    return all(_digest([list(row) for row in conn.execute(_ROWS[table], (entry['cutoff'],))]) == entry[phase]
               for table, entry in inventory.items())


def _snapshot_path(vault: Path, operation: str, reverse: bool = False) -> Path:
    if not re.fullmatch(r'gc-[0-9a-f]{32}', operation):
        raise ValueError('invalid cleanup operation')
    root = journal.journal_path(vault).with_suffix('.cleanup')
    path = root / (operation + ('.restore.json' if reverse else '.json'))
    if root.is_symlink() or path.is_symlink():
        raise ValueError('unsafe cleanup snapshot')
    return path


def _snapshot_rows(path: Path, data: dict) -> None:
    text = json.dumps(data, sort_keys=True, separators=(',', ':'))
    if not atomic_create(path, text) or path.read_bytes() != text.encode():
        raise OSError('cleanup snapshot not confirmed')


def _prune_rows(conn, inventory: dict) -> None:
    for table, entry in inventory.items():
        if table == 'access':
            conn.executemany('DELETE FROM access_log WHERE memory_id=? AND at=? AND event=?',
                             set(map(tuple, entry['rows'])))
        else:
            conn.executemany('DELETE FROM query_cache WHERE query_hash=?', [(row[0],) for row in entry['rows']])


def _receipt(conn, operation: str) -> dict:
    row = conn.execute('SELECT value FROM index_meta WHERE key=?', (operation,)).fetchone()
    if not row:
        raise ValueError('cleanup receipt unavailable')
    return json.loads(row[0])


def cleanup_rows(vault: Path, retention: dict, *, apply: bool, expected: str | None = None) -> dict:
    now = datetime.now()
    cutoffs = {name: (now - timedelta(days=days)).date().isoformat() for name, days in retention.items()}
    with closing(_cleanup_db(vault)) as conn:
        conn.execute('BEGIN')
        inventory = _inventory(conn, cutoffs)
    scope = journal.maintenance_scope(vault)
    version = _digest([scope, inventory])
    planned = {name: len(entry['rows']) for name, entry in inventory.items()}
    result = {'status': 'preview', 'plan': version, 'planned': planned,
              'retained': {name: entry['retained'] for name, entry in inventory.items()},
              'changed': dict.fromkeys(planned, 0), 'failed': [], 'restored': False}
    if not apply:
        return result
    if expected is not None and version != expected:
        return {**result, 'status': 'conflict', 'failed': ['scope-changed']}
    if not any(planned.values()):
        return {**result, 'status': 'unchanged'}
    operation = 'gc-' + uuid4().hex
    try:
        with file_lock(vault), closing(_cleanup_db(vault, write=True)) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            if journal.pending_intent(vault) or scope != journal.maintenance_scope(vault) or inventory != _inventory(conn, cutoffs):
                return {**result, 'status': 'conflict', 'failed': ['scope-changed']}
            snapshot = {'operation': operation, 'scope': scope, 'inventory': inventory}
            _snapshot_rows(_snapshot_path(vault, operation), snapshot)
            _prune_rows(conn, inventory)
            if not _matches(conn, inventory, 'after'):
                raise RuntimeError('cleanup verification failed')
            receipt = {'snapshot': _digest(snapshot), 'status': 'verified', 'changed': planned,
                       'retained': result['retained'], 'version': version}
            conn.execute('INSERT INTO index_meta (key,value) VALUES (?,?)', (operation, json.dumps(receipt)))
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        return {**result, 'status': 'failed', 'failed': ['row-transaction']}
    return {**result, 'status': 'verified', 'operation': operation, 'changed': planned}


def _restore_rows(conn, inventory: dict) -> None:
    for table, entry in inventory.items():
        if table == 'access':
            conn.executemany('INSERT INTO access_log (memory_id, at, event) VALUES (?,?,?)', entry['rows'])
        else:
            conn.executemany('INSERT INTO query_cache (query_hash, at, model_id, vector) VALUES (?,?,?,?)',
                             [(key, stamp, model, bytes.fromhex(blob)) for key, stamp, model, blob in entry['rows']])


def recover_cleanup(vault: Path, operation: str, *, confirm: bool = False) -> dict:
    path = _snapshot_path(vault, operation)
    snapshot = json.loads(path.read_text(encoding='utf-8'))
    with closing(_cleanup_db(vault)) as conn:
        conn.execute('BEGIN')
        receipt = _receipt(conn, operation)
        if (receipt['snapshot'] != _digest(snapshot) or snapshot['scope'] != journal.maintenance_scope(vault)
                or snapshot['operation'] != operation):
            raise ValueError('cleanup scope mismatch')
        inventory = snapshot['inventory']
        result = {'operation': operation, 'targets': sorted(inventory), 'planned': receipt['changed']}
        if receipt['status'] == 'restored':
            return {**result, 'status': 'restored', 'restored': receipt['changed']}
        if not _matches(conn, inventory, 'after'):
            return {**result, 'status': 'conflict'}
    if not confirm:
        return {**result, 'status': 'preview'}
    with file_lock(vault), closing(_cleanup_db(vault, write=True)) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        if (journal.pending_intent(vault) or receipt != _receipt(conn, operation)
                or snapshot['scope'] != journal.maintenance_scope(vault)
                or not _matches(conn, inventory, 'after')):
            return {**result, 'status': 'conflict'}
        reverse = _snapshot_path(vault, operation, reverse=True)
        state = {'operation': operation, 'receipt': receipt, 'absent': receipt['changed']}
        if not reverse.exists():
            _snapshot_rows(reverse, state)
        elif json.loads(reverse.read_text(encoding='utf-8')) != state:
            raise ValueError('restore snapshot mismatch')
        _restore_rows(conn, inventory)
        if not _matches(conn, inventory, 'before'):
            raise RuntimeError('restored rows not verified')
        receipt = {**receipt, 'status': 'restored', 'restoreSnapshot': _digest(state)}
        conn.execute('UPDATE index_meta SET value=? WHERE key=?', (json.dumps(receipt), operation))
    return {**result, 'status': 'restored', 'restored': receipt['changed']}


def prune_access_log(vault: Path, retention_days: int, apply: bool) -> int:
    report = cleanup_rows(vault, {'access': retention_days}, apply=apply)
    return report['changed' if apply else 'planned']['access']


def prune_query_cache(vault: Path, retention_days: int, apply: bool) -> int:
    report = cleanup_rows(vault, {'cache': retention_days}, apply=apply)
    return report['changed' if apply else 'planned']['cache']


def vacuum_index(vault: Path) -> bool:
    """Checkpoint WAL + VACUUM the current vault's index (gc --apply)."""
    conn = _cleanup_db(vault, write=True)
    try:
        if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            return False
        conn.commit()
        conn.execute("VACUUM")
        return conn.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    finally:
        conn.close()
