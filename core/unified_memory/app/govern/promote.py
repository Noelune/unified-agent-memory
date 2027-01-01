# -*- coding: utf-8 -*-
"""promote — execute the pending list against the canonical notes.

`plan_promotion` is the read-only half (it returns a ChangeSet, so `preview`
can show what would happen); `promote` applies it, `archive_sources` retires
the submissions it consumed, and `apply_pending` / `accept` / `auto_promote`
are the three ways a caller picks which entries to run.

Split out of promoter.py in B5.4.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from ...domain import state as domain_state
from ...domain.adjudication import candidate_fact
from ...domain.facts import _move_to_superseded, active_fact_lines, append_active_facts
from ...domain.markdown import bare_fact_line, write_provenance, write_stamp
from ...domain.model import Change, ChangeSet
from ...domain.policy import AGENT_CONTEXT, CANONICAL_DOCS, NON_SUBMISSION_FILES, SUBMISSION_DIR
from ...infra import journal as journal_mod
from ...infra import vault as vault_mod
from ...infra.lock import file_lock
from ...infra.schedule import mark_schedule_run
from ...infra.store import get_conn, record_audit, update_index
from ...infra.store.audit import execution_batch
from ...infra.store.ledger import (
    claim_id_for_text,
    new_claim_id,
    record_supersedence,
    refresh_doc,
)
from ...infra.vault import canonical_dir, canonical_path, processed_dir, read_maybe
from ..maintain.conflict_scan import PROPAGATION_SOURCE, scan_propagation
from . import source_tx
from .oldfact import resolve_target as _resolve_target
from .queue import append_conflict, fact_key, fact_state, pending_facts, read_conflicts
from .report import print_apply_outcome, print_auto_outcome, print_conflict_warning
from .review import classify, parse_pending_list, pending_sources, review, target_path
from .snapshot import read_pending_snapshot, source_fingerprint


def _plan_group(
    vault: Path,
    target: Path,
    group: list[dict],
    today: str,
) -> Change | None:
    """Plan one target note's changes from its pending entries."""
    existing = read_maybe(target)
    if existing and not existing.endswith("\n"):
        existing += "\n"
    # Active facts only: a value that was retired to the history section is
    # not a duplicate of itself, so a genuine revert can be re-promoted.
    prior = set(active_fact_lines(existing))
    additions: list[str] = []
    supersedes: list[str] = []
    pairs: list[tuple[str, str, str]] = []
    facts: list[tuple[str, str]] = []
    for entry in group:
        fact = entry.get("内容") or entry.get("fact") or ""
        # Compare bare fact text on both sides — the previous version
        # compared a bullet-prefixed "bare" against bullet-stripped prior
        # lines, so this guard never fired.
        bare = bare_fact_line(f"- {fact}")
        if not bare or bare in prior:
            continue
        src = entry.get("来源") or entry.get("source") or "inbox"
        # 3A provenance (P0-3): digest-sourced entries carry the session
        # archive they were distilled from; it rides the fact line for good.
        origin = entry.get("溯源") or entry.get("provenance") or ""
        # Batch D: every promoted fact is born with its permanent block id
        # (PLAN §4.1 — the id is generated once, 改文字不改 ID).
        claim_id = new_claim_id()
        line = f"- {fact}{write_stamp(src, today)}{write_provenance(origin)} ^c-{claim_id}\n"
        additions.append(line)
        facts.append((src, fact))
        prior.add(bare)
        old_bare = entry.get("取代") or entry.get("supersede") or ""
        if old_bare:
            supersedes.append(old_bare)
            pairs.append((old_bare, claim_id, fact))
    if not additions:
        return None
    text = append_active_facts(existing, additions)
    # Supersession: move old fact lines under 已取代 (keeps history). The
    # CLAIM table is the contract for that move (batch B5) — the event is
    # legal by definition, and the call pins the plan to the tables.
    for old_bare in supersedes:
        domain_state.transition("claim", "active", "superseded")
        text = _move_to_superseded(text, old_bare)
    return Change(
        op="rewrite_doc", doc=target,
        before_text=existing, after_text=text,
        facts=tuple(facts),
        meta={"kind": "promotion", "pairs": pairs},
    )


