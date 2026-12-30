# -*- coding: utf-8 -*-
"""search_index — docs/fts/fts_lex: the incremental rebuild + lexical search.

Moved verbatim from index.py (B2). This is the storage half of retrieval; the
file-reading helpers it needs live in domain.markdown (line parsing, tokens)
and infra.vault (indexed_files).
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import re
import sqlite3
import time
from pathlib import Path

from ...domain.markdown import (
    bare_fact_line,
    cjk_tokens,
    doc_lines,
    is_versioned,
    parse_write_stamp,
    redact,
)
from ...domain.policy import classify_type, salience_for
from ..vault import NotePaths, indexed_files
from .schema import get_conn, index_db_for
from .search_queries import doc_match as _doc_match


def _fts_supported(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts_probe USING fts5(x)")
        conn.execute("DROP TABLE _fts_probe")
        return True
    except sqlite3.Error:
        return False


def _fts_lex_delete(conn: sqlite3.Connection, memory_id: str) -> None:
    """Drop one memory's lexical row. No-op when the table is absent (pre-v7
    database mid-migration)."""
    try:
        conn.execute("DELETE FROM fts_lex WHERE memory_id = ?", (memory_id,))
    except sqlite3.Error:
        pass


def _fts_lex_upsert(conn: sqlite3.Connection, memory_id: str, line: str) -> None:
    """Mirror one memory line into the single lexical table. No-op when absent."""
    try:
        conn.execute(
            "INSERT OR REPLACE INTO fts_lex (memory_id, tokens) VALUES (?, ?)",
            (memory_id, " ".join(cjk_tokens(line))),
        )
    except sqlite3.Error:
        pass


def _backfill_fts_lex(conn: sqlite3.Connection) -> int:
    """Refill fts_lex from memories when its row count drifted.

    The single lexical table replaced fts_mem (unicode61 — zero hits on
    Chinese) plus fts_mem_tri/fts_mem_bigram (overlapping coverage) in the
    batch-A convergence; cjk_tokens already emits ASCII words AND Chinese
    bigrams, so one table serves both languages. Count comparison (not a
    one-shot flag) heals a dropped or partially-written table.
    """
    try:
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        if not total:
            return 0
        mirrored = conn.execute("SELECT COUNT(*) FROM fts_lex").fetchone()[0]
        if mirrored == total:
            return 0
        rows = conn.execute("SELECT id, line FROM memories").fetchall()
        # FTS5 INSERT OR REPLACE appends rather than replacing, so clear first:
        # memories is the source of truth and every row is rewritten from it.
        conn.execute("DELETE FROM fts_lex")
        conn.executemany(
            "INSERT INTO fts_lex (memory_id, tokens) VALUES (?, ?)",
            [(r["id"], " ".join(cjk_tokens(r["line"]))) for r in rows],
        )
        return len(rows)
    except sqlite3.Error:
        return 0


def _rebuild_doc_rows(conn: sqlite3.Connection, rel: str, text: str, now: str) -> None:
    """Rebuild one changed note's memory rows (parse -> diff-purge -> insert)."""
    old_rows = conn.execute(
        "SELECT id, line, access_count, created_at, updated_at, version "
        "FROM memories WHERE doc = ?",
        (rel,),
    ).fetchall()
    old_ids = {r["id"] for r in old_rows}
    # Reinforcement state is matched per (doc, line), not by id: the id
    # became doc-scoped (occurrence identity, batch A), so an unchanged
    # line keeps its stats through the one-time id remap and later edits.
    old_stats = {
        r["line"]: (r["access_count"], r["created_at"], r["updated_at"], r["version"])
        for r in old_rows
    }
    records = _doc_records(rel, text, now, old_stats)
    new_ids = {record[0] for record in records}
    _purge_doc_rows(conn, rel, old_ids, new_ids)
    _insert_doc_rows(conn, records)


def _doc_records(rel: str, text: str, now: str, old_stats: dict) -> list[tuple]:
    """Parse one note's text into memory row tuples (INSERT layout below)."""
    records: list[tuple] = []
    for status, bare, raw_line in doc_lines(text):
        # Occurrence identity (batch A): the id scopes a fact to ITS note,
        # so the same sentence promoted into two notes stays two rows with
        # two provenances instead of one row that silently keeps only the
        # last writer. text_hash remains the cross-doc duplicate signal.
        occ_id = hashlib.sha256((rel + "\x1f" + bare).encode("utf-8")).hexdigest()
        text_hash = hashlib.sha256(bare.encode("utf-8")).hexdigest()
        created, agent = parse_write_stamp(raw_line)
        mem_type = classify_type(bare)
        prior = old_stats.get(bare)
        records.append(
            (
                occ_id,
                text_hash,
                rel,
                bare,
                mem_type,
                salience_for(mem_type),
                status,
                agent,
                prior[1] if prior and prior[1] else (created or now),
                prior[2] if prior and prior[2] else now,
                prior[0] if prior else 0,
                prior[3] if prior else 1,
            )
        )
    return records


