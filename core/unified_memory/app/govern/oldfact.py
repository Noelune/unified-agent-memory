# -*- coding: utf-8 -*-
"""oldfact — locate the active canonical line a conflict entry points at.

A queue entry names the fact it talks about (``旧``) but the note that
actually holds it is not always the classification target: cross-document
conflicts carry the old note as a clue (``跨文档``), scan and propagation
entries use the fields in their own way. These helpers resolve a clue to one
supported canonical note and locate the unique ACTIVE line whose normalized
text matches, so a ruling can retire the real old line instead of writing
over a note that never held it.
"""
from __future__ import annotations

from pathlib import Path

from ...domain.facts import _comparable, history_start
from ...domain.markdown import claim_id_of
from ...domain.policy import AGENT_CONTEXT, CANONICAL_DOCS
from ...infra.vault import canonical_dir, canonical_path, indexed_files, is_bare_note_name, read_maybe
from .review import classify, target_path


def normalize_fact(text: str) -> str:
    """Comparable bare text for a fact line / queue value."""
    return _comparable(str(text or "").strip())


def resolve_note_clue(vault: Path, clue: str) -> Path | None:
    """Resolve a note clue (bare name or vault path) to one supported note."""
    raw = str(clue or "").strip()
    if not raw:
        return None
    supported = {p.resolve() for p in indexed_files(vault)}
    if is_bare_note_name(raw):
        candidate = (canonical_dir(vault) / raw).resolve()
        return candidate if candidate in supported else None
    rel = raw.replace("\\", "/")
    base = Path(vault).resolve()
    for candidate in ((base / rel).resolve(), (canonical_dir(vault) / rel).resolve()):
        if candidate in supported:
            return candidate
    return None


def locate_reason(status: str) -> str:
    return {"none": "old-not-found", "retired": "old-retired",
            "ambiguous": "old-ambiguous"}.get(status, "old-not-found")


def locate_active_fact(vault: Path, fact: str) -> dict:
    """Find active canonical lines whose normalized text matches ``fact``.

    status: ``unique`` | ``none`` | ``retired`` | ``ambiguous``. ``matches``
    lists every active (path, raw_line) pair; ``line`` / ``claim_id`` are set
    for the unique case. History lines are never returned as active.
    """
    wanted = normalize_fact(fact)
    return locate_facts(indexed_files(vault) if wanted else [], {wanted})[wanted]


def locate_facts(paths: list[Path], wanted: set[str]) -> dict[str, dict]:
    """Locate a batch of normalized facts in one pass, including multiple occurrences."""
    locations = {text: {"status": "none", "path": None, "line": "", "claim_id": "", "matches": []}
                 for text in wanted}
    for path in paths:
        lines = read_maybe(path).splitlines()
        start = history_start(lines)
        for index, raw in enumerate(lines):
            if not raw.lstrip().startswith('-'):
                continue
            text = normalize_fact(raw)
            if not text or text not in locations:
                continue
            if index < start:
                locations[text]['matches'].append((path, raw))
            else:
                locations[text]['status'] = 'retired'
    for location in locations.values():
        matches = location['matches']
        if len(matches) == 1:
            path, raw = matches[0]
            location.update(status='unique', path=path, line=raw, claim_id=claim_id_of(raw))
        elif matches:
            location['status'] = 'ambiguous'
    return locations


def active_fact_claim(vault: Path, fact: str) -> tuple[bool, str]:
    """(exists as an active fact anywhere, first claim id found)."""
    matches = locate_active_fact(vault, fact)["matches"]
    if not matches:
        return False, ""
    for _path, raw in matches:
        if claim_id_of(raw):
            return True, claim_id_of(raw)
    return True, ""


def resolve_target(vault: Path, entry: dict) -> Path:
    """Where a conflict's new fact belongs.

    Three kinds of `目标` travel in these entries because two runtimes write
    them: a doc id ("env", "tools"), a vault-relative path
    ("50-Agent-Context\\常用路径与环境.md" — what the human block format
    carries), or nothing at all. All three must land INSIDE the vault: a path
    that resolves elsewhere is discarded in favour of classification, because a
    conflict record is vault text and may be hand-edited. Without this the
    path-shaped value fell through to 未归类事实.md, so 用新 removed the old
    line from one note and wrote the new fact into another.
    """
    raw = str(entry.get("目标") or "").strip()
    if raw:
        if raw in CANONICAL_DOCS:
            return canonical_path(vault, raw)
        # The core-written queue entries (conflict-scan, drift-verify) carry
        # the canonical FILE NAME ("常用路径与环境.md") or a path relative to
        # 50-Agent-Context ("情境信息/未归类事实.md") — resolving those as
        # vault-relative created a stray file at the vault root and left the
        # real note untouched. Resolve by name, then under AGENT_CONTEXT,
        # before falling back to the hand-written vault-relative form.
        by_name = next((doc for doc, name in CANONICAL_DOCS.items() if name == raw), "")
        if by_name:
            return canonical_path(vault, by_name)
        base = Path(vault).resolve()
        rel = raw.replace("\\", "/")
        in_context = (base / AGENT_CONTEXT / rel).resolve()
        if in_context.is_relative_to(base) and in_context.suffix == ".md" and in_context.is_file():
            return in_context
        # The block format is written on Windows (`50-Agent-Context\常用路径
        # 与环境.md`). Treat `\` as a separator everywhere so the same vault
        # read on Linux resolves to the same note instead of to a file whose
        # name contains a backslash.
        candidate = (base / rel).resolve()
        if candidate.is_relative_to(base) and candidate.suffix == ".md":
            return candidate
    return target_path(vault, classify(str(entry.get("新", ""))))