def plan_promotion(vault: Path, entries: list[dict]) -> ChangeSet:
    """Read-only: build the ChangeSet promote() would apply.

    The dedup re-check that used to run inside the file lock runs here against
    the current file content; ``infra.vault.apply`` re-validates under the lock
    and re-runs this plan if anything moved while it was being built (the
    ``replan`` callback).
    """
    grouped: dict[Path, list[dict]] = {}
    for entry in entries:
        doc = entry.get("分类") or entry.get("doc") or "other"
        grouped.setdefault(target_path(vault, doc), []).append(entry)

    changes: list[Change] = []
    today = time.strftime("%Y-%m-%d")
    for target, group in grouped.items():
        change = _plan_group(vault, target, group, today)
        if change is not None:
            changes.append(change)
    return ChangeSet(
        actor="promoter", reason="promote", changes=tuple(changes),
        replan=lambda: plan_promotion(vault, entries),
    )


def _eligible_entries(vault: Path, entries: list[dict], claims: list[dict] | None,
                      verified_fact: str) -> tuple[list[dict], list[dict]]:
    viable: list[dict] = []
    if claims is not None:
        for claim in claims:
            if claim.get("state") != "claimed":
                continue
            ok, reason = source_tx.claim_viable(vault, claim)
            if not ok:
                source_tx.abort_claim(vault, claim, reason)
                continue
            viable.append(claim)
            source_tx.mark_claim(vault, claim, "promoting")
        claim_names = {claim["name"] for claim in viable}
        entries = [e for e in entries if source_tx.source_name(e) in claim_names]
    eligible = []
    for entry in entries:
        fact, uncertain = candidate_fact(entry.get('内容') or entry.get('fact') or '')
        key = fact_key(fact)
        if key != verified_fact and (uncertain or fact_state(vault, key).get('status') == 'held'):
            continue
        eligible.append(entry)
    return eligible, viable


@execution_batch
def promote(
    vault: Path, entries: list[dict], *, locked: bool = False, claims: list[dict] | None = None,
    verified_fact: str = '',
) -> list[str]:
    """Plan the promotion, then hand the ChangeSet to the one executor.

    Accepts entries from either source: `apply_pending` (parsed pending list,
    keys `分类`/`内容`/`来源`/`取代`) or `auto_promote` (raw review output, keys
    `doc`/`fact`/`source`/`supersede`). Missing keys fall back to "other"/""/"inbox".

    Entries are grouped per target note and written once per note. The old
    loop rewrote the whole file for every fact, which on a synced vault meant
    one cloud-sync event per fact (and O(facts × file size) writes).

    ``locked=True`` is for callers that already hold the vault lock and wrap
    more steps around this one (auto_promote adds archiving); the executor
    then runs without re-acquiring the non-reentrant lock.
    """
    eligible, viable = _eligible_entries(vault, entries, claims, verified_fact)
    changeset = plan_promotion(vault, eligible)
    try:
        applied = vault_mod.apply(vault, changeset, take_lock=not locked)
    except Exception:
        for change in changeset.changes:
            for source in {source for source, _ in change.facts}:
                record_audit(vault, source, "promote", change.doc.name, outcome="failed",
                             operation=f"promote:{source}:{change.doc.name}", reason_code="write_failed")
        raise
    promoted: list[str] = []
    audited: list[tuple[str, str, str]] = []
    today = time.strftime("%Y-%m-%d")
    for change in applied.changes:
        for src, fact in change.facts:
            promoted.append(f"- {fact}{write_stamp(src, today)}")
            audited.append((src, change.doc.name, fact))
    # Audit AFTER the writes: record_audit opens its own connection, and the
    # file writes above hold no database transaction, so chaining is safe.
    for src, doc_name, fact in audited:
        record_audit(vault, src, "promote", doc_name, fact[:200],
                     operation=f"promote:{src}:{doc_name}", reason_code="accepted")
    # Batch D: refresh the ledger projection for the touched notes and close
    # the superseded claims' validity windows (the pairing rode in the
    # ChangeSet meta, because only the planner knows old-bare → new-id).
    superseded = _ledger_supersedence(vault, applied, today)
    # P1-3 propagation sweep (read-only scan → queue-only write): after the
    # windows closed, find active facts still carrying the old value's
    # meaning and hand them to adjudication. ``locked`` mirrors this call's
    # own lock state — apply_pending/auto_promote hold the vault lock
    # across promote(), and the queue's file_lock is not reentrant.
    _enqueue_propagation(vault, superseded, locked=locked)
    if claims is not None:
        for claim in viable:
            source_tx.mark_claim(vault, claim, "promoted")
    return promoted


