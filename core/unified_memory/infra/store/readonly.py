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

import sqlite3
from pathlib import Path
from urllib.parse import quote

from .claims import forget_stats_on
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


def index_state(vault: Path) -> str:
    """"missing" / "readable" / "unreadable" — for reports, without writing."""
    conn = open_readonly(vault)
    if conn is None:
        return "missing" if not index_db_for(vault).is_file() else "unreadable"
    conn.close()
    return "readable"


def index_snapshot(vault: Path) -> dict | None:
    conn = open_readonly(vault)
    if conn is None:
        return None
    try:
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