def _purge_doc_rows(conn: sqlite3.Connection, rel: str, old_ids: set[str], new_ids: set[str]) -> None:
    """Delete the derived rows the rebuild replaces (surviving ids keep vectors)."""
    # Vanished lines lose every derived row, including their vector.
    for mid in old_ids - new_ids:
        _fts_lex_delete(conn, mid)
        conn.execute("DELETE FROM embeddings WHERE memory_id = ?", (mid,))
    # Rewrite the note's memory rows. Kept ids keep their embedding row;
    # their FTS rows are re-created below because FTS5 rows carry no
    # update semantics (INSERT OR REPLACE appends).
    conn.execute("DELETE FROM memories WHERE doc = ?", (rel,))
    for mid in old_ids:
        _fts_lex_delete(conn, mid)


def _insert_doc_rows(conn: sqlite3.Connection, records: list[tuple]) -> None:
    """Insert the memory + fts_lex rows for one note's records."""
    seen: set[str] = set()
    for record in records:
        mid = record[0]
        if mid in seen:
            continue  # the same fact twice in one note is one memory
        seen.add(mid)
        # Tuple layout: (occ_id, text_hash, rel, bare, type, salience,
        # status, agent, created, updated, access, version).
        conn.execute(
            """INSERT OR REPLACE INTO memories
               (id, doc, line, text_hash, type, importance, status, version,
                superseded_by, source_agent, project, created_at, updated_at,
                access_count, metadata_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, '', ?, ?, ?, '{}')""",
            (
                record[0], record[2], record[3], record[1], record[4],
                record[5], record[6], record[11], record[7], record[8],
                record[9], record[10],
            ),
        )
        conn.execute(
            "INSERT OR REPLACE INTO fts_lex (memory_id, tokens) VALUES (?, ?)",
            (mid, " ".join(cjk_tokens(record[3]))),
        )


_VERIFY_INTERVAL_S = 24 * 60 * 60
_kernel32 = ctypes.WinDLL("kernel32") if os.name == "nt" else None
if _kernel32 is not None:
    _kernel32.CreateFileW.restype = ctypes.c_void_p


class _FileBasicInfo(ctypes.Structure):
    _fields_ = [
        ("CreationTime", ctypes.c_int64), ("LastAccessTime", ctypes.c_int64),
        ("LastWriteTime", ctypes.c_int64), ("ChangeTime", ctypes.c_int64),
        ("FileAttributes", ctypes.c_uint32),
    ]

    @classmethod
    def change_time_ns(cls, path: Path, info: os.stat_result) -> int:
        """Use metadata change time, never Windows st_ctime (creation time)."""
        if _kernel32 is None:
            return getattr(info, "st_ctime_ns", 0) or 0
        # Attribute-only, sharing read/write/delete so a snapshot cannot block atomic replacement.
        read_attributes, share_all, open_existing = 0x80, 7, 3
        handle = ctypes.c_void_p(_kernel32.CreateFileW(
            str(path), read_attributes, share_all, None, open_existing, 0, None))
        if handle.value == ctypes.c_void_p(-1).value:
            return 0
        try:
            basic = cls()
            if not _kernel32.GetFileInformationByHandleEx(handle, 0, ctypes.pointer(basic), ctypes.sizeof(basic)):
                return 0
            # FILETIME ticks since 1601 -> Unix nanoseconds, like POSIX st_ctime_ns.
            return (basic.ChangeTime - 116_444_736_000_000_000) * 100
        finally:
            _kernel32.CloseHandle(handle)


class _ScanChanged(RuntimeError):
    retryable = True


def update_memories(conn: sqlite3.Connection, vault: Path, sweep_orphans: bool = False) -> int:
    """Re-parse canonical notes into memories/embeddings records.

    Incremental per note by content digest: an unchanged note is skipped, a
    changed note has its memory rows rebuilt. Reinforcement state is preserved
    for lines whose bare text is unchanged: a one-word edit to a note must not
    reset every access count in it (that silently made well-used facts
    forgettable again). Embeddings for unchanged lines are kept too, so an
    edit no longer forces a paid re-embed of the whole note.
    """
    changed, _ = _IndexScan(vault).refresh(conn, sweep_orphans, backfill=False)
    return changed