def _ledger_supersedence(vault: Path, applied, today: str) -> list[tuple[str, str, str, str]]:
    """Close superseded windows on the ledger; return the (old, new-id, new,
    doc) tuples the propagation sweep needs. Batch D extraction."""
    superseded: list[tuple[str, str, str, str]] = []
    if not applied.changes:
        return superseded
    conn = get_conn(vault)
    try:
        for change in applied.changes:
            meta = change.meta or {}
            refresh_doc(conn, vault, Path(change.doc))
            if meta.get("kind") != "promotion":
                continue
            for old_bare, new_id, new_fact in meta.get("pairs", []):
                old_id = claim_id_for_text(conn, old_bare)
                if old_id:
                    record_supersedence(
                        conn, old_id, new_id, actor="promoter", decided_at=today
                    )
                superseded.append((old_bare, new_id, new_fact, Path(change.doc).name))
        conn.commit()
    finally:
        conn.close()
    return superseded


def _enqueue_propagation(vault: Path, superseded: list[tuple[str, str, str, str]], *, locked: bool) -> None:
    """Hand the old value's remaining carriers to adjudication (P1-3)."""
    for old_bare, new_id, new_fact, doc_name in superseded:
        for hit in scan_propagation(vault, old_bare, exclude=(new_fact,), old_doc=doc_name):
            append_conflict(
                vault, hit["new"], hit["old"], PROPAGATION_SOURCE,
                target_file=hit["doc"], cross_doc=hit["crossDoc"],
                extra={"疑似旧值复述": new_id}, locked=locked,
            )


def _refresh_index(vault: Path) -> None:
    """Re-index after a canonical write so recall sees the new facts at once.

    Retrieval used to do this itself, bundled with a vector top-up, which put up
    to 64 provider calls inside a single search. Moving it here keeps the cost
    on the write path (11–26 ms measured) instead of on every turn's recall.
    A failure here must never undo a write that already succeeded.
    """
    try:
        update_index(vault, force=True)
    except Exception:  # noqa: BLE001 — the canonical write is already durable
        pass


def archive_sources(vault: Path, sources: set[str], *, locked: bool = False) -> None:
    if not locked:
        with file_lock(vault):
            archive_sources(vault, sources, locked=True)
        return
    done = processed_dir(vault)
    done.mkdir(parents=True, exist_ok=True)
    inbox = canonical_dir(vault) / "Agent提交区"
    for name in sorted(sources):
        candidate = Path(name)
        if candidate.name != name or candidate.suffix.lower() != ".md" or name in NON_SUBMISSION_FILES:
            continue
        src = inbox / candidate.name
        if not src.is_file():
            continue
        target = done / candidate.name
        for suffix in range(2, 1000):
            if not target.exists():
                break
            target = done / f"{candidate.stem}-{suffix}{candidate.suffix}"
        else:
            raise RuntimeError(f"could not allocate an archive path for {candidate.name}")
        shutil.move(str(src), str(target))


def _conflict_sources(vault: Path) -> set[str]:
    """Source names that still have a pending conflict queue entry."""
    names: set[str] = set()
    for entry in read_conflicts(vault):
        raw = str(entry.get("来源", "") or "").strip()
        if not raw:
            continue
        names.add(raw)
        norm = raw.replace("\\", "/")
        if norm.startswith("[[") and norm.endswith("]]"):
            norm = norm[2:-2]
        names.add(Path(norm).name)
    return names


def _source_state(vault: Path, name: str, expected: str) -> str:
    current = source_fingerprint(vault, name)
    if not current:
        return "missing"
    if not expected or current != expected:
        return "changed"
    return "valid"


