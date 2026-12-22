# -*- coding: utf-8 -*-
"""Undeployed P1 adapter for Hermes promotion state closure.

The production script at ``%HERMES_HOME%/scripts/dream_memory_promoter.py``
is intentionally NOT modified by P1.  This module replaces its promotion
entry points as a whole -- ``main()`` (CLI) and ``run()`` -- and fixes the
batch-level leak of the original:

    archived = archive_processed_submissions(deduped)
    promoted_ids = {c.event_id for c in deduped} if added_items else set()
    mark_inbox_processed(promoted_ids)

Because those three operations are source/event-level, one successful fact
must never make a failed or conflicted candidate in the same batch look
processed.  The adapter computes a per-candidate outcome first, then derives
the three persisted sets from only completed/duplicate outcomes.

A source (one submission file, or one daily archive file) is the atomic unit
for every persisted state:

* ``limit`` selects whole sources; a source is never split across runs.
* one held candidate holds every sibling from the same source.
* a submission's event ids enter processed state / inbox marking only after
  that source file was actually moved to ``已处理/``.

Daily archive files are normally read only inside the ``days`` mtime window.
Every daily source a run is about to read is first recorded in
``pending_daily_sources`` of the existing promoter state (key
``<archive folder>/<file name>``), before it is read or parsed; it leaves that
map only once every candidate from it completed safely.  Pending sources are
re-read on later runs regardless of the window, and a fair turn alternates
which of "old pending" and "fresh" sources leads the ``limit`` budget.

The state file is validated by one shared check (``read_state``) before the
CLI runs the digest, TDAI retry or any promotion side effect.

This adapter does not add a new queue, does not change adjudication policy,
and does not write the production vault unless a caller explicitly points it
there.  It uses the caller-supplied promoter module's real helper functions
and the existing core vault lock / journal executor via ``unclassified_handoff``.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core"))

import unclassified_handoff as handoff  # noqa: E402


SAFE_STATUSES = frozenset({
    "promoted",
    "duplicate",
    "safe_skip",
    "handoff_done",
    "handoff_duplicate",
})
HELD_STATUSES = frozenset({
    "held_conflict",
    "held_handoff_failed",
})
PENDING_DAILY_KEY = "pending_daily_sources"
FAIR_TURN_KEY = "pending_daily_turn"
FAIR_TURNS = ("fresh", "pending")
PENDING_ENTRY_FIELDS = ("since", "reason", "fingerprint", "attempted_at")
PENDING_REASONS = frozenset({
    "in_progress",     # recorded before reading; the run has not concluded
    "deferred",        # normal delay: did not fit this run's limit
    "held",            # system failure (handoff/write) on a candidate; retried
    "held_conflict",   # waiting for user adjudication; retried, never decided here
    "unreadable",      # the file could not be read
    "parse_failed",    # the parser result could not be trusted
})
# Retry order inside the pending set: normal delay first, user-blocked last.
_REASON_RANK = {"deferred": 0, "in_progress": 0, "held": 1, "unreadable": 1,
                "parse_failed": 1, "held_conflict": 2}
EXIT_FAILED = 1
EXIT_STATE_ERROR = 3


def _field(candidate: Any, name: str, default: Any = "") -> Any:
    if isinstance(candidate, dict):
        return candidate.get(name, default)
    return getattr(candidate, name, default)


def _event_id(candidate: Any) -> str:
    return str(_field(candidate, "event_id") or "")


def _source(candidate: Any) -> str:
    return str(_field(candidate, "source") or "")


def _is_submission(candidate: Any) -> bool:
    return str(_field(candidate, "origin") or "") == "submission"


def _group_key(candidate: Any) -> str:
    return _source(candidate) or f"event:{_event_id(candidate)}"


def _select_batch(
    candidates: Iterable[Any],
    processed: set[str],
    limit: int,
    priority: Callable[[str], tuple] | None = None,
) -> tuple[list[Any], list[str]]:
    """Pick whole sources, in priority/scan order, up to ``limit`` candidates.

    A source is never truncated.  The first pending source is always taken
    whole even when it alone exceeds ``limit``; later sources that would
    overflow the batch are deferred untouched to the next run.
    """
    groups: dict[str, list[Any]] = {}
    seen: set[tuple[str, str]] = set()
    for candidate in candidates:
        event_id = _event_id(candidate)
        key = (event_id, str(_field(candidate, "text") or "").lower())
        if key in seen or event_id in processed:
            continue
        seen.add(key)
        groups.setdefault(_group_key(candidate), []).append(candidate)

    order = list(groups)
    if priority is not None:
        position = {source: index for index, source in enumerate(order)}
        order.sort(key=lambda source: (priority(source), position[source]))

    selected: list[Any] = []
    deferred: list[str] = []
    for source in order:
        items = groups[source]
        if deferred or (selected and len(selected) + len(items) > limit):
            deferred.append(source)
            continue
        selected.extend(items)
    return selected, deferred


def _changed_texts(write_result: dict) -> set[str]:
    """Fact texts that append_grouped actually wrote (including auto-version)."""
    texts: set[str] = set()
    for change in write_result.get("changed_files") or []:
        for line in change.get("new_lines") or []:
            raw = str(line)
            if raw.startswith("- "):
                raw = raw[2:]
            texts.add(raw.split("（写入 ", 1)[0].strip())
    return texts


def _conflict_texts(write_result: dict) -> set[str]:
    return {
        str(item.get("text") or "").strip()
        for item in (write_result.get("conflicts") or [])
        if isinstance(item, dict)
    }


def _append_grouped(dmp: Any, candidates: list[Any], *, dry_run: bool) -> dict:
    """Call the real ``append_grouped``; in dry-run it must not create notes.

    Hermes' ``append_grouped(dry_run=True)`` still calls ``ensure_note()``,
    which creates a missing target note.  The no-op is swapped in only for
    the duration of the dry-run call.
    """
    if not dry_run:
        return dmp.append_grouped(candidates, dry_run=False)
    original = dmp.ensure_note
    dmp.ensure_note = lambda path, title: None
    try:
        return dmp.append_grouped(candidates, dry_run=True)
    finally:
        dmp.ensure_note = original


def _enqueue_conflicts(dmp: Any, conflicts: list[dict], *, dry_run: bool) -> int:
    # enqueue_conflicts(dry_run=True) still creates a missing queue file.
    if dry_run and conflicts and not Path(dmp.CONFLICT_QUEUE).exists():
        return len(conflicts)
    return dmp.enqueue_conflicts(conflicts, dry_run=dry_run)


def _resolve_statuses(
    dmp: Any,
    vault: Path,
    candidates: Iterable[Any],
    write_result: dict,
    *,
    dry_run: bool,
) -> tuple[dict[int, str], dict]:
    """Resolve one outcome per candidate without writing any state.

    Unclassified candidates are handed off one at a time.  A failure on one
    candidate is caught and isolated; only successfully written or already
    canonical unclassified facts are marked handled.
    """
    candidates = list(candidates)
    changed = _changed_texts(write_result)
    conflicts = _conflict_texts(write_result)
    statuses: dict[int, str] = {}
    handoff_failures: list[dict] = []
    handoff_handed_off = 0
    handoff_duplicates = 0

    for index, candidate in enumerate(candidates):
        text = str(_field(candidate, "text") or "").strip()
        if handoff.is_unclassified_candidate(candidate):
            if not getattr(dmp, "is_promotable_fact")(text):
                # Noise never enters canonical and keeps the pre-existing
                # archive behavior; it is not a retriable unclassified fact.
                statuses[index] = "safe_skip"
                continue
            try:
                result = handoff.handoff_unclassified(
                    vault, [candidate], dry_run=dry_run
                )
            except Exception as exc:  # noqa: BLE001 — isolate per candidate
                statuses[index] = "held_handoff_failed"
                handoff_failures.append({
                    "event_id": _event_id(candidate),
                    "source": _source(candidate),
                    "text": text,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue
            if result.get("handed_off", 0) > 0:
                statuses[index] = "handoff_done"
                handoff_handed_off += result["handed_off"]
            elif result.get("duplicates", 0) > 0:
                statuses[index] = "handoff_duplicate"
                handoff_duplicates += result["duplicates"]
            else:
                statuses[index] = "held_handoff_failed"
                handoff_failures.append({
                    "event_id": _event_id(candidate),
                    "source": _source(candidate),
                    "text": text,
                    "error": "handoff returned no handled key",
                })
            continue

        if text in conflicts:
            statuses[index] = "held_conflict"
        elif text in changed:
            statuses[index] = "promoted"
        elif not getattr(dmp, "is_promotable_fact")(text):
            statuses[index] = "safe_skip"
        else:
            # append_grouped skipped it as duplicate/keep_old.  That is an
            # explicit no-op verdict, so the source is safe to retire.
            statuses[index] = "duplicate"

    handoff_report = {
        "handed_off": handoff_handed_off,
        "duplicates": handoff_duplicates,
        "failures": handoff_failures,
    }
    return statuses, handoff_report


def _state_sets(
    candidates: Iterable[Any],
    statuses: dict[int, str],
) -> tuple[list[Any], set[str], set[str], set[str]]:
    """Derive archive candidates, closable event ids and held identifiers."""
    candidates = list(candidates)
    held_sources: set[str] = set()
    held_event_ids: set[str] = set()
    for index, candidate in enumerate(candidates):
        if statuses.get(index) not in SAFE_STATUSES:
            held_sources.add(_group_key(candidate))
            held_event_ids.add(_event_id(candidate))

    archive_candidates: list[Any] = []
    closable_event_ids: set[str] = set()
    for index, candidate in enumerate(candidates):
        event_id = _event_id(candidate)
        # A source file is atomic at the archive layer: one failed sibling
        # means the whole submission stays in the inbox.  The event id is
        # likewise withheld from processed state and inbox marking.
        if _group_key(candidate) in held_sources or event_id in held_event_ids:
            continue
        archive_candidates.append(candidate)
        if event_id:
            closable_event_ids.add(event_id)
    return archive_candidates, closable_event_ids, held_sources, held_event_ids


def _archive_by_source(
    dmp: Any,
    archive_candidates: Iterable[Any],
    *,
    dry_run: bool,
) -> tuple[set[str], set[str]]:
    """Archive submission sources one at a time; return (archived, failed).

    ``archive_processed_submissions`` swallows move errors and only returns a
    count, so each source is archived on its own and verified afterwards.
    """
    by_source: dict[str, list[Any]] = {}
    for candidate in archive_candidates:
        if _is_submission(candidate):
            by_source.setdefault(_source(candidate), []).append(candidate)

    archived: set[str] = set()
    failed: set[str] = set()
    for source, items in by_source.items():
        try:
            moved = dmp.archive_processed_submissions(items, dry_run=dry_run)
        except Exception:  # noqa: BLE001 — a failed move keeps the source pending
            moved = 0
        if moved == 1 and (dry_run or not Path(source).exists()):
            archived.add(source)
        else:
            failed.add(source)
    return archived, failed


def _processed_event_ids(
    archive_candidates: Iterable[Any],
    archived_sources: set[str],
) -> set[str]:
    """Event ids whose whole source is closed (archived, or not archivable)."""
    archive_candidates = list(archive_candidates)
    blocked: set[str] = set()
    closed: set[str] = set()
    for candidate in archive_candidates:
        event_id = _event_id(candidate)
        if not event_id:
            continue
        if _is_submission(candidate) and _source(candidate) not in archived_sources:
            blocked.add(event_id)
        else:
            closed.add(event_id)
    return closed - blocked


# --------------------------------------------------------------------------
# State: one shared validation for the CLI precheck and the run itself
# --------------------------------------------------------------------------


def _valid_daily_name(name: str) -> bool:
    return _safe_component(name) and name.endswith(".md")


def _safe_component(value: str) -> bool:
    return (
        isinstance(value, str) and bool(value) and value not in (".", "..")
        and not any(ch in value for ch in "\\/:\0")
    )


def _pending_key(folder: str, name: str) -> str:
    return f"{folder}/{name}"


def _split_pending_key(key: str, default_folder: str) -> tuple[str, str] | None:
    """``<folder>/<name>``; a legacy bare name means the current folder."""
    if not isinstance(key, str):
        return None
    parts = key.split("/")
    if len(parts) == 1:
        folder, name = default_folder, parts[0]
    elif len(parts) == 2:
        folder, name = parts
    else:
        return None
    if not _safe_component(folder) or not _valid_daily_name(name):
        return None
    return folder, name


def validate_state(state: Any) -> str:
    """Why ``state`` is not a usable promoter state ("" when it is).

    Legacy states that lack the P1 fields are valid; fields that are present
    must have the expected shape.
    """
    if not isinstance(state, dict):
        return "state is not a JSON object"
    ids = state.get("processed_event_ids", [])
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        return "processed_event_ids is not a list of strings"
    pending = state.get(PENDING_DAILY_KEY, {})
    if not isinstance(pending, dict):
        return f"{PENDING_DAILY_KEY} is not an object"
    for key, entry in pending.items():
        if _split_pending_key(key, "_") is None:
            return f"{PENDING_DAILY_KEY} has an invalid source key"
        if not isinstance(entry, dict):
            return f"{PENDING_DAILY_KEY} entry is not an object"
        if any(not isinstance(entry.get(name, ""), str) for name in PENDING_ENTRY_FIELDS):
            return f"{PENDING_DAILY_KEY} entry has a non-string field"
        if entry.get("reason", "in_progress") not in PENDING_REASONS:
            return f"{PENDING_DAILY_KEY} entry has an unknown reason"
    if state.get(FAIR_TURN_KEY, FAIR_TURNS[0]) not in FAIR_TURNS:
        return f"{FAIR_TURN_KEY} is invalid"
    return ""


def read_state(dmp: Any) -> tuple[dict, str]:
    """Load the promoter state through Hermes' ``load_json`` and validate it.

    Returns ``(state, error)``.  A missing file is a fresh, valid state.  On
    error the file is left untouched; nothing may be written over it.
    """
    path = Path(dmp.STATE)
    if not path.exists():
        return {"processed_event_ids": []}, ""
    loaded = dmp.load_json(path, None)
    if loaded is None:
        return {}, "state file is unreadable or not valid JSON"
    error = validate_state(loaded)
    return (loaded if not error else {}), error


def _state_error_result(error: str, *, dry_run: bool) -> dict:
    return {
        "ok": False,
        "dry_run": bool(dry_run),
        "state_error": error,
        "aborted": "state_error",
        "candidates_new": 0,
        "processed_event_ids": [],
        "pending_daily_sources": [],
    }


def _write_state(dmp: Any, state: dict, processed: set[str], pending: dict,
                 turn: str) -> None:
    state["processed_event_ids"] = sorted(processed)[-5000:]
    if pending:
        state[PENDING_DAILY_KEY] = pending
    else:
        state.pop(PENDING_DAILY_KEY, None)
    if turn != FAIR_TURNS[0]:
        state[FAIR_TURN_KEY] = turn
    else:
        state.pop(FAIR_TURN_KEY, None)
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    dmp.write_json(dmp.STATE, state)


def _register_pending(
    pending: dict,
    keys: Iterable[str],
    fingerprints: dict[str, str],
    *,
    reason: str,
    overwrite_reason: bool = False,
) -> dict:
    out = {key: dict(entry) for key, entry in pending.items()}
    for key in keys:
        entry = out.get(key)
        if entry is None:
            entry = out[key] = {
                "since": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "reason": reason,
            }
        elif overwrite_reason:
            entry["reason"] = reason
        if key in fingerprints:
            entry["fingerprint"] = fingerprints[key]
    return out


# --------------------------------------------------------------------------
# Daily sources: listing, durable registration, guarded parsing
# --------------------------------------------------------------------------


def _fingerprint(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()[:16]


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


# Mirrors of the structure ``parse_daily_file`` expects.  The parser swallows
# read/secret-migration errors and silently skips turns/sections it cannot
# match, returning a short or empty list; these let the adapter tell "no
# candidates" apart from "candidates the parser lost".
_TURN_SPLIT = re.compile(r"\n## \d{2}:\d{2}:\d{2} turn `([a-f0-9]{16,64})`\n")
_TURN_LIKE = re.compile(r"(?m)^## [^\n]*turn `")
_SECTION_MARK = "### 候选长期事实 / 待整理重点"
_SECTION = re.compile(
    re.escape(_SECTION_MARK) + r"\n(?P<section>.*?)(?:\n### |\Z)", re.S
)


def _daily_parse_problem(dmp: Any, data: bytes, parsed_count: int) -> str:
    """Why ``parsed_count`` cannot be trusted for this daily file ("" if it can)."""
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    redact = getattr(dmp, "redact", None)
    if callable(redact):
        text = redact(text)
    chunks = _TURN_SPLIT.split(text)
    turns = (len(chunks) - 1) // 2
    if turns == 0:
        if _TURN_LIKE.search(text) or _SECTION_MARK in text:
            return "malformed turn header"
        header_only = all(
            not line.strip() or line.lstrip().startswith(("#", ">"))
            for line in text.splitlines()
        )
        if not header_only:
            return "unrecognized daily format"
        return "" if parsed_count == 0 else f"parser returned {parsed_count} of 0 candidates"
    if len(_TURN_LIKE.findall(text)) != turns:
        return "malformed turn header"
    compact = getattr(dmp, "compact_line", lambda s: s.strip())
    sections = 0
    expected = 0
    for i in range(1, len(chunks), 2):
        match = _SECTION.search(chunks[i + 1] if i + 1 < len(chunks) else "")
        if not match:
            continue
        sections += 1
        for raw in match.group("section").splitlines():
            line = raw.strip()
            if not line.startswith("- "):
                continue
            fact = compact(line[2:])
            if fact and not fact.startswith("未检测到明显长期事实"):
                expected += 1
    if text.count(_SECTION_MARK) != sections:
        return "malformed candidate section"
    if parsed_count != expected:
        return f"parser returned {parsed_count} of {expected} candidates"
    return ""


def _list_daily(dmp: Any, days: int, pending: dict) -> dict:
    """Window daily files merged with pending ones -- nothing is read here.

    Pending keys name ``<folder>/<file>`` relative to the parent of
    ``ARCHIVE_DIR``.  A pending file from a previous archive folder is read
    from that folder.  If that folder no longer has it but the current folder
    has a same-named file, the two are only treated as the same source when
    the recorded fingerprint matches; otherwise the entry is reported as
    ambiguous and nothing is substituted.
    """
    archive = Path(dmp.ARCHIVE_DIR)
    folder = archive.name
    root = archive.parent
    paths: dict[str, Path] = {}
    for item in dmp.iter_recent_daily_files(days):
        path = Path(item)
        paths[_pending_key(folder, path.name)] = path
    window_keys = set(paths)
    missing: list[str] = []
    ambiguous: list[str] = []
    relocated: dict[str, str] = {}
    for key, entry in sorted(pending.items()):
        if key in paths:
            continue
        entry_folder, name = _split_pending_key(key, folder)
        path = root / entry_folder / name
        if not _within(path, root):
            ambiguous.append(key)
            continue
        if path.is_file():
            paths[key] = path
            continue
        moved = archive / name
        if entry_folder != folder and moved.is_file():
            try:
                same = _fingerprint(moved.read_bytes()) == entry.get("fingerprint")
            except OSError:
                same = False
            if same:
                new_key = _pending_key(folder, name)
                relocated[key] = new_key
                paths.setdefault(new_key, moved)
            else:
                ambiguous.append(key)
            continue
        missing.append(key)
    return {
        "paths": dict(sorted(paths.items())),
        "window_keys": window_keys,
        "missing": missing,
        "ambiguous": ambiguous,
        "relocated": relocated,
    }


def _read_daily(dmp: Any, path: Path, *, migrate_secrets: bool) -> dict:
    """Read and parse one daily file; every expected failure stays with it.

    ``KeyboardInterrupt``/``SystemExit`` are not caught: an interrupted run
    must stop, and the source is already registered as pending.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        return {"status": "unreadable", "detail": type(exc).__name__}
    fingerprint = _fingerprint(data)
    try:
        parsed = list(dmp.parse_daily_file(path, migrate_secrets=migrate_secrets))
    except Exception as exc:  # noqa: BLE001 — attributed to this source only
        return {"status": "parse_failed", "detail": f"parser raised {type(exc).__name__}",
                "fingerprint": fingerprint}
    try:
        after = path.read_bytes()
    except OSError:
        return {"status": "parse_failed", "detail": "vanished during scan",
                "fingerprint": fingerprint}
    if after != data:
        return {"status": "parse_failed", "detail": "changed during scan",
                "fingerprint": _fingerprint(after)}
    problem = _daily_parse_problem(dmp, data, len(parsed))
    if problem:
        return {"status": "parse_failed", "detail": problem, "fingerprint": fingerprint}
    return {"status": "ok", "fingerprint": fingerprint, "candidates": parsed}


