# -*- coding: utf-8 -*-
"""Deterministic handoff of 会话归档 candidates into core's submission inbox.

This is the core-side replacement path for the Hermes promoter's daily
"候选长期事实" candidates.  It does not write canonical notes: it writes one
deterministic submission per candidate under ``Agent提交区`` and lets the normal
promoter review/promote/archive pipeline decide what becomes canonical.

Guarantees:

* **Source retained** — archive files are read only; never edited or moved.
* **Traceable** — each submission carries ``<!-- digest-source: <archive> -->``
  so promotion records ``（溯源：<archive>）`` and drift verification can read
  the original archive back.
* **Idempotent** — the file name is derived from ``sha256(archive + fact)``;
  an existing inbox or processed file with that key is skipped.  Re-running the
  command creates no duplicate submission.
* **Retryable** — a transient write failure is recorded in the core retry
  queue (kind ``archive-handoff``, references only, no fact text) and can be
  retried with ``memory retry`` after the normal backoff.

The default is a read-only check; ``--apply`` is required to create inbox
files.  No scheduler or daemon is started here.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path

from ...domain.markdown import bare_fact_line, looks_like_credential
from ...infra import hookstate, taskqueue
from ...infra.lock import file_lock
from ...infra.vault import atomic_create, canonical_dir, ensure_vault, processed_dir, read_maybe, submission_dir
from . import tasks

ARCHIVE_DIRS = ("会话归档", "Hermes会话自动归档")
CANDIDATE_HEADING_RE = re.compile(r"^#{2,4}\s*候选长期事实")
KIND = "archive-handoff"
FILE_PREFIX = "hermes-archive-"


class HandoffError(RuntimeError):
    """A handoff retry cannot continue; ``error_class`` feeds the retry queue."""

    def __init__(self, error_class: str, message: str):
        super().__init__(message)
        self.error_class = error_class


def archive_path(vault: Path, relative: str) -> Path:
    parts = Path(relative).parts
    if (len(parts) != 2 or parts[0] not in ARCHIVE_DIRS or not parts[1].endswith('.md')
            or Path(relative).as_posix() != relative or any(char in relative for char in '\r\n\0')):
        raise ValueError('invalid archive reference')
    root = canonical_dir(vault)
    path = root / relative
    if root.is_symlink() or path.parent.is_symlink() or path.is_symlink():
        raise ValueError('redirected archive reference')
    return path


def claim_lock(vault: Path):
    directory = hookstate.vault_dir(vault) / 'archive-claims'
    directory.mkdir(parents=True, exist_ok=True)
    return file_lock(directory)


def candidate_key(relative: str, fact: str) -> str:
    return hashlib.sha256(f'{relative}\n{fact}'.encode()).hexdigest()[:16]


def archive_prefix(relative: str) -> str:
    return 'archive-' + hashlib.sha256(relative.encode()).hexdigest()[:16]


def iter_archive_candidates(vault: Path, since: str = '', *, paths: list[Path] | None = None) -> tuple[list[dict], int]:
    """Read-only candidates from both archive folder names.

    Returns ``(candidates, archive_count)``.  Each candidate has
    ``archive`` (context-relative), ``line``, ``key`` and ``fact``.
    """
    ensure_vault(vault)
    ctx = canonical_dir(vault)
    candidates: list[dict] = []
    archives = 0
    if paths is None:
        paths = [path for dirname in ARCHIVE_DIRS if not (ctx / dirname).is_symlink()
                 for path in sorted((ctx / dirname).glob('*.md')) if not path.is_symlink()]
    for path in paths:
        rel = path.relative_to(ctx).as_posix()
        if since and path.stem[:10] < since:
            continue
        archive = archive_path(vault, rel)
        archives += 1
        inside = False
        for number, raw in enumerate(archive.read_text(encoding='utf-8').splitlines(), 1):
            line = raw.strip()
            if line.startswith('#'):
                inside = bool(CANDIDATE_HEADING_RE.match(line))
                continue
            bare = bare_fact_line(line) if inside and line.startswith('-') else ''
            if bare and not bare.startswith('未检测到明显长期事实'):
                candidates.append({'archive': rel, 'line': number, 'key': candidate_key(rel, bare), 'fact': bare})
    return candidates, archives


def _submission_name(key: str) -> str:
    return f"{FILE_PREFIX}{key}.md"


def _body(candidate: dict) -> str:
    return (
        f"<!-- digest-source: {candidate['archive']} -->\n"
        f"<!-- archive-candidate: key={candidate['key']} line={candidate['line']} -->\n"
        f"- {candidate['fact']}\n"
    )


def receipt_files(vault: Path, name: str):
    done = processed_dir(vault)
    for path in (submission_dir(vault) / name, done / name, *done.glob(Path(name).stem + '-*.md')):
        if not path.is_symlink() and path.is_file():
            yield path


def candidate_received(vault: Path, relative: str, fact: str) -> bool:
    key = candidate_key(relative, fact)
    for path in receipt_files(vault, _submission_name(key)):
        if f'- {fact}' in read_maybe(path).splitlines():
            return True
    pattern = f'digest-{archive_prefix(relative)}-*.md'
    for directory in (submission_dir(vault), processed_dir(vault)):
        for path in directory.glob(pattern):
            if path.is_symlink() or not path.is_file():
                continue
            lines = read_maybe(path).splitlines()
            if (lines and lines[0] == f'<!-- digest-source: {canonical_dir(vault).name}/{relative} -->'
                    and f'- {fact}' in lines):
                return True
    return False


def _find_queue_item(queue_items: dict, payload: dict) -> dict | None:
    """Match a candidate by archive + key; line is only a locator."""
    direct = queue_items.get(tasks.idempotency_key(KIND, payload))
    if direct is not None:
        return direct
    for item in queue_items.values():
        queued = item.get("payload") or {}
        if (item.get("kind") == KIND and queued.get("archive") == payload.get("archive")
                and queued.get("key") == payload.get("key")):
            return item
    return None


def _close_queued(vault: Path, item: dict | None, fallback: dict) -> bool:
    """Close an existing queue item after the submission is known to exist."""
    if item is None or item.get("status") == tasks.DONE:
        return False
    queued = item.get("payload") if isinstance(item.get("payload"), dict) else fallback
    tasks.record_success(vault, KIND, queued)
    return True


def _queue_block(item: dict | None, now: float) -> str:
    """Return why a queued candidate cannot be attempted yet ('' = eligible)."""
    if item is None:
        return ""
    status = item.get("status")
    if status == tasks.DONE:
        return "done"
    if status != tasks.RETRYABLE:
        return "capped"
    if status == tasks.RETRYABLE and float(item.get("next_after_ts") or 0) > now:
        return "backoff"
    return ""


def _attempt_handoff(vault: Path, inbox: Path, candidate: dict, payload: dict,
                     item: dict | None, data: dict, now: float) -> None:
    queued = item["payload"] if item else payload

    def create(_payload):
        name = _submission_name(candidate["key"])
        if candidate_received(vault, candidate['archive'], candidate['fact']):
            return False
        if not atomic_create(inbox / name, _body(candidate)):
            raise OSError('submission not confirmed')
        return True

    try:
        outcome = tasks.execute(vault, KIND, queued, create, now=now)
    except (OSError, taskqueue.QueueCorrupt):
        data["failed"] += 1
        return
    status = outcome["result"]
    if status == "failed":
        data["failed"] += 1
        data["queued"] += 1
    elif status not in ("ok", "already_done"):
        data["deferred"] += 1
    elif outcome.get("output"):
        data["created"] += 1
        data["keys"].append(candidate["key"])
    else:
        data["existing"] += 1
    if status == "ok" and item:
        data["closed"] += 1


def handoff_archive_candidates(vault: Path, *, dry_run: bool = True, limit: int = 0,
                               now: float | None = None, paths: list[Path] | None = None) -> tuple[str, dict]:
    """Check or create inbox submissions, honoring the existing retry queue."""
    if dry_run:
        return _handoff(vault, True, limit, now, paths)
    with claim_lock(vault):
        return _handoff(vault, False, limit, now, paths)


def _handoff(vault: Path, dry_run: bool, limit: int, now: float | None, paths: list[Path] | None):
    ensure_vault(vault)
    inbox = submission_dir(vault)
    if not inbox.is_dir():
        raise RuntimeError("submission inbox is missing — run memory init")
    candidates, archives = iter_archive_candidates(vault, paths=paths)
    # Bounded migration runs should pick up new archive files before the backlog.
    if limit > 0:
        candidates.sort(key=lambda candidate: Path(candidate["archive"]).name, reverse=True)
    queue_items = taskqueue.load(vault)["items"]
    now = time.time() if now is None else now
    data = {
        "dry_run": bool(dry_run), "archives": archives, "candidates": len(candidates),
        "would_create": 0, "created": 0, "existing": 0, "unsafe": 0,
        "failed": 0, "queued": 0, "closed": 0, "backoff": 0, "capped": 0,
        "deferred": 0, "keys": [],
    }
    attempted = 0
    for candidate in candidates:
        fact = str(candidate.get("fact") or "").strip()
        if not fact or looks_like_credential(fact):
            data["unsafe"] += 1
            continue
        payload = {field: candidate[field] for field in ("archive", "key", "line")}
        item = _find_queue_item(queue_items, payload)
        if candidate_received(vault, candidate['archive'], fact):
            data["existing"] += 1
            if not dry_run and _close_queued(vault, item, payload):
                data["closed"] += 1
            continue
        blocked = _queue_block(item, now)
        if blocked == "done":
            data["failed"] += 1
            continue
        if blocked in ("capped", "backoff"):
            data[blocked] += 1
            continue
        if limit > 0 and attempted >= limit:
            data["deferred"] += 1
            continue
        attempted += 1
        if dry_run:
            data["would_create"] += 1
            data["keys"].append(candidate["key"])
            continue
        _attempt_handoff(vault, inbox, candidate, payload, item, data, now)
    if data["failed"]:
        status = "partial" if (data["created"] or data["existing"] or data["would_create"]) else "failed"
    elif data["created"] or (dry_run and data["would_create"]):
        status = "ok"
    else:
        status = "nothing_due"
    return status, data


def retry_handoff(vault: Path, payload: dict) -> None:
    """Retry one queued candidate by reference; raise on a real failure."""
    archive = str(payload.get("archive") or "")
    key = str(payload.get("key") or "")
    candidates, _archives = iter_archive_candidates(vault, paths=[archive_path(vault, archive)])
    match = next((c for c in candidates if c["archive"] == archive and c["key"] == key), None)
    if match is None:
        raise HandoffError("permanent", "archive candidate is no longer present")
    fact = str(match.get("fact") or "").strip()
    if not fact or looks_like_credential(fact):
        raise HandoffError("permanent", "archive candidate is not safe to hand off")
    name = _submission_name(match["key"])
    with claim_lock(vault):
        if candidate_received(vault, archive, fact):
            return
        if not atomic_create(submission_dir(vault) / name, _body(match)):
            raise OSError('submission not confirmed')


def retry_handlers(vault: Path) -> dict:
    """Handlers for ``memory retry`` over ``archive-handoff`` queue items."""
    return {KIND: lambda payload: retry_handoff(vault, payload)}


def retry_route(vault: Path) -> tasks.RetryRoute:
    return tasks.RetryRoute('handoff_archive_candidates', 'retry_handoff', KIND, 'candidate',
                            'deterministic submission present', retry_handlers(vault)[KIND], lambda payload: probe(vault))


def probe(vault: Path) -> bool:
    inbox = submission_dir(vault)
    return inbox.is_dir() and os.access(inbox, os.W_OK | os.X_OK)