def _validate_sources(vault: Path, names, fingerprints: dict) -> tuple[set[str], set[str]]:
    valid: set[str] = set()
    stale: set[str] = set()
    for name in names:
        if not name:
            continue
        if _source_state(vault, name, fingerprints.get(name, "")) == "valid":
            valid.add(name)
        else:
            stale.add(name)
    return valid, stale


def _run_claims(
    vault: Path, entries: list[dict], source_names: set[str], fingerprints: dict, held: set[str],
) -> dict:
    """Claim each source, promote its snapshot entries, verify and archive it."""
    states: dict[str, str] = {}
    claims: list[dict] = []
    held = held | {name for state in pending_facts(vault) for name, version in state['sources'].items()
                   if fingerprints.get(name) == version}
    for name in sorted(source_names):
        source_entries = [e for e in entries if source_tx.source_name(e) == name]
        claim = source_tx.claim_source(
            vault, name, str(fingerprints.get(name, "")), source_entries,
        )
        if claim.get("ok"):
            claim['hold_source'] = name in held
            claims.append(claim)
            states[name] = "claimed"
        else:
            states[name] = str(claim.get("state", "changed"))
    try:
        promoted = promote(vault, entries, locked=True, claims=claims)
    except BaseException:
        for claim in claims:
            if claim.get("state") == "claimed":
                source_tx.abort_claim(vault, claim, "changed")
        raise
    archived: list[str] = []
    held_conflict: list[str] = []
    new_version_held: list[str] = []
    archive_failed: list[str] = []
    for claim in claims:
        name = claim["name"]
        if claim.get("state") == "aborted":
            states[name] = str(claim.get("abort_reason", "changed"))
            continue
        if name in held:
            source_tx.restore_claim(vault, claim)
            states[name] = "held-conflict"
            held_conflict.append(name)
            continue
        try:
            result = source_tx.archive_claim(vault, claim)
        except Exception:  # noqa: BLE001 — archive I/O failure: return the source for a retry
            source_tx.restore_claim(vault, claim)
            states[name] = "archive-failed"
            archive_failed.append(name)
            continue
        if result["new_version"]:
            states[name] = "archived-prev"
            new_version_held.append(name)
        else:
            states[name] = "archived"
            archived.append(name)
    return {
        "promoted": promoted, "claims": claims, "states": states,
        "archived": archived, "held_conflict": held_conflict,
        "new_version_held": new_version_held, "archive_failed": archive_failed,
    }


def _validated_snapshot_parts(
    snap: dict,
) -> tuple[list[dict], set[str], dict, set[str]] | None:
    entries, sources, meta = snap["entries"], snap["sources"], snap["meta"]
    if snap.get("parse_errors") or not snap["has_meta"] or meta is None:
        return None
    entry_sources = {str(e.get("来源", "") or "").strip() for e in entries}
    entry_sources.discard("")
    if sources and not entry_sources.issubset(sources):
        return None
    return entries, sources, meta, entry_sources


def _apply_recovery(recovered: list[dict], outcome: dict) -> tuple[bool, set[str]]:
    recovery_failed = any(rec.get("action") == "failed" for rec in recovered)
    fully_recovered: set[str] = set()
    for rec in recovered:
        if rec.get("action") == "archived" and not rec.get("new_version"):
            fully_recovered.add(rec["name"])
            outcome["archived"].append(rec["name"])
        elif rec.get("action") == "archived" and rec.get("new_version"):
            outcome["new_version_held"].append(rec["name"])
    return recovery_failed, fully_recovered


