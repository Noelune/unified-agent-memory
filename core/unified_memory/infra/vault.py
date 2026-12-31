# -*- coding: utf-8 -*-
"""Vault layout and atomic file primitives (moved verbatim from common.py, B1).

This is the ONLY module allowed to write files inside the vault (atomic_write /
atomic_create; see core/tests/test_architecture.py). ``VaultMissing`` is
defined at its raise site here and re-exported by infra.config so the import
surface named in the batch-B taskbook keeps working.
"""
from __future__ import annotations

import errno
import os
import stat
import sys
import uuid
from dataclasses import replace
from pathlib import Path

import ctypes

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
from .journal import snapshot as _journal_snapshot
from .journal import write_commit as _journal_write_commit
from .journal import write_intent as _journal_write_intent
from .errors import VaultMissing
from .lock import file_lock
from . import write_guard


def canonical_dir(vault: Path) -> Path:
    return vault / AGENT_CONTEXT


def canonical_path(vault: Path, doc_id: str) -> Path:
    if doc_id not in CANONICAL_DOCS:
        raise KeyError(
            f"unknown document {doc_id!r} — choose from: {', '.join(CANONICAL_DOCS)}"
        )
    return canonical_dir(vault) / CANONICAL_DOCS[doc_id]


def resolve_canonical_doc(vault: Path, doc_id: str) -> Path | None:
    """Resolve a fixed document id through the same boundary checks as notes."""
    canonical_path(vault, doc_id)
    return resolve_canonical_note(vault, CANONICAL_DOCS[doc_id])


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


def resolve_canonical_note(vault: Path, name: str, *, subdirs: bool = False) -> Path | None:
    """Resolve a note name to a real note under 50-Agent-Context.

    Top-level notes are the normal case. ``情境信息/未归类事实.md`` is also
    indexed (see ``index.indexed_files``), so the exact file name a search hit
    reports has to be readable by name — otherwise that one hit is the single
    row the console can show but cannot open.

    With ``subdirs=True`` a basename can also resolve to one unique indexed
    sub-volume/knowledge note: search reports only the basename, and without
    this fallback every such hit opened as not-found even though the file
    exists. Duplicate basenames stay unresolved rather than opening the wrong
    note, and symlink aliases are skipped so a nested link cannot become an
    alternate spelling of a top-level note.
    """
    name = note_named(name)
    if not is_bare_note_name(name):
        return None
    ctx = canonical_dir(vault)
    paths = NotePaths(vault)
    for candidate in (ctx / name, ctx / UNCLASSIFIED_FACT_REL):
        if candidate.name == name:
            target = paths.resolve(candidate, indexed=True)
            real_root = paths.roots.get(ctx)
            if target is not None and real_root is not None:
                real_rel = target.relative_to(real_root)
                if target.suffix.lower() != ".md":
                    continue
                if len(real_rel.parts) > 1 and real_rel.as_posix() != UNCLASSIFIED_FACT_REL:
                    continue
                return target
    if not subdirs:
        return None
    paths = NotePaths(vault)
    matches: dict[Path, Path] = {}
    for path in indexed_files(vault):
        if path.name != name or path.is_symlink():
            continue
        target = paths.resolve(path, indexed=True)
        if target is not None:
            matches.setdefault(target, target)
    return next(iter(matches.values())) if len(matches) == 1 else None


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


def atomic_write(path: Path, text: str, *, expected: bytes | None = None) -> None:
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
        if expected is not None and (path.is_symlink() or path.read_bytes() != expected):
            raise RuntimeError('target changed before replacement')
        os.replace(tmp, path)
    except BaseException:
        # A failed replace (read-only target, locked file) must not leave a
        # stray temp file inside the vault; the caller still sees the error.
        tmp.unlink(missing_ok=True)
        raise


def atomic_create(path: Path, text: str) -> bool:
    """Publish a flushed file by hard link or exclusive rename; only collisions return False."""

    def unsupported(error):
        return (error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS)
                or getattr(error, "winerror", None) in (1, 50, 120))

    def rename_exclusive():
        if os.name == "nt":
            return os.rename(tmp, path)
        try:
            symbol, at_fdcwd, no_replace = {
                "linux": ("renameat2", -100, 1),
                "darwin": ("renameatx_np", -2, 4),
            }[sys.platform]
            rename = getattr(ctypes.CDLL(None, use_errno=True), symbol)
        except (KeyError, AttributeError) as exc:
            raise OSError(errno.ENOTSUP, "exclusive rename unavailable", path) from exc
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        if rename(at_fdcwd, os.fsencode(tmp), at_fdcwd, os.fsencode(path), no_replace):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), path)

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    handle = tmp.open("x", encoding="utf-8", newline="")
    renamed = False
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno != errno.EPERM and not unsupported(exc):
                raise
            if os.path.lexists(path):
                return False
            try:
                rename_exclusive()
            except FileExistsError:
                return False
            except OSError as failure:
                if failure.errno != errno.EINVAL and not unsupported(failure):
                    raise
                if os.path.lexists(path):
                    return False
                if exc.errno == errno.EPERM:
                    raise exc from failure
                raise
            renamed = True
        return True
    finally:
        if not renamed:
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