class _IndexScan:
    def __init__(self, vault: Path):
        self.vault = vault
        self.paths = NotePaths(vault)

    def _file_versions(self) -> dict[Path, tuple[int, ...]]:
        files = {}
        for path in indexed_files(self.vault):
            target = self.paths.resolve(path, indexed=True)
            if target is None:
                continue
            info = target.stat()
            files[path] = (
                getattr(info, "st_dev", 0) or 0, getattr(info, "st_ino", 0) or 0, info.st_size,
                getattr(info, "st_mtime_ns", 0) or 0, _FileBasicInfo.change_time_ns(target, info),
            )
        return files

    def _refresh_file(
        self, conn: sqlite3.Connection, path: Path, version: tuple[int, ...],
        checked_at: int, temporal_refresh: bool, now: str, force: bool,
    ) -> int:
        rel = str(path)
        device, inode, size, mtime_ns, ctime_ns = version
        reliable = (
            os.name in ("posix", "nt") and device > 0 and inode > 0 and size >= 0
            and mtime_ns > 0 and ctime_ns > 0 and ctime_ns % 1_000_000_000 != 0
        )
        row = conn.execute(
            "SELECT d.digest, v.version FROM docs d LEFT JOIN doc_versions v "
            "ON v.path = d.path AND v.digest = d.digest AND v.verified_at > ? AND v.verified_at <= ? "
            "WHERE d.path = ?", (checked_at - _VERIFY_INTERVAL_S, checked_at, rel),
        ).fetchone()
        # Windows records the verified observation for inventory, but never skips a digest check.
        if (os.name == "posix" and reliable and not force and not temporal_refresh
                and row and row["version"] == str(version)):
            return 0
        target = self.paths.resolve(path, indexed=True)
        if target is None:
            raise _ScanChanged("note no longer eligible during index scan; retry")
        raw = target.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if reliable:
            conn.execute(
                "INSERT OR REPLACE INTO doc_versions (path, digest, version, verified_at) VALUES (?, ?, ?, ?)",
                (rel, digest, str(version), checked_at),
            )
        if row and row["digest"] == digest:
            if temporal_refresh:
                text = redact(raw.decode("utf-8", errors="replace"))
                _rebuild_doc_rows(conn, rel, text, now)
                return 1
            return 0
        text = redact(raw.decode("utf-8", errors="replace"))
        title = redact(path.stem)
        conn.execute(
            "INSERT OR REPLACE INTO docs (path, digest, title) VALUES (?, ?, ?)",
            (rel, digest, title),
        )
        conn.execute("DELETE FROM fts WHERE path = ?", (rel,))
        conn.execute("INSERT INTO fts (path, title, content) VALUES (?, ?, ?)", (rel, title, text))
        _rebuild_doc_rows(conn, rel, text, now)
        return 1

    def refresh(
        self, conn: sqlite3.Connection, sweep_orphans: bool, *, backfill: bool, force: bool = False,
    ) -> tuple[int, int]:
        """Check the same file identities and change times before and after the scan."""
        versions = self._file_versions()
        current_paths = {str(path) for path in versions}
        changed = 0
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        today = time.strftime("%Y-%m-%d")
        temporal_row = conn.execute(
            "SELECT value FROM index_meta WHERE key = 'temporal_date'"
        ).fetchone()
        temporal_refresh = temporal_row is None or temporal_row["value"] != today
        checked_at = int(time.time())
        changed = sum(
            self._refresh_file(conn, path, version, checked_at, temporal_refresh, now, force)
            for path, version in versions.items()
        )
        _remove_stale_docs(conn, current_paths)
        if sweep_orphans:
            _sweep_orphan_rows(conn, current_paths)
        conn.execute(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('temporal_date', ?)",
            (today,),
        )
        backed = _backfill_fts_lex(conn) if backfill else 0
        if self.paths.roots != NotePaths(self.vault).roots:
            raise _ScanChanged("vault note roots changed during index scan; retry")
        if versions != self._file_versions():
            raise _ScanChanged("vault changed during index scan; retry")
        return changed, backed