def _apply_snapshot(vault: Path, snap: dict) -> dict:
    """Execute one already-read pending snapshot under the vault lock."""
    outcome = {
        "promoted": 0, "lines": [], "archived": [], "held_conflict": [],
        "stale": [], "changed_held": [], "new_version_held": [], "archive_failed": [],
        "recovered": [], "empty": False, "invalid": False, "zero_changes": False,
        "rejected": False, "ran": False,
    }
    recovered = source_tx.recover_pending(vault)
    outcome["recovered"] = recovered
    recovery_failed, fully_recovered = _apply_recovery(recovered, outcome)
    entries, sources, meta = snap["entries"], snap["sources"], snap["meta"]
    if not snap["exists"] or (not entries and not sources and not snap["has_meta"] and not recovered):
        outcome["empty"] = True
        return outcome
    validated = _validated_snapshot_parts(snap)
    if validated is None:
        outcome["invalid"] = True
        outcome["rejected"] = True
        return outcome
    entries, sources, meta, entry_sources = validated
    fps = meta["fingerprints"]
    all_sources = ((set(sources) | entry_sources) - {""}) - fully_recovered
    valid, stale = _validate_sources(vault, all_sources, fps)
    outcome["stale"] = sorted(stale)
    if all_sources and not valid:
        outcome["rejected"] = True
        return outcome
    if not all_sources:
        outcome["ran"] = outcome["zero_changes"] = not recovery_failed
        outcome["rejected"] = recovery_failed
        return outcome
    valid_names = set(valid)
    valid_entries = [e for e in entries if str(e.get("来源", "") or "").strip() in valid_names]
    held = set(meta.get("conflicted") or ()) | _conflict_sources(vault)
    run = _run_claims(vault, valid_entries, valid_names, fps, held)
    outcome["promoted"] = len(run["promoted"])
    outcome["lines"] = run["promoted"]
    outcome["archived"] += run["archived"]
    outcome["held_conflict"] += run["held_conflict"]
    outcome["new_version_held"] += run["new_version_held"]
    outcome["archive_failed"] += run["archive_failed"]
    changed = {
        name for name, state in run["states"].items()
        if state not in ("archived", "archived-prev", "held-conflict", "archive-failed")
    }
    outcome["changed_held"] = sorted((set(outcome["changed_held"]) | changed) - set(outcome["stale"]))
    processed = bool(
        outcome["promoted"] or outcome["archived"] or outcome["held_conflict"]
        or outcome["new_version_held"] or outcome["archive_failed"]
    )
    outcome["rejected"] = not processed
    outcome["ran"] = processed and not outcome["archive_failed"] and not recovery_failed
    outcome["zero_changes"] = processed and not outcome["promoted"]
    return outcome


def apply_pending(vault: Path, verbose: bool = True) -> int:
    with file_lock(vault):
        # Parse and promote under the same lock so a concurrent apply can never
        # archive a pending-list snapshot that has already been superseded.
        snap = read_pending_snapshot(vault)
        outcome = _apply_snapshot(vault, snap)
    if not outcome["rejected"]:
        _refresh_index(vault)
    if outcome["ran"]:
        # A completed apply counts as today's promotion run for catch-up purposes,
        # no matter which entry point fired it (CLI, OS cron, dsh plugin).
        mark_schedule_run(vault, "promote")
    if verbose:
        print_apply_outcome(outcome)
    return outcome["promoted"]


def accept(vault: Path, name: str) -> dict:
    """Promote ONE submission, and retire only that file.

    The panel's 待确认 queue asks a yes/no question per row, so it needs a yes.
    `apply_pending` cannot be it: it executes the whole pending-list snapshot and
    archives every source that produced it, so a per-row button wired to `--apply`
    would accept the other rows too while looking like it accepted one.

    A submission whose facts conflict with memory is NOT promoted and NOT
    archived: the conflict needs a human ruling first (adjudicate), and moving
    the file into 已处理/ would make "waiting for your ruling" indistinguishable
    from "handled". The conflict entries are still queued, so nothing is lost.

    Returns a result dict rather than raising: every refusal here is a business
    answer the panel has to render (which file, why), not a crash.
    """
    submission = canonical_dir(vault) / SUBMISSION_DIR / name
    if Path(name).name != name or not name.lower().endswith(".md"):
        return {"ok": False, "name": name, "reason": "invalid-name",
                "promoted": 0, "duplicates": 0, "conflicts": 0}
    if name in NON_SUBMISSION_FILES:
        return {"ok": False, "name": name, "reason": "not-a-submission",
                "promoted": 0, "duplicates": 0, "conflicts": 0}
    if not submission.is_file():
        return {"ok": False, "name": name, "reason": "not-found",
                "promoted": 0, "duplicates": 0, "conflicts": 0}

    result = review(vault, verbose=False, only={name})
    if result.get('held_evidence'):
        return {'ok': False, 'name': name, 'reason': 'evidence-pending', 'promoted': 0,
                'duplicates': result['duplicates'], 'conflicts': result['conflicts']}
    if result["conflicts"]:
        return {"ok": False, "name": name, "reason": "conflicts",
                "promoted": 0, "duplicates": result["duplicates"],
                "conflicts": result["conflicts"]}

    expected = result.get("source_fingerprints", {}).get(name, "")
    with file_lock(vault):
        source_tx.recover_pending(vault)
        state = _source_state(vault, name, expected)
        if state == "missing":
            return {"ok": False, "name": name, "reason": "not-found",
                    "promoted": 0, "duplicates": 0, "conflicts": 0}
        if state != "valid":
            return {"ok": False, "name": name, "reason": "changed",
                    "promoted": 0, "duplicates": result["duplicates"], "conflicts": 0}
        run = _run_claims(vault, result["pending"], {name}, result.get("source_fingerprints", {}), set())
        promoted = len(run["promoted"])
        status = run["states"].get(name, "changed")
    if promoted:
        _refresh_index(vault)
    reason = None if status == "archived" else "archive-failed" if status == "archive-failed" else "changed"
    return {"ok": status == "archived", "name": name, "reason": reason,
            "promoted": promoted, "duplicates": result["duplicates"], "conflicts": 0}


