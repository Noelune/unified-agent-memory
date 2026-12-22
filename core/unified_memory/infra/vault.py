# -*- coding: utf-8 -*-
"""Vault layout and atomic file primitives (moved verbatim from common.py, B1).

This is the ONLY module allowed to write files inside the vault (atomic_write /
atomic_create; see core/tests/test_architecture.py). ``VaultMissing`` is
defined at its raise site here and re-exported by infra.config so the import
surface named in the batch-B taskbook keeps working.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

from ..domain.policy import (
    AGENT_CONTEXT,
    CANONICAL_DOCS,
    FORGET_DIR,
    PROCESSED_DIR,
    SESSION_DIR,
    SITUATION_DIR,
    SUBMISSION_DIR,
    UNCLASSIFIED_FACT_REL,
    VAULT_ENV,
    is_conflict_copy,
)
from .journal import recover as _journal_recover
from .journal import write_commit as _journal_write_commit
from .journal import write_intent as _journal_write_intent
from .lock import file_lock


class VaultMissing(RuntimeError):
    """This machine has no memory vault at the resolved path.

    A subclass rather than a bare RuntimeError so the CLI can turn *exactly*
    this one condition into a one-line error while leaving every other
    RuntimeError a traceback. Ten commands call `ensure_vault` as their first
    step, so a user who follows doctor's own advice on a fresh machine
    (`memory gc --apply`) used to get a stack trace for a state the message
    already knows how to fix in one documented command.
    """


def canonical_dir(vault: Path) -> Path:
    return vault / AGENT_CONTEXT


def canonical_path(vault: Path, doc_id: str) -> Path:
    if doc_id not in CANONICAL_DOCS:
        raise KeyError(
            f"unknown document {doc_id!r} — choose from: {', '.join(CANONICAL_DOCS)}"
        )
    return canonical_dir(vault) / CANONICAL_DOCS[doc_id]


def is_bare_note_name(name: str) -> bool:
    """Return whether ``name`` is one *.md file name, with no path in it.

    This is the traversal gate: a name that carries a directory, a drive letter
    or a parent reference is refused outright rather than resolved and checked
    afterwards, because every caller of this predicate turns the name into a
    path under the canonical directory.
    """
    if not name:
        return False
    if Path(name).name != name or ".." in name:
        return False
    return name.lower().endswith(".md")


def note_named(name: str) -> str:
    """A note name as one ``*.md`` segment, adding the suffix Obsidian omits.

    The vault refers to its own notes by wikilink — ``[[我的偏好摘要]]``, never
    ``[[我的偏好摘要.md]]`` — so the name a person or an agent copies out of the
    context index has no suffix. Refusing it made the one spelling the vault
    itself uses unreachable from `memory show`.

    A suffix is *added*, never stripped: a name that already ends in ``.md`` is
    returned unchanged, so nothing that resolved before resolves differently.
    The traversal gate still runs afterwards (``is_bare_note_name``), and this
    function does not sanitise anything — ``"../x"`` stays ``"../x.md"`` and is
    still refused there.
    """
    base = (name or "").strip()
    if not base:
        return ""
    if base.lower().endswith(".md"):
        return base
    # A name that already carries some *other* extension is not a note name
    # missing its suffix — `notes.txt` stays `notes.txt` and is refused by
    # ``is_bare_note_name``, which is a clearer answer than resolving it to
    # `notes.txt.md` and reporting "no such note".
    if Path(base).suffix:
        return base
    return base + ".md"


def resolve_canonical_note(vault: Path, name: str) -> Path | None:
    """Resolve a note name to a real note under 50-Agent-Context.

    Top-level notes are the normal case. ``情境信息/未归类事实.md`` is also
    indexed (see ``index.indexed_files``), so the exact file name a search hit
    reports has to be readable by name — otherwise that one hit is the single
    row the console can show but cannot open.

    Returns None for a refused or missing name. The input is a single segment
    after ``note_named`` (``is_bare_note_name``), so nothing outside the
    canonical directory can be reached.
    """
    name = note_named(name)
    if not is_bare_note_name(name):
        return None
    ctx = canonical_dir(vault)
    direct = ctx / name
    if direct.is_file():
        return direct
    nested = ctx / UNCLASSIFIED_FACT_REL
    if nested.name == name and nested.is_file():
        return nested
    return None


def submission_dir(vault: Path) -> Path:
    return canonical_dir(vault) / SUBMISSION_DIR


def processed_dir(vault: Path) -> Path:
    return submission_dir(vault) / PROCESSED_DIR


def situation_dir(vault: Path) -> Path:
    return canonical_dir(vault) / SITUATION_DIR


def forget_dir(vault: Path) -> Path:
    return canonical_dir(vault) / FORGET_DIR


def session_dir(vault: Path) -> Path:
    return canonical_dir(vault) / SESSION_DIR


def ensure_vault(vault: Path) -> None:
    if not (vault / AGENT_CONTEXT).is_dir():
        raise VaultMissing(
            f"vault not initialized at {vault} — run \"memory init --vault <path>\" "
            f"(or set {VAULT_ENV})"
        )


def atomic_write(path: Path, text: str) -> None:
    """Write via temp file + rename so concurrent readers never see partial content.

    The temp file is flushed and fsynced before the rename (batch B): without
    the fsync a power loss could leave the rename pointing at a temp file
    whose bytes never reached the disk — an empty or stale canonical note.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        # A failed replace (read-only target, locked file) must not leave a
        # stray temp file inside the vault; the caller still sees the error.
        tmp.unlink(missing_ok=True)
        raise