def _remove_stale_docs(conn: sqlite3.Connection, current_paths: set[str]) -> None:
    """Remove notes no longer eligible for indexing or successfully read."""
    stale = [
        row["path"]
        for row in conn.execute("SELECT path FROM docs").fetchall()
        if row["path"] not in current_paths
    ]
    for old in stale:
        old_mids = [r["id"] for r in conn.execute("SELECT id FROM memories WHERE doc = ?", (old,)).fetchall()]
        for mid in old_mids:
            _fts_lex_delete(conn, mid)
            conn.execute("DELETE FROM embeddings WHERE memory_id = ?", (mid,))
        conn.execute("DELETE FROM docs WHERE path = ?", (old,))
        conn.execute("DELETE FROM doc_versions WHERE path = ?", (old,))
        conn.execute("DELETE FROM fts WHERE path = ?", (old,))
        conn.execute("DELETE FROM memories WHERE doc = ?", (old,))


def _sweep_orphan_rows(conn: sqlite3.Connection, current_paths: set[str]) -> None:
    """Sweep memories whose doc is not a currently indexed note."""
    # A logic-version upgrade clears `docs`, so a note deleted from the vault
    # no longer appears in the stale list. Sweep memories whose doc is
    # not a currently indexed note, whatever the docs table says.
    orphaned = [
        row for row in conn.execute("SELECT id, doc FROM memories").fetchall()
        if row["doc"] not in current_paths
    ]
    for row in orphaned:
        mid = row["id"]
        _fts_lex_delete(conn, mid)
        conn.execute("DELETE FROM embeddings WHERE memory_id = ?", (mid,))
        conn.execute("DELETE FROM memories WHERE id = ?", (mid,))


# Bump when the parsing/classification logic changes in a way that must be
# applied to notes whose bytes did not change. Incremental indexing keys on
# the file digest, so without this an upgraded install keeps the old index
# forever (e.g. dates/sources parsed by an older, narrower stamp regex).
INDEX_LOGIC_VERSION = "4"


def _ensure_logic_version(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT value FROM index_meta WHERE key = 'logic_version'"
    ).fetchone()
    if row is not None and row[0] == INDEX_LOGIC_VERSION:
        return False
    # Clearing docs forces update_memories to re-parse every note. Memory ids
    # are content-derived, so access counts and vectors survive the rebuild.
    conn.execute("DELETE FROM docs")
    conn.execute("DELETE FROM doc_versions")
    conn.execute("DELETE FROM fts")
    conn.execute(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('logic_version', ?)",
        (INDEX_LOGIC_VERSION,),
    )
    return True


def update_index(vault: Path, verbose: bool = False, *, force: bool = False) -> dict:
    """Incrementally rebuild the memory database from the vault.

    Ordinary refreshes reuse reliable file versions for less than 24 hours
    after the last content check. A same-version edit (e.g. a shared mmap
    write) can stay invisible until the first refresh at or after expiry.
    Cache hits do not extend that window. Callers requiring current contents
    must use force=True to verify every digest, even on a version match.
    Returns {"changed_docs": int, "fts": bool, "lexical_backfilled": int}.
    Embeddings are enriched separately by `embed_missing`.
    """
    conn = get_conn(vault)
    try:
        fts_ok = _fts_supported(conn)
        for _ in range(3):
            try:
                logic_reset = _ensure_logic_version(conn)
                changed, backed = _IndexScan(vault).refresh(conn, logic_reset, backfill=True, force=force)
                break
            except (_ScanChanged, FileNotFoundError, NotADirectoryError, IsADirectoryError):
                conn.rollback()
        else:
            raise _ScanChanged("vault kept changing during index scan; retry")
        conn.commit()
        if verbose:
            print(f"index: {index_db_for(vault)} (docs changed {changed}, fts5={'yes' if fts_ok else 'no'})")
        return {
            "changed_docs": changed,
            "fts": fts_ok,
            "lexical_backfilled": backed,
        }
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Lexical search (FTS5 with substring fallback — same shape as the legacy CLI)
# --------------------------------------------------------------------------


def _fts_fallback(
    vault: Path,
    query: str,
    limit: int,
    *,
    include_inactive: bool = False,
) -> list[dict]:
    """Doc-level FTS hits resolved back to eligible lines; keyword scan last.

    Line-level streams supply both the document and the matched line; doc-level
    FTS remains the fallback when no line matches — resolved by ``_doc_match``
    so callers can choose whether history is eligible.
    """
    paths = NotePaths(vault)
    conn = get_conn(vault)
    results: list[dict] = []
    try:
        fts_candidates: list[tuple[Path, str]] = []
        if _fts_supported(conn):
            try:
                rows = conn.execute(
                    "SELECT path, title, snippet(fts, 2, '[', ']', '…', 24) AS snip "
                    "FROM fts WHERE fts MATCH ? ORDER BY rank LIMIT ?",
                    (query, limit * 2),
                ).fetchall()
            except sqlite3.Error:
                rows = []
            fts_candidates = [(Path(row["path"]), row["title"]) for row in rows]
        for candidates in (fts_candidates, [(path, path.stem) for path in indexed_files(vault)]):
            for path, title in candidates:
                hit = _doc_match(path, query, paths=paths, include_inactive=include_inactive)
                if hit is None:
                    continue
                snippet, kind = hit
                results.append(
                    {
                        "doc": redact(path.name),
                        "title": redact(title),
                        "snippet": redact(snippet),
                        "query": query,
                        "match": kind,
                    }
                )
                if len(results) >= limit:
                    break
            if results:
                break
        return results
    finally:
        conn.close()


