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
import re
import time
from pathlib import Path

from ...domain.markdown import bare_fact_line, looks_like_credential
from ...infra import taskqueue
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


def iter_archive_candidates(vault: Path, since: str = "") -> tuple[list[dict], int]:
    """Read-only candidates from both archive folder names.

    Returns ``(candidates, archive_count)``.  Each candidate has
    ``archive`` (context-relative), ``line``, ``key`` and ``fact``.
    """
    ensure_vault(vault)
    ctx = canonical_dir(vault)
    candidates: list[dict] = []
    archives = 0
    for dirname in ARCHIVE_DIRS:
        base = ctx / dirname
        for path in sorted(base.glob("*.md")) if base.is_dir() else []:
            if since and path.stem[:10] < since:
                continue
            archives += 1
            inside = False
            for number, raw in enumerate(read_maybe(path).splitlines(), 1):
                line = raw.strip()
                if line.startswith("#"):
                    inside = bool(CANDIDATE_HEADING_RE.match(line))
                    continue
                bare = bare_fact_line(line) if inside and line.startswith("-") else ""
                if bare and not bare.startswith("未检测到明显长期事实"):
                    rel = f"{dirname}/{path.name}"
                    key = hashlib.sha256(f"{rel}\n{bare}".encode("utf-8")).hexdigest()[:16]
                    candidates.append({"archive": rel, "line": number, "key": key, "fact": bare})
    return candidates, archives


def _submission_name(key: str) -> str:
    return f"{FILE_PREFIX}{key}.md"


def _body(candidate: dict) -> str:
    return (
        f"<!-- digest-source: {candidate['archive']} -->\n"
        f"<!-- archive-candidate: key={candidate['key']} line={candidate['line']} -->\n"
        f"- {candidate['fact']}\n"
    )


def _already_handed_off(vault: Path, name: str) -> bool:
    inbox = submission_dir(vault)
    if (inbox / name).is_file():
        return True
    done = processed_dir(vault)
    if not done.is_dir():
        return False
    stem = Path(name).stem
    return (done / name).is_file() or any(
        path.is_file() and path.suffix == ".md" and path.name.startswith(stem + "-")
        for path in done.iterdir()
    )


def _candidate_payload(candidate: dict) -> dict:
    return {"archive": candidate["archive"], "key": candidate["key"], "line": candidate["line"]}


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
    if status == tasks.FAILED_PERMANENT or status == tasks.WAITING_HUMAN:
        return "capped"
    if status == tasks.RETRYABLE and float(item.get("next_after_ts") or 0) > now:
        return "backoff"
    return ""


def _attempt_handoff(vault: Path, inbox: Path, candidate: dict, payload: dict,
                     item: dict | None, data: dict) -> None:
    try:
        created = atomic_create(inbox / _submission_name(candidate["key"]), _body(candidate))
    except Exception as exc:  # noqa: BLE001 — per-candidate failure isolation
        data["failed"] += 1
        queued = item.get("payload") if item and isinstance(item.get("payload"), dict) else payload
        try:
            tasks.record_failure(vault, KIND, queued, "transient",
                                 f"{type(exc).__name__}: {exc}")
            data["queued"] += 1
        except Exception:  # noqa: BLE001 — queue failure must not hide the write failure
            pass
        return
    if created:
        data["created"] += 1
        data["keys"].append(candidate["key"])
    else:
        data["existing"] += 1
    if _close_queued(vault, item, payload):
        data["closed"] += 1


def handoff_archive_candidates(vault: Path, *, dry_run: bool = True, limit: int = 0,
                               now: float | None = None) -> tuple[str, dict]:
    """Check or create inbox submissions, honoring the existing retry queue."""
    ensure_vault(vault)
    inbox = submission_dir(vault)
    if not inbox.is_dir():
        raise RuntimeError("submission inbox is missing — run memory init")
    candidates, archives = iter_archive_candidates(vault)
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
        name = _submission_name(candidate["key"])
        payload = _candidate_payload(candidate)
        item = _find_queue_item(queue_items, payload)
        if _already_handed_off(vault, name):
            data["existing"] += 1
            if not dry_run and _close_queued(vault, item, payload):
                data["closed"] += 1
            continue
        blocked = _queue_block(item, now)
        if blocked == "done":
            data["existing"] += 1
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
        _attempt_handoff(vault, inbox, candidate, payload, item, data)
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
    candidates, _archives = iter_archive_candidates(vault)
    match = next((c for c in candidates if c["archive"] == archive and c["key"] == key), None)
    if match is None:
        raise HandoffError("permanent", "archive candidate is no longer present")
    fact = str(match.get("fact") or "").strip()
    if not fact or looks_like_credential(fact):
        raise HandoffError("permanent", "archive candidate is not safe to hand off")
    name = _submission_name(match["key"])
    if _already_handed_off(vault, name):
        return
    atomic_create(submission_dir(vault) / name, _body(match))


def retry_handlers(vault: Path) -> dict:
    """Handlers for ``memory retry`` over ``archive-handoff`` queue items."""
    return {KIND: lambda payload: retry_handoff(vault, payload)}