def atomic_create(path: Path, text: str) -> bool:
    """Create ``path`` with complete content, without replacing an existing file.

    A same-directory hard link makes both publication and exclusive creation a
    single filesystem operation.  This lets concurrent submitters retry a new
    file name without exposing a partly-written inbox entry to the promoter.
    On filesystems without hard-link support (FAT32, some network mounts) we
    fall back to O_CREAT|O_EXCL so exclusive creation is still preserved.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        except OSError:
            # Hard links unsupported here: publish via an exclusive create.
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                return False
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
                handle.flush()
        return True
    finally:
        tmp.unlink(missing_ok=True)


def read_maybe(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


# Vault-root subdirectories that hold recallable knowledge notes (used by
# indexed_files below). ``40-Reference`` is deliberately NOT here: it is
# reference documentation, and the credential tables live there — indexing it
# would push credential labels into search results.
KNOWLEDGE_SUBDIRS = ("20-Knowledge", "30-Knowledge")

# Areas inside 50-Agent-Context that are out of the index BY DESIGN — the
# unindexed-notes tripwire must not fire on them. 情境信息/未归类事实.md is the
# one exception (it IS indexed); every other file there is workflow state.
NON_INDEXED_AREAS = frozenset({
    SUBMISSION_DIR,
    SESSION_DIR,
    "Hermes会话自动归档",
    SITUATION_DIR,
    FORGET_DIR,
    "知识库周报",
})


def _index_skip_name(name: str) -> bool:
    """True for a file or folder name the derived index never treats as a fact note."""
    lower = name.lower()
    return (
        name.startswith(("_", "."))
        or name == "README.md"
        or is_conflict_copy(name)
        or ".bak" in lower
    )


def indexed_files(vault: Path) -> list[Path]:
    """Canonical .md files that actually hold facts (moved verbatim from
    index.py, B2 — this is vault layout, not storage).

    Notes under ``50-Agent-Context/`` are walked recursively so a large
    canonical note split into a sub-volume folder (``工程执行规则/*.md``)
    stays searchable. ``情境信息/未归类事实.md`` is the one nested situation
    note that holds facts; the rest of 情境信息/ is workflow state
    (待晋升 / 冲突 / 已裁决) and 已处理/ is the inbox archive.

    Sync-client conflict copies (``note 2.md``, ``note-副本.md`` …) are skipped:
    they are an unresolved duplicate of a note, not another source of truth.
    ``README.md`` is skipped too (batch D4, backlog finding #4): it documents
    the directory for humans — template instructions kept masquerading as
    facts in the index and in the promoter's candidates.

    Knowledge subdirectories of the vault (``20-Knowledge``, ``30-Knowledge``)
    are indexed recursively: the promoters file knowledge facts there, and a
    top-level-only glob made every one of those facts permanently invisible to
    search. ``40-Reference`` stays out — it is reference documentation and the
    credential tables live there, not recallable facts. The workflow/archive
    areas inside 50-Agent-Context (inbox, archives, situation, forget area)
    stay out for the same duplicate/stale-row reasons as before. Dot-prefixed,
    underscore-prefixed and ``.bak*`` names are skipped at every depth.
    """
    ctx = canonical_dir(vault)
    if not ctx.is_dir():
        return []
    files: list[Path] = []
    for p in sorted(ctx.rglob("*.md")):
        if not p.is_file() or _index_skip_name(p.name):
            continue
        rel = p.relative_to(ctx)
        if any(_index_skip_name(part) for part in rel.parts[:-1]):
            continue
        if len(rel.parts) > 1 and rel.parts[0] in NON_INDEXED_AREAS:
            if rel.as_posix() != UNCLASSIFIED_FACT_REL:
                continue
        files.append(p)
    for subdir in KNOWLEDGE_SUBDIRS:
        base = vault / subdir
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.md")):
            if not p.is_file() or _index_skip_name(p.name):
                continue
            if any(_index_skip_name(part) for part in p.relative_to(base).parts[:-1]):
                continue
            files.append(p)
    return files


# Vault-template areas that hold the user's own workspace (journal, inbox,
# reference, …), never agent memory: the unindexed-notes tripwire ignores
# them. The template ships only 50-Agent-Context, so anything the template
# does not know about is NOT listed here — a note landing in an unknown vault
# directory is exactly the blind spot the tripwire exists to catch.
KNOWN_NON_MEMORY_DIRS = frozenset({
    "00-Meta", "10-Inbox", "15-Personal", "20-Projects", "40-Reference",
    "60-Runtime", "70-Templates", "80-Journal", "90-Archive",
})


def unindexed_notes(vault: Path) -> dict:
    """Vault notes that no index surface covers (a genuine blind spot).

    Blind-spot tripwire (audit finding #11): doctor used to self-check with
    indexed_files() — which only ever saw what was already indexed, so a whole
    subtree could drop out of recall without a single warning. This walks the
    whole vault and subtracts what is out of the index ON PURPOSE:

      * the template's non-memory areas (00-Meta, 10-Inbox, 80-Journal, …);
      * `.`/`_`-prefixed paths (dot dirs, backup dirs like _repair_backup);
      * sync-conflict copies and README.md;
      * the 50-Agent-Context areas that hold workflow/archive state by design.

    Whatever still has no index surface is a real blind spot.
    """
    ctx = canonical_dir(vault)
    if not ctx.is_dir():
        return {"count": 0, "files": []}
    indexed: set[str] = {str(p) for p in indexed_files(vault)}
    unindexed: list[str] = []
    for p in sorted(vault.rglob("*.md")):
        if not p.is_file() or str(p) in indexed:
            continue
        parts = p.relative_to(vault).parts
        top = parts[0]
        if top in KNOWN_NON_MEMORY_DIRS:
            continue
        if any(_index_skip_name(part) for part in parts):
            continue
        if p.name == "README.md" or is_conflict_copy(p.name):
            continue
        if top == AGENT_CONTEXT and len(parts) > 1 and parts[1] in NON_INDEXED_AREAS:
            continue
        unindexed.append(str(p.relative_to(vault)))
    return {"count": len(unindexed), "files": unindexed[:20]}


# --------------------------------------------------------------------------
# The one executor: plan → apply (lock → recover → validate → journal → write)
# --------------------------------------------------------------------------


def apply(vault: Path, changeset, *, take_lock: bool = True):
    """Execute a planned ChangeSet against canonical notes.

    This is the ONLY place that takes the vault lock for canonical writes and
    the ONLY place canonical notes get written from a plan (the writers build
    a ChangeSet first; the old inline ``with file_lock`` blocks in
    promoter.promote / forgetter.demote / maintenance.repair_existing are its
    predecessors — core/tests/test_write_lock.py keeps the new shape honest).

    Sequence under the lock: ``journal.recover`` (roll back an uncommitted
    predecessor) → staleness validation (re-plan once if the world moved
    while the plan was being built) → ``journal`` intent → per-change
    ``atomic_write`` → ``journal`` commit. No-op changes (after == before)
    are skipped, and a ChangeSet that is entirely no-ops never touches the
    journal.

    ``take_lock=False`` is for callers that ALREADY hold the vault lock and
    must not deadlock on the non-reentrant thread lock (auto_promote wraps
    promote + archive in one lock and calls promote(locked=True)).
    """
    if not take_lock:
        return _apply_locked(vault, changeset)
    with file_lock(vault):
        return _apply_locked(vault, changeset)


def _apply_locked(vault: Path, changeset):
    _journal_recover(vault)
    # Optimistic concurrency: the plan was built without the lock, so
    # re-validate under it. A stale plan with a ``replan`` callback gets one
    # re-plan; without one it is refused — writing over a file the plan never
    # read would be guessing.
    for _ in range(2):
        stale = [
            c
            for c in changeset.changes
            if read_maybe(c.doc) not in (c.before_text, c.after_text)
        ]
        if not stale:
            break
        if changeset.replan is None:
            raise RuntimeError(
                f"stale {changeset.reason} plan: the vault changed while the "
                "change set was applied — re-run the command"
            )
        changeset = changeset.replan()
    else:
        raise RuntimeError(
            f"stale {changeset.reason} plan: the vault changed while the "
            "change set was applied — re-run the command"
        )
    changed = [c for c in changeset.changes if c.after_text != c.before_text]
    if not changed:
        return changeset
    seq = _journal_write_intent(vault, changeset)
    for change in changed:
        if change.op == "backup_doc":
            change.doc.parent.mkdir(parents=True, exist_ok=True)
        elif change.op != "rewrite_doc":
            raise ValueError(f"unknown change op {change.op!r}")
        atomic_write(change.doc, change.after_text)
    _journal_write_commit(vault, seq)
    return changeset