def fts_search(
    vault: Path,
    query: str,
    limit: int,
    *,
    include_inactive: bool = True,
) -> dict:
    """Document search with the best matching fact line as the snippet.

    The old path returned doc-level FTS hits whose ``snippet(fts, content)``
    was empty whenever the match landed on the title (and returned nothing at
    all for Chinese), so callers saw a bare list of file names. Line-level
    streams now supply both the document and the matched line; doc-level FTS
    remains the fallback when no line matches — resolved by ``_doc_match``.
    Manual search includes retained historical lines; automatic recall uses
    ``lexical_search`` directly and keeps its active-only default.
    """
    update_index(vault)  # self-healing: ensure the derived db is fresh
    results: list[dict] = []
    seen_docs: set[str] = set()

    def add(rows: list[dict]) -> None:
        for row in rows:
            doc_name = Path(row["doc"]).name
            if doc_name in seen_docs:
                continue
            seen_docs.add(doc_name)
            results.append(
                {
                    "id": row["id"],
                    "doc": redact(doc_name),
                    "title": redact(Path(doc_name).stem),
                    "snippet": redact(row["line"]),
                    "query": query,
                }
            )
            if len(results) >= limit:
                return

    add(lexical_search(
        vault, query, limit=limit * 2, include_inactive=include_inactive,
    ))
    if results:
        return {
            "ok": True,
            "query": query,
            "count": len(results),
            "results": results[:limit],
            "index": str(index_db_for(vault)),
        }

    results = _fts_fallback(
        vault, query, limit, include_inactive=include_inactive,
    )
    return {"ok": True, "query": query, "count": len(results), "results": results, "index": str(index_db_for(vault))}


# --------------------------------------------------------------------------
# Lexical stream (memory granularity) — the ONE lexical ranker of the hybrid
# search. cjk_tokens emits ASCII words AND Chinese bigrams, so a single FTS
# table over bigram-tokenised lines covers both languages; the old fts_mem
# (unicode61, zero hits on Chinese) and the trigram mirror are gone.
# --------------------------------------------------------------------------


def _fts_or_query(text: str) -> str:
    """FTS5 query string that ORs quoted tokens (safe for punctuation)."""
    return " OR ".join(f'"{t}"' for t in cjk_tokens(text))


def lexical_search(
    vault: Path,
    query: str,
    limit: int = 20,
    *,
    include_inactive: bool = False,
) -> list[dict]:
    """Rank eligible memory lines lexically (BM25 over fts_lex).

    Every query token is quoted before MATCH, so punctuation in the query
    cannot turn into FTS5 syntax; the whole expression is bound as a
    parameter. Falls back to a case-insensitive substring scan when FTS5 is
    unavailable or the table is empty (mirrors the old per-stream fallbacks).

    Returns a list of memory records shaped like every other stream's.
    """
    conn = get_conn(vault)
    try:
        match = _fts_or_query(query)
        if match:
            rows = conn.execute(
                "SELECT m.id, m.doc, m.line, m.type, m.importance, m.source_agent, "
                "rank AS rnk FROM fts_lex f JOIN memories m ON m.id = f.memory_id "
                "WHERE fts_lex MATCH ? AND (? OR m.status = 'active') "
                "ORDER BY rank LIMIT ?",
                (match, include_inactive, limit),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        # Fallback: substring match per whitespace-separated keyword.
        keywords = [kw for kw in re.split(r"[\s,，]+", query) if kw]
        if not keywords:
            return []
        results = []
        for row in conn.execute(
            "SELECT id, doc, line, type, importance, source_agent FROM memories "
            "WHERE ? OR status = 'active'",
            (include_inactive,),
        ).fetchall():
            if all(kw.lower() in row["line"].lower() for kw in keywords):
                results.append(dict(row))
                if len(results) >= limit:
                    break
        return results
    finally:
        conn.close()