class NotePaths:
    """Map allowed note roots to their real directories for one vault scan."""

    def __init__(self, vault: Path):
        self.roots: dict[Path, Path] = {}
        self.base: Path | None = None
        try:
            base = vault.resolve(strict=True)
        except PermissionError:
            raise
        except (OSError, RuntimeError, ValueError):
            return
        self.base = base
        for name in (AGENT_CONTEXT, *KNOWLEDGE_SUBDIRS):
            root = vault / name
            try:
                real = root.resolve(strict=True)
                if real != base and real.is_relative_to(base) and stat.S_ISDIR(real.stat().st_mode):
                    self.roots[root] = real
            except PermissionError:
                raise
            except (OSError, RuntimeError, ValueError):
                continue

    def resolve(self, path: Path, *, indexed: bool = False) -> Path | None:
        """Return the real file only if it stays within its own allowed root."""
        for root, real_root in self.roots.items():
            if not path.is_relative_to(root):
                continue
            rel = path.relative_to(root)
            if ".." in rel.parts:
                return None
            try:
                if self._has_unopenable_link(path):
                    return None
                target = path.resolve(strict=True)
                if not target.is_relative_to(real_root):
                    return None
                if not stat.S_ISREG(target.stat().st_mode):
                    return None
            except PermissionError:
                raise
            except (OSError, RuntimeError, ValueError):
                return None
            real_rel = target.relative_to(real_root)
            vault_rel = target.relative_to(self.base) if self.base is not None else real_rel
            if indexed and self._excluded(root, rel, real_rel, vault_rel):
                return None
            return target
        return None

    @staticmethod
    def skip_name(name: str) -> bool:
        return (
            name.startswith(("_", "."))
            or name == "README.md"
            or is_conflict_copy(name)
            or ".bak" in name.lower()
        )

    @staticmethod
    def _has_unopenable_link(path: Path) -> bool:
        if not path.is_symlink():
            return False
        try:
            return os.readlink(path).endswith(("/", "\\"))
        except OSError:
            return True

    @classmethod
    def _excluded(
        cls, root: Path, rel: Path, real_rel: Path, vault_rel: Path,
    ) -> bool:
        for candidate in (rel, real_rel):
            if candidate.suffix.lower() != ".md" or any(cls.skip_name(part) for part in candidate.parts):
                return True
        if vault_rel.parts and vault_rel.parts[0] in KNOWN_NON_MEMORY_DIRS:
            return True
        if vault_rel.parts[0] != AGENT_CONTEXT:
            return False
        context_rel = Path(*vault_rel.parts[1:])
        return (
            len(context_rel.parts) > 1
            and context_rel.parts[0] in NON_INDEXED_AREAS
            and context_rel.as_posix() != UNCLASSIFIED_FACT_REL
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
    paths = NotePaths(vault)
    if canonical_dir(vault) not in paths.roots:
        return []
    return [
        path
        for root in paths.roots
        for path in sorted(root.rglob("*.md"))
        if paths.resolve(path, indexed=True) is not None
    ]


# Vault-template areas that hold the user's own workspace (journal, inbox,
# reference, …), never agent memory: the unindexed-notes tripwire ignores
# them. The template ships only 50-Agent-Context, so anything the template
# does not know about is NOT listed here — a note landing in an unknown vault
# directory is exactly the blind spot the tripwire exists to catch.
KNOWN_NON_MEMORY_DIRS = frozenset({
    "00-Meta", "10-Inbox", "15-Personal", "20-Projects", "40-Reference",
    "60-Runtime", "70-Templates", "80-Journal", "90-Archive",
})


def unindexed_notes(vault: Path, *, indexed_paths: list[Path] | None = None) -> dict:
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
    indexed: set[str] = {
        str(p) for p in (indexed_files(vault) if indexed_paths is None else indexed_paths)
    }
    unindexed: list[str] = []
    for p in sorted(vault.rglob("*.md")):
        if not p.is_file() or str(p) in indexed:
            continue
        parts = p.relative_to(vault).parts
        top = parts[0]
        if top in KNOWN_NON_MEMORY_DIRS:
            continue
        if any(NotePaths.skip_name(part) for part in parts):
            continue
        if p.name == "README.md" or is_conflict_copy(p.name):
            continue
        if top == AGENT_CONTEXT and len(parts) > 1 and parts[1] in NON_INDEXED_AREAS:
            continue
        unindexed.append(p.relative_to(vault).as_posix())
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
        before = _journal_snapshot(changeset)
        if ((changeset.validate is None or changeset.validate())
                and all(change.matches_snapshot(before[change.doc]) for change in changeset.changes)):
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
    for change in changed:
        write_guard.check_document(vault, change.doc)
    recovery = None
    if changeset.prepare_snapshot is not None:
        recovery = changeset.prepare_snapshot()
        changed = [change for change in changed if change.op != 'backup_doc']
        if (not recovery or not changed or not changeset.validate or not changeset.validate()
                or any(before[change.doc] != change.before_text for change in changed)):
            raise RuntimeError('maintenance scope changed before intent')
    if any(change.op != 'rewrite_doc' for change in changed):
        raise ValueError('unsupported change without verified snapshot')
    plan = replace(changeset, changes=tuple(changed)) if recovery else changeset
    seq = _journal_write_intent(vault, plan, before=before, recovery=recovery)
    for change in changed:
        write_guard.check_document(vault, change.doc)
        if change.doc.resolve() != vault.resolve() / change.doc.relative_to(vault):
            raise RuntimeError('target path changed before replacement')
        original = before[change.doc]
        if original is None:
            if not atomic_create(change.doc, change.after_text):
                raise RuntimeError('target appeared before publication')
        else:
            atomic_write(change.doc, change.after_text, expected=original.encode('utf-8'))
    if any(change.doc.read_bytes() != change.after_text.encode('utf-8') for change in changed):
        raise OSError('target verification failed before commit')
    _journal_write_commit(vault, seq)
    return changeset
