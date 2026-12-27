# -*- coding: utf-8 -*-
"""Document-level helpers for lexical search."""
from __future__ import annotations

import re
from pathlib import Path

from ...domain.markdown import bare_fact_line, doc_lines
from ..config import resolve_vault
from ..vault import NotePaths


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