def auto_promote_outcome(vault: Path, *, day: str | None = None) -> dict:
    """review + claim/promote/archive in one pass; the structured outcome.

    ``promoted`` lists the promoted lines; ``ran`` is True when the daily
    stamp was written (nothing rejected, no archive failure). The review half
    still refreshes the index and queues conflicts — the zero-write preview is
    ``review(dry_run=True)``.

    An uncommitted journal intent and interrupted claims are recovered BEFORE
    the review: planning against journal residue saw the half-written facts as
    duplicates, planned nothing, and archived the source after the rollback
    removed them; a claim restored only after the review sat out the run.
    """
    with file_lock(vault):
        journal_recovery = journal_mod.recover(vault)
        recovered = source_tx.recover_claims(vault)
    result = review(vault, verbose=False, automatic=True)
    fingerprints = result.get("source_fingerprints", {})
    with file_lock(vault):
        recovered += source_tx.recover_pending(vault)
        fully_recovered = {
            rec["name"] for rec in recovered
            if rec.get("action") == "archived" and not rec.get("new_version")
        }
        source_files = set(result["source_files"]) - fully_recovered
        held = set(result["conflicted_sources"]) | _conflict_sources(vault)
        run = _run_claims(vault, result["pending"], source_files, fingerprints, held)
    update_index(vault, force=True)
    processed = {
        name for name, state in run["states"].items()
        if state in ("archived", "archived-prev", "held-conflict", "archive-failed")
    }
    rejected = bool(source_files) and not processed
    recovery_failed = any(rec.get("action") == "failed" for rec in recovered)
    ran = not rejected and not run["archive_failed"] and not recovery_failed
    if ran:
            mark_schedule_run(vault, "promote", day=day)
    return {
        "promoted": run["promoted"], "duplicates": result["duplicates"],
        "conflicts": result["conflicts"], "cross_conflicts": result["cross_conflicts"],
        "supersessions": result["supersessions"], "adjudicated": result["adjudicated"],
        "sources": sorted(source_files), "source_fingerprints": fingerprints, "recovered": recovered,
        "archived": run["archived"], "held_conflict": sorted(set(run['held_conflict']) & held),
        'held_evidence': sorted(set(run['held_conflict']) - held), 'quarantined': result.get('quarantined', 0),
        "changed": sorted(name for name in source_files if name not in processed),
        "new_version_held": run["new_version_held"], "archive_failed": run["archive_failed"],
        "rejected": rejected, "ran": ran, "journal_recovered": bool(journal_recovery.get("recovered")),
    }


def auto_promote(vault: Path, verbose: bool = True) -> int:
    outcome = auto_promote_outcome(vault)
    print_conflict_warning(outcome)
    if verbose:
        print_auto_outcome(outcome)
    return len(outcome["promoted"])
