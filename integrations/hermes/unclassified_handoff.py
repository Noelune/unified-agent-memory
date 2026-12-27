# -*- coding: utf-8 -*-
"""P1 Hermes handoff for facts that could not be classified.

This module deliberately does **not** add a new queue or a new canonical
location. It reuses the existing core fallback note
``50-Agent-Context/情境信息/未归类事实.md`` and the core vault executor, so the
handoff participates in the same ``<vault>/.lock`` / journal / atomic-write
path as the core promoter.

The Hermes promoter's ``append_grouped`` currently counts ``DEFAULT_TARGET``
candidates as ``unclassified_skipped`` and returns without writing them.  The
caller can use this module to make that skip a durable, idempotent handoff:

    handoff = handoff_unclassified(vault, candidates, eligible=...)
    archive_candidates, held = partition_for_archive(
        candidates, handoff["handled_keys"], eligible=...
    )

Only unclassified candidates that are actually eligible for promotion should
be handed off.  Noise rejected by the Hermes ``is_promotable_fact`` gate stays
on its existing path and is not silently reclassified here.
"""
from __future__ import annotations

import os
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, Iterable


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core"))

from unified_memory.domain.markdown import bare_fact_line  # noqa: E402
from unified_memory.domain.model import Change, ChangeSet  # noqa: E402
from unified_memory.domain.policy import (  # noqa: E402
    AGENT_CONTEXT,
    UNCLASSIFIED_FACT_REL,
    iter_canonical_note_paths,
)
from unified_memory.infra.journal import (  # noqa: E402
    pending_intent as journal_pending_intent,
    recover as journal_recover,
)
from unified_memory.infra.lock import file_lock  # noqa: E402
from unified_memory.infra.vault import (  # noqa: E402
    apply as apply_changes,
    canonical_dir,
    ensure_vault,
    read_maybe,
)


TARGET_REL = f"{AGENT_CONTEXT}/{UNCLASSIFIED_FACT_REL}"
DEFAULT_HEADER = "# Hermes梦境未归类事实\n\n> 由 Hermes 梦境晋升流程自动维护。\n"
DEFAULT_ARCHIVE_FOLDER = "会话归档"

# The four follow-up kinds P1 must keep distinct.  Only ``unclassified`` is
# handled by this module; the others remain on their existing mechanisms:
#   - needs_user     -> existing 情境信息/事实冲突待裁决.md
#   - transient_io   -> source stays in inbox/archive, caller retries
#   - system_blocked -> caller fails visibly, source stays in inbox/archive
HANDOFF_KINDS = {
    "unclassified": "write to existing 未归类事实.md; no retry loop",
    "needs_user": "existing 事实冲突待裁决.md; never auto-adjudicate",
    "transient_io": "leave source in inbox/archive for a later run",
    "system_blocked": "fail visibly; leave source in inbox/archive",
}


def _norm_rel(value: Any) -> str:
    return str(value or "").replace("\\", "/").strip("/")


def _field(candidate: Any, name: str, default: Any = "") -> Any:
    if isinstance(candidate, dict):
        return candidate.get(name, default)
    return getattr(candidate, name, default)


def is_unclassified_candidate(candidate: Any) -> bool:
    """True when a Hermes candidate targets the existing unclassified note."""
    return _norm_rel(_field(candidate, "target_rel")) == TARGET_REL


def _fact_key(text: Any) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    line = raw if raw.startswith("- ") else f"- {raw}"
    bare = bare_fact_line(line)
    return bare.casefold() if bare else ""


