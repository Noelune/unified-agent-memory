from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from .schema import SCHEMA_VERSION, index_db_for


def index_read_issue(vault: Path) -> str | None:
    try:
        if index_db_for(vault).stat().st_size == 0:
            return 'index-unreadable'
    except FileNotFoundError:
        return None
    try:
        connection = open_readonly(vault)
        if connection is None:
            return 'index-unreadable'
        try:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='index_meta'").fetchone():
                return None
            row = connection.execute("SELECT value FROM index_meta WHERE key='schema_version'").fetchone()
            if row and int(row[0]) > int(SCHEMA_VERSION):
                return 'index-newer-schema'
        finally:
            connection.close()
    except (TypeError, ValueError):
        return 'index-invalid-schema'
    except sqlite3.DatabaseError as error:
        if getattr(error, 'sqlite_errorcode', 0) & 255 in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return 'index-unreadable'
        raise
    return None


def open_readonly(vault: Path) -> sqlite3.Connection | None:
    """A read-only connection to ``vault``'s index, or None when absent/unusable."""
    db_path = index_db_for(vault)
    if not db_path.is_file():
        return None
    wal = db_path.with_name(db_path.name + "-wal")
    flag = "mode=ro" if wal.exists() else "immutable=1"
    uri = f"file:{quote(db_path.as_posix(), safe='/:')}?{flag}"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        return None
    return conn
