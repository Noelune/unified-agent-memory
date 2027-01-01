# -*- coding: utf-8 -*-
"""Document-level helpers for lexical search."""
from __future__ import annotations

import re
from pathlib import Path

from ...domain.markdown import bare_fact_line, doc_lines, cjk_tokens
from ..config import resolve_vault
from ..vault import NotePaths
from .schema import get_conn


def doc_match(
    path: Path,
    query: str,
    *,
    paths: NotePaths | None = None,
    include_inactive: bool = False,
) -> tuple[str, str] | None:
    """Return the best eligible evidence for a whole-document hit."""
    if paths is None:
        paths = NotePaths(resolve_vault())
    target = paths.resolve(path, indexed=True)
    if target is None:
        return None
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    keywords = [kw for kw in re.split(r"[\s,，]+", query.lower()) if kw]
    facts = [
        raw for status, _bare, raw in doc_lines(text)
        if include_inactive or status == "active"
    ]
    for raw in facts:
        if all(kw in raw.lower() for kw in keywords):
            return bare_fact_line(raw), "line"
    for raw in facts:
        if any(kw in raw.lower() for kw in keywords):
            return bare_fact_line(raw), "line"
    if facts and all(kw in path.stem.lower() for kw in keywords):
        return bare_fact_line(facts[0]), "title"
    return None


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
