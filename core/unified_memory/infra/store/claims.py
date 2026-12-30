# -*- coding: utf-8 -*-
"""claims — memory-row use cases: access tracking, vectors, caches, aggregates.

Moved verbatim from index.py / stats.py / embed.py / preview.py / forgetter.py
(B2): every function here owns its statements (inlined literals) and its own
connection, and returns the exact dict/row shapes those modules returned, so
the callers above the store change nothing but the import.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from ...domain.facts import _comparable
from ...domain.markdown import claim_id_of, doc_lines
from ...domain.policy import fact_key, recallable
from .schema import get_conn


def inventory_facts(conn, paths: set[str], day: str) -> tuple[set[str], dict[str, set[str]]]:
    """Resolve current facts and anchor aliases from the existing read-only projection."""
    claims = {row['id']: row for row in conn.execute('SELECT id, status, valid_from, valid_to FROM claims')}
    indexed = {}
    for row in conn.execute('SELECT id, doc, line, status, superseded_by FROM memories'):
        doc, line = row['doc'], row['line']
        if (doc not in paths or not line.strip() or row['status'] not in ('active', 'superseded')
                or row['id'] != hashlib.sha256((doc + '\x1f' + line).encode()).hexdigest()):
            raise ValueError('invalid inventory row')
        indexed[doc, line] = row['status'] == 'active' and row['superseded_by'] is None
    active, aliases, seen, documents = set(), {}, set(), set()
    for doc, text in conn.execute('SELECT path, content FROM fts'):
        if doc not in paths or doc in documents or not isinstance(text, str):
            raise ValueError('invalid inventory projection')
        documents.add(doc)
        for status, bare, raw in doc_lines(text, day=day):
            seen.add((doc, bare))
            identity = fact_key(_comparable(bare))
            anchor = claim_id_of(raw)
            if anchor:
                aliases.setdefault(anchor, set()).add(identity)
            claim = claims.get(anchor)
            if claim and (claim['status'] != 'active' or (claim['valid_from'] or '') > day
                          or (claim['valid_to'] and claim['valid_to'] <= day)):
                continue
            if indexed.get((doc, bare)) and recallable(bare, set(), day, status=status, raw=raw):
                active.add(identity)
    if documents != paths or seen != indexed.keys():
        raise ValueError('incomplete inventory projection')
    return active, aliases


# --------------------------------------------------------------------------
# Access tracking (reinforcement for forgetting)
# --------------------------------------------------------------------------


def record_access(vault: Path, memory_ids: list[str], event: str = "retrieved") -> None:
    """Record one access event per memory.

    Two events exist (batch A): ``retrieved`` — the fact was returned by a
    search, which is NOT a signal of usefulness — and ``used`` — the model
    actually cited it in a later turn. Only ``used`` feeds the forgetter's
    reinforcement; rewarding retrieval alone pinned stale facts forever
    (752 access rows / 149 memories, every one counting as praise).
    """
    conn = get_conn(vault)
    try:
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        for mid in memory_ids:
            conn.execute("UPDATE memories SET access_count = access_count + 1, updated_at = ? WHERE id = ?", (now, mid))
            conn.execute(
                "INSERT INTO access_log (memory_id, at, event) VALUES (?, ?, ?)",
                (mid, now, event),
            )
        conn.commit()
    finally:
        conn.close()


def used_count(vault: Path, memory_id: str) -> int:
    """How many ``used`` events a memory has (reinforcement signal)."""
    conn = get_conn(vault)
    try:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM access_log WHERE memory_id = ? AND event = 'used'",
            (memory_id,),
        ).fetchone()["c"]
    finally:
        conn.close()


def resolve_short_ids(vault: Path, shorts: list[str]) -> list[str]:
    """Expand 10-char display prefixes (see the hybrid renderer) to full ids."""
    if not shorts:
        return []
    conn = get_conn(vault)
    try:
        found: list[str] = []
        for short in shorts:
            if not re.fullmatch(r"[0-9a-f]{6,64}", short):
                continue
            row = conn.execute(
                "SELECT id FROM memories WHERE id LIKE ? LIMIT 1",
                (short + "%",),
            ).fetchone()
            if row is not None:
                found.append(row["id"])
        return found
    finally:
        conn.close()


def record_used_events(vault: Path, shorts: list[str]) -> int:
    """Mark the cited short ids as ``used``; returns how many matched."""
    full = resolve_short_ids(vault, shorts)
    if full:
        record_access(vault, full, event="used")
    return len(full)


def active_memories(vault: Path) -> list[dict]:
    """All active memory records (dicts) — used by graph/forgetter."""
    conn = get_conn(vault)
    try:
        rows = conn.execute(
            "SELECT id, doc, line, type, importance, status, version, superseded_by, "
            "source_agent, project, created_at, updated_at, access_count "
            "FROM memories WHERE status = 'active' ORDER BY doc"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def memory_count(vault: Path) -> int:
    conn = get_conn(vault)
    try:
        return conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Retrieval assembly
# --------------------------------------------------------------------------


def records_for_ids(vault: Path, ids: list[str]) -> list[dict]:
    """Full records for the selected memory ids (search's fusion assembler)."""
    if not ids:
        return []
    conn = get_conn(vault)
    try:
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(
            "SELECT m.id, m.doc, m.line, m.type, m.importance, m.source_agent, m.status, "
            "m.version, m.superseded_by, d.digest FROM memories m JOIN docs d ON d.path = m.doc "
            f"WHERE m.id IN ({placeholders})",
            ids,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def forgetting_candidates(vault: Path, limit: int) -> list[dict]:
    """Rows for the preview 'forgetting' view (lowest reinforcement first)."""
    conn = get_conn(vault)
    try:
        rows = conn.execute(
            "SELECT id, doc, line, type, importance, "
            "(SELECT COUNT(*) FROM access_log a WHERE a.memory_id = m.id AND a.event = 'used') AS access_count "
            "FROM memories m "
            "WHERE status = 'active' ORDER BY access_count ASC, importance ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def forget_stats(vault: Path, doc: str, bare: str) -> tuple[float, int, str] | None:
    """(importance, observed citations, last citation) for one memory line.

    ``access_count`` counts every retrieval, and retrieval is NOT usage: the
    batch-A audit found 752 access rows rewarding facts merely for coming
    back, pinning stale ones forever. Reinforcement now reads the ``used``
    events only — facts the model actually cited in a later turn.
    ``updated_at`` is unusable as a "last used" signal: indexing and embedding
    also touch it. The access_log timestamp is the actual read receipt.

    (Moved verbatim from forgetter._index_stats, B2.)
    """
    conn = get_conn(vault)
    try:
        return forget_stats_on(conn, doc, bare)
    finally:
        conn.close()


def forget_stats_on(conn, doc: str, bare: str) -> tuple[float, int, str] | None:
    """The ``forget_stats`` query on an already-open connection (read-only)."""
    try:
        row = conn.execute(
            "SELECT m.importance, "
            "(SELECT COUNT(*) FROM access_log a WHERE a.memory_id = m.id AND a.event = 'used') AS used, "
            "(SELECT MAX(a.at) FROM access_log a WHERE a.memory_id = m.id AND a.event = 'used') AS last_used "
            "FROM memories m WHERE m.doc = ? AND m.line = ? LIMIT 1",
            (doc, bare),
        ).fetchone()
        if row is None:
            return None
        return float(row["importance"]), int(row["used"]), str(row["last_used"] or "")
    except Exception:  # noqa: BLE001 — never let the index break forgetting
        return None


# --------------------------------------------------------------------------
# Vectors + query cache (embed.py's storage half)
# --------------------------------------------------------------------------


def pending_vector_rows(vault: Path, limit: int, *, active_only: bool = True, after: str = "") -> list[dict]:
    """Memory lines that still lack a vector (embed_missing's work list)."""
    conn = get_conn(vault)
    try:
        rows = conn.execute(
            "SELECT id, line, version FROM memories WHERE id > ? AND id NOT IN (SELECT memory_id FROM embeddings) "
            "AND (? OR (status = 'active' AND superseded_by IS NULL)) ORDER BY id LIMIT ?",
            (after, not active_only, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def vector_progress(conn, version: str) -> dict | None:
    row = conn.execute("SELECT value FROM index_meta WHERE key = 'vector_progress'").fetchone()
    if not row:
        return None
    try:
        progress = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    if (not isinstance(progress, dict) or progress.get('version') != version
            or any(type(progress.get(key)) is not int or progress[key] < 1 for key in ('batches', 'rows'))
            or progress['batches'] > progress['rows']):
        return None
    return progress


def save_vectors(vault: Path, items: list[tuple[str, bytes]], *, revisions: dict[str, int] | None = None,
                 version: str | None = None) -> int:
    """Commit one batch, ignoring rows retired or filled while the provider ran."""
    conn = get_conn(vault)
    try:
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        saved = 0
        for memory_id, blob in items:
            inserted = conn.execute(
                "INSERT OR IGNORE INTO embeddings (memory_id, dim, vector) "
                "SELECT id, ?, ? FROM memories WHERE id = ? AND status = 'active' AND superseded_by IS NULL "
                "AND (? OR version = ?)",
                (len(blob) // 4, blob, memory_id, revisions is None,
                 revisions.get(memory_id) if revisions is not None else None),
            )
            if inserted.rowcount:
                saved += 1
                conn.execute("UPDATE memories SET updated_at = ? WHERE id = ?", (now, memory_id))
        if saved and version:
            progress = vector_progress(conn, version) or {'version': version, 'batches': 0, 'rows': 0}
            progress['batches'] += 1
            progress['rows'] += saved
            conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES ('vector_progress', ?)",
                         (json.dumps(progress),))
        conn.commit()
        return saved
    finally:
        conn.close()


def vector_count(vault: Path) -> int:
    conn = get_conn(vault)
    try:
        return conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    finally:
        conn.close()


def vector_search_rows(vault: Path) -> list[dict]:
    """id/doc/line/type/importance + vector blob for every active memory
    (the cosine scan happens in embed, in Python, exactly as before)."""
    conn = get_conn(vault)
    try:
        rows = conn.execute(
            "SELECT m.id, m.doc, m.line, m.type, m.importance, e.vector "
            "FROM memories m JOIN embeddings e ON e.memory_id = m.id "
            "WHERE m.status = 'active'"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def query_cache_get(vault: Path, key: str) -> tuple[bytes, str] | None:
    """(vector_blob, at) for a cached query vector, or None."""
    conn = get_conn(vault)
    try:
        row = conn.execute(
            "SELECT vector, at FROM query_cache WHERE query_hash = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return bytes(row["vector"]), str(row["at"])
    finally:
        conn.close()


def query_cache_put(vault: Path, key: str, vector: bytes, model_id: str) -> None:
    conn = get_conn(vault)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO query_cache (query_hash, vector, at, model_id) VALUES (?, ?, ?, ?)",
            (key, vector, time.strftime("%Y-%m-%dT%H:%M:%S"), model_id),
        )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# index_meta (cursors, versions) — digest + health read/write these
# --------------------------------------------------------------------------


def get_meta(vault: Path, key: str) -> str:
    conn = get_conn(vault)
    try:
        row = conn.execute(
            "SELECT value FROM index_meta WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else ""
    finally:
        conn.close()


def set_meta(vault: Path, key: str, value: str) -> None:
    conn = get_conn(vault)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


# The read-only aggregates (stats.py's storage half) live in stats_queries.py
# since B5.5c — claims.py had 24 top-level defs against the 20 budget.
