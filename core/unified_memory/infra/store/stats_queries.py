# -*- coding: utf-8 -*-
"""infra.store.stats_queries — read-only aggregates (stats.py's storage half).

Split from claims.py in B5.5c (claims.py was 24 top-level defs over the 20
budget). Every query is a SELECT; every statement is a literal inline at its
call site (the project's scanner red-lines SQL constants assigned to names).
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .schema import get_conn


@dataclass(frozen=True)
class _StatsSession:
    conn: sqlite3.Connection


StatsSource = Path | _StatsSession


def _day(value: str | None) -> str:
    """Only for embedded NULs, where SQLite substr stops before Python's slice."""
    return (value or "")[:10]


@contextmanager
def stats_session(vault: StatsSource) -> Iterator[_StatsSession]:
    """Borrow the enclosing report's connection or own one for a standalone query."""
    if isinstance(vault, _StatsSession):
        yield vault
        return
    with closing(get_conn(vault)) as conn:
        conn.create_function("stats_day_with_nul", 1, _day)
        yield _StatsSession(conn)


def stats_daily_created(vault: StatsSource) -> dict[str, int]:
    """created_at day -> count for active memories (caller zero-fills)."""
    with stats_session(vault) as session:
        rows = session.conn.execute(
            "SELECT CASE WHEN instr(created_at, char(0)) BETWEEN 1 AND 10"
            " THEN stats_day_with_nul(created_at) ELSE substr(created_at, 1, 10) END AS day,"
            " COUNT(*) AS n FROM memories WHERE status = 'active' AND created_at <> ''"
            " GROUP BY day"
        )
        return {row["day"]: row["n"] for row in rows}


def stats_access_per_day(vault: StatsSource) -> dict[str, int]:
    """access_log day -> count (caller zero-fills)."""
    with stats_session(vault) as session:
        rows = session.conn.execute(
            "SELECT CASE WHEN instr(at, char(0)) BETWEEN 1 AND 10"
            " THEN stats_day_with_nul(at) ELSE substr(at, 1, 10) END AS day,"
            " COUNT(*) AS n FROM access_log WHERE at <> '' GROUP BY day"
        )
        return {row["day"]: row["n"] for row in rows}


def stats_type_counts(vault: StatsSource) -> list[dict]:
    with stats_session(vault) as session:
        rows = session.conn.execute(
            "SELECT type, COUNT(*) AS n FROM memories WHERE status = 'active'"
            " GROUP BY type ORDER BY n DESC, type ASC"
        ).fetchall()
    return [{"type": r["type"], "count": r["n"]} for r in rows]


def stats_importance_counts(vault: StatsSource) -> list[dict]:
    with stats_session(vault) as session:
        rows = session.conn.execute(
            "SELECT importance, COUNT(*) AS n FROM memories WHERE status = 'active'"
            " GROUP BY importance ORDER BY importance DESC"
        ).fetchall()
    return [{"value": float(r["importance"]), "count": r["n"]} for r in rows]


def stats_top_accessed(vault: StatsSource, limit: int) -> list[dict]:
    with stats_session(vault) as session:
        rows = session.conn.execute(
            "SELECT id, line, access_count FROM memories"
            " WHERE status = 'active' AND access_count > 0"
            " ORDER BY access_count DESC, id ASC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [
        {"id": r["id"], "line": r["line"] or "", "access_count": r["access_count"]}
        for r in rows
    ]


def stats_scalar(vault: StatsSource, sql: str) -> int:
    """One-column count of a module-owned literal SELECT.

    No exception is swallowed. The previous ``except Exception: return 0``
    turned a broken index (missing table, corrupt file, locked db) into a
    plausible "0 vectors", which a user cannot tell apart from a genuinely
    empty table — a hidden error, not a graceful fallback. The SQL here is a
    module-owned literal, so any failure is a real defect and must surface.
    """
    with stats_session(vault) as session:
        row = session.conn.execute(sql).fetchone()
    return int(row["n"]) if row else 0