def _path_key(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _uncommitted_before_texts(vault: Path) -> dict[str, str]:
    """``before_text`` per doc of a pending (uncommitted) journal intent.

    Read-only view of what ``journal.recover`` would restore, for dry-run.
    """
    intent = journal_pending_intent(vault)
    if not intent:
        return {}
    return {
        _path_key(change["doc"]): str(change.get("before_text") or "")
        for change in intent.get("changes", [])
        if change.get("doc")
    }


def recover_pending_journal(vault: Path) -> dict:
    """Roll back an uncommitted core write under the core vault lock."""
    with file_lock(Path(vault)):
        return journal_recover(Path(vault))


def _canonical_fact_keys(
    vault: Path, overrides: dict[str, str] | None = None
) -> set[str]:
    """Normalized fact keys from canonical notes plus the fallback note."""
    overrides = overrides or {}
    keys: set[str] = set()
    paths = [vault / rel for rel in iter_canonical_note_paths(vault)]
    fallback = canonical_dir(vault) / UNCLASSIFIED_FACT_REL
    if fallback not in paths:
        paths.append(fallback)
    for path in paths:
        key = _path_key(path)
        if key in overrides:
            text = overrides[key]
        elif path.is_file():
            text = read_maybe(path)
        else:
            continue
        for line in text.splitlines():
            if not line.lstrip().startswith("-"):
                continue
            key = _fact_key(line)
            if key:
                keys.add(key)
    return keys


def _provenance_line(candidate: Any, today: str) -> str:
    text = str(_field(candidate, "text") or "").strip()
    origin = str(_field(candidate, "origin") or "hermes").strip().lower()
    day = str(_field(candidate, "day") or "").strip()
    event_id = str(_field(candidate, "event_id") or "").strip()
    if origin == "submission":
        source = f"[[Agent提交区/{day}]]" if day else "[[Agent提交区]]"
    else:
        # Link the archive folder the candidate was actually read from; the
        # Hermes archive directory has been renamed before.
        source_path = str(_field(candidate, "source") or "").replace("\\", "/")
        folder = source_path.rsplit("/", 2)[-2] if source_path.count("/") >= 1 else ""
        folder = folder or DEFAULT_ARCHIVE_FOLDER
        source = f"[[{folder}/{day}]]" if day else f"[[{folder}]]"
        if event_id:
            source += f"，事件 `{event_id}`"
    return f"- {text}（写入 {today}｜来源：{source}）"


def _default_eligible(candidate: Any) -> bool:
    return is_unclassified_candidate(candidate)


def handoff_unclassified(
    vault: Path,
    candidates: Iterable[Any],
    *,
    eligible: Callable[[Any], bool] | None = None,
    dry_run: bool = False,
) -> dict:
    """Hand off eligible unclassified candidates to the existing fallback note.

    The operation is idempotent: a fact already present in any canonical note
    (or already in ``未归类事实.md``) is counted as a duplicate and is never
    appended again.  Writes happen under the core vault lock through the core
    executor; a write failure propagates to the caller so the source must stay
    in the inbox/archive for retry rather than being archived as handled.

    Returns:
        handed_off: newly written lines
        duplicates: candidates already present in canonical/fallback notes
        ignored: candidates not eligible for this handoff
        handled_keys: normalized keys safe for archive gating
        handled_event_ids: event ids whose source is safe to mark processed
        changed: whether the fallback note changed
    """
    vault = Path(vault)
    ensure_vault(vault)
    candidates = list(candidates)
    eligible_fn = eligible or _default_eligible
    target = canonical_dir(vault) / UNCLASSIFIED_FACT_REL
    today = time.strftime("%Y-%m-%d")

    with nullcontext() if dry_run else file_lock(vault):
        # Text left behind by a write whose journal commit never landed is
        # not a fact: recover it before dedup, or (dry-run) read past it.
        if dry_run:
            existing = _canonical_fact_keys(vault, _uncommitted_before_texts(vault))
        else:
            journal_recover(vault)
            existing = _canonical_fact_keys(vault)
        planned: list[tuple[Any, str, str]] = []
        handled_keys: set[str] = set()
        handled_event_ids: set[str] = set()
        duplicates = 0
        ignored = 0

        for candidate in candidates:
            if not is_unclassified_candidate(candidate) or not eligible_fn(candidate):
                ignored += 1
                continue
            text = str(_field(candidate, "text") or "").strip()
            key = _fact_key(text)
            if not key:
                ignored += 1
                continue
            event_id = str(_field(candidate, "event_id") or "").strip()
            if key in existing:
                duplicates += 1
                handled_keys.add(key)
                if event_id:
                    handled_event_ids.add(event_id)
                continue
            existing.add(key)
            line = _provenance_line(candidate, today)
            planned.append((candidate, key, line))
            handled_keys.add(key)
            if event_id:
                handled_event_ids.add(event_id)

        changed = False
        if planned and not dry_run:
            before = read_maybe(target)
            if before.strip():
                prefix = before if before.endswith("\n") else before + "\n"
            else:
                prefix = DEFAULT_HEADER
            lines = [line for _, _, line in planned]
            after = (
                prefix
                + "\n---\n"
                + f"## Hermes 未归类交接 {today}\n"
                + "\n".join(lines)
                + "\n"
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            changeset = ChangeSet(
                actor="hermes-promoter",
                reason="handoff-unclassified",
                changes=(
                    Change(
                        op="rewrite_doc",
                        doc=target,
                        before_text=before,
                        after_text=after,
                        facts=tuple(
                            (str(_field(c, "source") or "hermes"), str(_field(c, "text") or ""))
                            for c, _, _ in planned
                        ),
                    ),
                ),
            )
            # We already hold the core vault lock; take_lock=False avoids the
            # non-reentrant thread lock while still using the one executor.
            apply_changes(vault, changeset, take_lock=False)
            changed = True

        return {
            "target": str(target),
            "handed_off": len(planned),
            "duplicates": duplicates,
            "ignored": ignored,
            "handled_keys": sorted(handled_keys),
            "handled_event_ids": sorted(handled_event_ids),
            "changed": changed,
            "dry_run": bool(dry_run),
        }


def partition_for_archive(
    candidates: Iterable[Any],
    handled_keys: Iterable[str],
    *,
    eligible: Callable[[Any], bool] | None = None,
) -> tuple[list[Any], list[Any]]:
    """Split candidates into (safe_to_archive, held_unclassified).

    Non-unclassified candidates keep their existing archive behavior.  An
    unclassified candidate is safe to archive only when its normalized key is
    in ``handled_keys`` (written or already present).  Eligible unclassified
    candidates that failed handoff stay held in the inbox for retry.  Noise
    rejected by the caller's ``eligible`` predicate keeps the existing archive
    behavior rather than becoming a new failure queue.
    """
    handled = set(handled_keys)
    eligible_fn = eligible or _default_eligible
    safe: list[Any] = []
    held: list[Any] = []
    for candidate in candidates:
        if not is_unclassified_candidate(candidate):
            safe.append(candidate)
            continue
        if not eligible_fn(candidate):
            safe.append(candidate)
            continue
        key = _fact_key(_field(candidate, "text"))
        if key and key in handled:
            safe.append(candidate)
        else:
            held.append(candidate)
    return safe, held


def report_required(
    *,
    added: int = 0,
    new_candidates: int = 0,
    hygiene_changed: int = 0,
    conflicts: int = 0,
    pulled: bool = False,
    unclassified: int = 0,
    handoff_held: int = 0,
    failures: int = 0,
) -> bool:
    """Whether a Hermes cron run has something observable to report.

    The existing wrapper prints ``[SILENT]`` before inspecting
    ``unclassified_skipped``.  P1 keeps the same quiet-run optimization but
    makes unclassified handoffs, held retry items and failures observable.
    """
    return any(
        int(value or 0) > 0
        for value in (
            added,
            new_candidates,
            hygiene_changed,
            conflicts,
            unclassified,
            handoff_held,
            failures,
        )
    ) or bool(pulled)