def _parse_submissions(dmp: Any) -> tuple[list[Any], list[str]]:
    candidates: list[Any] = []
    failed: list[str] = []
    for path in dmp.iter_submission_files():
        try:
            candidates.extend(dmp.parse_submission_file(path))
        except Exception:  # noqa: BLE001 — the file simply stays in the inbox
            failed.append(Path(path).name)
    return candidates, failed


# --------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------


def run_with_handoff(
    dmp: Any,
    *,
    days: int,
    dry_run: bool = False,
    limit: int = 100,
) -> dict:
    """Run Hermes promotion (``run()`` replacement) with precise closure."""
    state, state_error = read_state(dmp)
    if state_error:
        # Without a trustworthy state nothing can be closed or recorded as
        # pending, so the run stops before any write and leaves the corrupt
        # file untouched for manual repair.
        return _state_error_result(state_error, dry_run=dry_run)
    pending_retry = dmp.retry_pending_tdai(dry_run=dry_run)
    processed = set(state.get("processed_event_ids") or [])
    can_persist = not dry_run
    folder = Path(dmp.ARCHIVE_DIR).name
    on_disk_pending = state.get(PENDING_DAILY_KEY) or {}
    loaded_pending = {
        _pending_key(*_split_pending_key(key, folder)): dict(entry)
        for key, entry in on_disk_pending.items()
    }
    listing = _list_daily(dmp, days, loaded_pending)
    loaded_pending = {
        listing["relocated"].get(key, key): entry for key, entry in loaded_pending.items()
    }
    turn = state.get(FAIR_TURN_KEY, FAIR_TURNS[0])

    # Write-ahead: every daily source about to be read is recorded before
    # any read or parse (the parser may have side effects or crash).
    pending = _register_pending(loaded_pending, listing["paths"], {}, reason="in_progress")
    persisted_pending = on_disk_pending
    if can_persist and pending != persisted_pending:
        _write_state(dmp, state, processed, pending, turn)
        persisted_pending = pending

    candidates, submission_parse_failed = _parse_submissions(dmp)
    reads: dict[str, dict] = {}
    source_key: dict[str, str] = {}
    for key, path in listing["paths"].items():
        reads[key] = _read_daily(dmp, path, migrate_secrets=not dry_run)
        source_key[str(path)] = key
        if reads[key]["status"] == "ok":
            candidates.extend(reads[key]["candidates"])
    fingerprints = {key: r["fingerprint"] for key, r in reads.items() if "fingerprint" in r}

    retry_keys = set(loaded_pending)

    def priority(group: str) -> tuple:
        key = source_key.get(group)
        if key in retry_keys:
            entry = pending.get(key, {})
            lead = 0 if turn == "pending" else 1
            return (lead, entry.get("attempted_at", ""), _REASON_RANK.get(entry.get("reason"), 1))
        return (1 if turn == "pending" else 0, "", 0)

    deduped, deferred_sources = _select_batch(candidates, processed, limit, priority)
    groups = {_group_key(c) for c in deduped} | set(deferred_sources)
    has_retry = any(source_key.get(g) in retry_keys for g in groups)
    has_fresh = any(source_key.get(g) not in retry_keys for g in groups)
    next_turn = turn
    if has_retry and has_fresh:
        next_turn = FAIR_TURNS[1] if turn == FAIR_TURNS[0] else FAIR_TURNS[0]

    vault = Path(dmp.VAULT)
    # Roll back an uncommitted core write before anything reads canonical
    # notes for dedup; leftover text from a lost commit is not a fact.
    if dry_run:
        journal_recovery = {"recovered": False, "restored": 0, "skipped": "dry_run"}
    else:
        journal_recovery = handoff.recover_pending_journal(vault)

    write_result = _append_grouped(dmp, deduped, dry_run=dry_run)
    statuses, handoff_report = _resolve_statuses(
        dmp, vault, deduped, write_result, dry_run=dry_run
    )
    archive_candidates, _closable, held_sources, held_event_ids = _state_sets(
        deduped, statuses
    )

    experience_candidates: list[Any] = []
    for candidate in deduped:
        experience_candidates.extend(
            dmp.extract_candidates(
                str(_field(candidate, "text") or ""),
                _source(candidate),
            )
        )
    experience_added = dmp.append_candidates(
        dmp.VAULT, experience_candidates, dry_run=dry_run
    )
    archived_sources, archive_failed_sources = _archive_by_source(
        dmp, archive_candidates, dry_run=dry_run
    )
    processed_event_ids = _processed_event_ids(archive_candidates, archived_sources)
    conflicts_queued = _enqueue_conflicts(
        dmp, write_result.get("conflicts") or [], dry_run=dry_run
    )
    inbox_marked = dmp.mark_inbox_processed(processed_event_ids, dry_run=dry_run)

    # A daily source closes only when it was parsed with a trustworthy result
    # and every candidate read from it completed safely.
    held_system: set[str] = set()
    held_conflict: set[str] = set()
    attempted: set[str] = set()
    for index, candidate in enumerate(deduped):
        key = source_key.get(_source(candidate))
        if key is None:
            continue
        attempted.add(key)
        status = statuses.get(index)
        if status == "held_conflict":
            held_conflict.add(key)
        elif status not in SAFE_STATUSES:
            held_system.add(key)
    deferred_keys = {source_key[g] for g in deferred_sources if g in source_key}
    attempt_stamp = _dt.datetime.now().isoformat(timespec="microseconds")
    final_pending = {key: dict(entry) for key, entry in pending.items()}
    for key, outcome in reads.items():
        if outcome["status"] == "ok":
            if key in held_system:
                reason = "held"
            elif key in held_conflict:
                reason = "held_conflict"
            elif key in deferred_keys:
                reason = "deferred"
            else:
                final_pending.pop(key, None)
                continue
        else:
            reason = outcome["status"]
            attempted.add(key)
        entry = final_pending[key]
        entry["reason"] = reason
        if key in fingerprints:
            entry["fingerprint"] = fingerprints[key]
        if key in attempted:
            entry["attempted_at"] = attempt_stamp

    if can_persist and (
        processed_event_ids or final_pending != persisted_pending or next_turn != turn
    ):
        processed.update(processed_event_ids)
        _write_state(dmp, state, processed, final_pending, next_turn)

    sync_result = dmp.sync_tdai(
        write_result.get("changed_files", []),
        dry_run=dry_run or not bool(write_result.get("added_items", 0)),
    )
    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "state_error": "",
        "archive_files_scanned": len(list(dmp.iter_recent_daily_files(days))),
        "daily_files_scanned": len(fingerprints),
        "pending_daily_retried": sorted(k for k in reads if k not in listing["window_keys"]),
        "pending_daily_sources": sorted(final_pending),
        "pending_daily_closed": sorted(set(loaded_pending) - set(final_pending)),
        "pending_daily_missing": listing["missing"],
        "pending_daily_ambiguous": listing["ambiguous"],
        "pending_daily_relocated": listing["relocated"],
        "pending_daily_unreadable": sorted(
            k for k, r in reads.items() if r["status"] == "unreadable"
        ),
        "pending_daily_parse_failed": {
            k: r["detail"] for k, r in sorted(reads.items()) if r["status"] == "parse_failed"
        },
        "pending_daily_changed": sorted(
            key for key, entry in loaded_pending.items()
            if entry.get("fingerprint") and key in fingerprints
            and entry["fingerprint"] != fingerprints[key]
        ),
        "pending_daily_turn": {"used": turn, "next": next_turn},
        "submission_parse_failed": submission_parse_failed,
        "candidates_found": len(candidates),
        "candidates_new": len(deduped),
        "deferred_sources": deferred_sources,
        "journal_recovery": journal_recovery,
        "processed_event_ids": sorted(processed_event_ids),
        "held_event_ids": sorted(held_event_ids),
        "held_sources": sorted(held_sources),
        "archive_failed_sources": sorted(archive_failed_sources),
        "candidate_statuses": [
            {
                "event_id": _event_id(candidate),
                "source": _source(candidate),
                "text": str(_field(candidate, "text") or ""),
                "status": statuses.get(index),
            }
            for index, candidate in enumerate(deduped)
        ],
        "handoff": handoff_report,
        "promoted_event_ids": len(processed_event_ids),
        "submissions_archived": len(archived_sources),
        "conflicts_queued": conflicts_queued,
        "inbox_marked": inbox_marked,
        "experience_candidates": len(experience_candidates),
        "experience_added": experience_added,
        **write_result,
        "tdai_sync": sync_result,
        "tdai_pending_retry": pending_retry,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Same CLI surface as Hermes ``dream_memory_promoter.main()``."""
    ap = argparse.ArgumentParser(
        description="Promote Hermes auto-archive facts into Obsidian canonical memory"
    )
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--repair-existing", action="store_true",
                    help="Prune noise and duplicates from promoter-owned notes; creates a backup.")
    ap.add_argument("--no-digest", action="store_true",
                    help="skip the session-digest step (LLM distills raw archives into Agent提交区)")
    ap.add_argument("--digest-limit", type=int, default=8,
                    help="max archive files distilled per run (0 = all)")
    return ap


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main_with_handoff(dmp: Any, argv: list[str] | None = None) -> int:
    """``main()`` replacement: state precheck before any side effect.

    ``--repair-existing`` keeps its existing contract: it is a separate
    maintenance entry over promoter-owned notes that never reads or writes the
    promoter state, so it is NOT gated by the state precheck.  Every
    promotion run (default, ``--no-digest``, ``--dry-run``) is gated: the
    digest (which writes into Agent提交区), the TDAI retry and promotion all
    run only after the state validated.  Exit codes: 0 ok, 1 run reported
    ``ok: false``, 3 state precheck failed (structured JSON on stdout).
    """
    args = build_arg_parser().parse_args(argv)
    if args.repair_existing:
        _emit(dmp.repair_existing_auto_notes(dry_run=args.dry_run))
        return 0
    _state, error = read_state(dmp)
    if error:
        result = _state_error_result(error, dry_run=args.dry_run)
        result["digest"] = {"ok": True, "skipped": True, "reason": "state precheck failed"}
        _emit(result)
        return EXIT_STATE_ERROR
    if not args.no_digest:
        digest_result = dmp.run_digest(limit=args.digest_limit, dry_run=args.dry_run)
    else:
        digest_result = {"ok": True, "skipped": True, "reason": "--no-digest"}
    result = run_with_handoff(dmp, days=args.days, dry_run=args.dry_run, limit=args.limit)
    result["digest"] = digest_result
    _emit(result)
    if result.get("state_error"):
        return EXIT_STATE_ERROR
    return 0 if result.get("ok") else EXIT_FAILED
