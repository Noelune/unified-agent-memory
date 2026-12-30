# -*- coding: utf-8 -*-
"""decide — rule on one queued conflict (用新 / 保留旧 / 并存 / 跳过).

`decide` is the single entry point the CLI, the panel and `adjudicate` share;
it edits the canonical note, writes the adjudication log and archives the
source submission once every fact in it has been ruled on. The interactive
`adjudicate` loop is thin by design — the decision logic must not live in a
prompt.

Split out of promoter.py in B5.4.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import time
from functools import partial
from pathlib import Path
from uuid import uuid4

from ...domain import state as domain_state
from ...domain.conflict import entry_key
from ...domain.facts import _comparable, active_fact_lines, append_active_facts, move_to_superseded
from ...domain.markdown import bare_fact_line, fact_lines, redact, write_stamp
from ...domain.policy import ADJUDICATED_FILE, CONFLICT_FILE
from ...infra.lock import file_lock
from ...infra.store import get_conn, record_audit
from ...infra.store.audit import execution_batch
from ...infra.store.ledger import (
    claim_text,
    new_claim_id,
    record_supersedence,
    refresh_doc,
    superseding_claim,
)
from ...infra.vault import atomic_write, canonical_dir, read_maybe, situation_dir
from ..maintain.conflict_scan import PROPAGATION_SOURCE, scan_propagation
from ..maintain.drift_verify import DRIFT_SOURCE
from . import decision_tx, source_tx
from .evidence import still_current
from .oldfact import active_fact_claim, locate_active_fact, locate_reason, normalize_fact, resolve_note_clue
from .promote import _refresh_index, _resolve_target, archive_sources
from .queue import append_conflict, find_conflict, read_conflicts, record_adjudication, remove_conflict, settle_linked_fact
from .review import _adjudicated_facts


# The four decisions, and what each one does to memory. The ORDER matters to
# interactive surfaces; the SET is pinned to the CONFLICT state machine's legal
# events by a consistency test (core/tests/test_state.py).
DECISIONS = ("用新", "保留旧", "并存", "跳过")


# The three that mean something as a RECOMMENDATION. `跳过` is a way to defer a
# row, not a claim about which side is true, so an agent advising it would be
# saying nothing — `advise` refuses it.
ADVISABLE = ("用新", "保留旧", "并存")


# The label a person reads. The panel offers the first three as buttons;
# `跳过` has no button, because a queue you can defer row by row never empties
# — the entry simply stays and comes back on the next read.
DECISION_LABELS = {
    "用新": "取代",
    "保留旧": "保留旧",
    "并存": "共存",
    "跳过": "跳过",
}


def archive_settled_source(
    vault: Path,
    entry: dict,
    *,
    expected_present: bool | None = None,
    expected_sha: str | None = None,
    locked: bool = False,
) -> str:
    """Move a submission out of the inbox once every fact in it has been ruled on.

    `decide` used to leave the source file in ``Agent提交区`` forever. The
    conflict left the queue, so nothing was pending — but the submission stayed,
    `doctor` kept counting it as inbox work, and the panel's queue looked quiet
    while the counts disagreed. Archiving only ever happened inside the
    vault-wide passes (`apply_pending`, `accept`, `auto_promote`), which handle
    a whole file and can therefore archive it without losing anything.

    One ruling is not the whole file: a submission may carry facts nobody has
    decided yet, and archiving it here would drop them silently. So the file is
    archived ONLY when every fact line in it now appears in the adjudication log
    — the removal then loses nothing. Anything else stays exactly where it is,
    and the next ``review --apply`` still picks it up, so the worst case is the
    old behaviour rather than a lost submission.
    """
    source = str(entry.get("来源", "") or "").strip()
    if not source:
        return "missing"
    # `来源` is a bare file name (review() records `src.name`); anything that
    # carries a path is not one of ours and is left alone.
    if Path(source).name != source:
        return "missing"
    src = canonical_dir(vault) / "Agent提交区" / source
    try:
        raw = src.read_bytes()
    except FileNotFoundError:
        return "missing"
    if expected_present is False:
        return "source-changed"
    if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
        return "source-changed"
    if not src.is_file():
        return "missing"
    facts = {
        bare_fact_line(f"- {redact(fact)}")
        for fact in fact_lines(raw.decode("utf-8", errors="replace"))
    }
    facts.discard("")
    if not facts:
        # Nothing parseable to have decided — not ours to clear.
        return "incomplete"
    if not facts <= _adjudicated_facts(vault):
        return "incomplete"
    archive_sources(vault, {source}, locked=locked)
    return "archived"


def _record_decision_audit(vault: Path, entry: dict, choice: str, why: str, *,
                           operation: str, event_key: str) -> None:
    """The audit row both decide branches append (identical shape)."""
    if not record_audit(
        vault, "adjudicator", "decide:" + choice,
        str(entry.get("新", ""))[:120], why[:200],
        operation="decide:" + operation, object_key=operation, event_key="decision:" + event_key,
        outcome="deferred" if choice == "跳过" else "executed",
        reason_code="postponed" if choice == "跳过" else "decision",
    ):
        raise OSError("decision audit was not persisted")


def _refused(choice: str, reason: str) -> dict:
    return {"ok": False, "reason": reason, "choice": choice,
            "applied": False, "target": None}


def _rel(vault: Path, path: Path) -> str:
    return path.relative_to(vault).as_posix() if path.is_relative_to(vault) else str(path)


def _queue_entry_gone(vault: Path, entry: dict) -> bool:
    """A queue-backed entry must still be pending under the lock.

    Entries read through ``read_conflicts`` carry a ``format`` key; a stale
    click (already ruled elsewhere) must come back as the existing
    ``not-found`` instead of applying the same ruling twice. Programmatic
    callers that pass a bare dict (no queue round-trip) keep their old
    contract.
    """
    if "format" not in entry:
        return False
    wanted = entry_key(entry)
    return not any(entry_key(pending) == wanted for pending in read_conflicts(vault))


def _locate_old_note(vault: Path, entry: dict, target: Path) -> tuple[Path | None, str, str]:
    """(old note, old claim id, refusal reason) for a 用新 ruling.

    The old fact must be a unique ACTIVE line in the note the entry points
    at (the 跨文档 clue when present, otherwise the target note). A moved,
    retired or duplicated old fact is refused rather than mis-written.
    """
    located = locate_active_fact(vault, str(entry.get("旧", "")))
    if located["status"] != "unique":
        return None, "", locate_reason(located["status"])
    clue = str(entry.get("跨文档") or "").strip()
    expected = resolve_note_clue(vault, clue) if clue else Path(target).resolve()
    if expected is None or Path(located["path"]).resolve() != Path(expected).resolve():
        return None, "", "old-moved"
    return located["path"], located["claim_id"], ""


def _append_new_fact(
    vault: Path, existing: str, entry: dict, new: str, *, check_all: bool, fresh_id: str,
) -> tuple[str, str]:
    """Append the incoming fact line when it is not already active."""
    if not new:
        return existing, fresh_id
    if check_all:
        exists, existing_id = active_fact_claim(vault, new)
    else:
        prior = active_fact_lines(existing)
        exists = new in prior or normalize_fact(new) in {normalize_fact(p) for p in prior}
        existing_id = ""
    if exists:
        return existing, existing_id
    fresh_id = fresh_id or new_claim_id()
    line = f"- {new}{write_stamp(entry.get('来源', 'inbox'))} ^c-{fresh_id}"
    return append_active_facts(existing, [line]), fresh_id


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source_snapshot(vault: Path, entry: dict) -> tuple[bool, str | None]:
    source = str(entry.get("来源", "") or "").strip()
    if not source or Path(source).name != source:
        return False, None
    path = canonical_dir(vault) / "Agent提交区" / source
    try:
        return True, hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return False, None


def _apply_propagation(vault: Path, entry: dict, target: Path, why: str) -> dict:
    """用新 on a supersede-scan entry: retire the carrier line.

    The carrier lives in 新; the final successor is resolved through the
    ledger chain and verified ACTIVE in the canonical notes, so a retired
    intermediate value can never be resurrected or reuse a retired claim id.
    """
    carrier = str(entry.get("新", "")).strip()
    located = locate_active_fact(vault, carrier)
    if located["status"] != "unique":
        return _refused("用新", locate_reason(located["status"]))
    note = Path(located["path"])
    if note.resolve() != Path(target).resolve():
        return _refused("用新", "old-moved")
    carrier_claim = located["claim_id"]
    replacement, final_id, reason = decision_tx.resolve_final_successor(vault, entry)
    if reason:
        return _refused("用新", reason)
    before = read_maybe(note)
    existing = move_to_superseded(
        before, lambda ln: _comparable(ln) == normalize_fact(carrier))
    existing, fresh_claim_id = _append_new_fact(
        vault, existing, entry, replacement, check_all=True, fresh_id=final_id)
    source_present, source_sha = _source_snapshot(vault, entry)
    tx = {
        "version": 1, "key": decision_tx.key_for(entry), "choice": "用新", "why": why,
        "kind": "propagation", "note_rel": _rel(vault, note),
        "before_sha": _sha256(before), "after_sha": _sha256(existing),
        "after_text": existing, "old_claim_id": carrier_claim,
        "fresh_claim_id": fresh_claim_id or final_id,
        "carrier_old": normalize_fact(carrier), "replacement": replacement,
        "transaction_id": decision_tx.key_for(entry),
        "entry_snapshot": decision_tx.entry_snapshot(entry),
        "source_present": source_present, "source_sha": source_sha,
        "stage": "prepared", "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    decision_tx.save_decision(vault, tx)
    return _execute_tx(vault, entry, "用新", why, tx)


def _apply_normal(vault: Path, entry: dict, choice: str, why: str, target: Path,
                  verification: dict | None = None) -> dict:
    raw_old = str(entry.get("旧", "")).strip()
    old = _comparable(raw_old) if raw_old else ""
    new = entry.get("新", "").strip()
    source = str(entry.get("来源", "")).strip()
    retire_old = choice == "用新" and bool(old) and source != DRIFT_SOURCE
    note, old_claim_id = target, ""
    if retire_old:
        note, old_claim_id, reason = _locate_old_note(vault, entry, target)
        if reason:
            return _refused(choice, reason)
    before = read_maybe(note)
    existing = before
    if retire_old:
        if verification and not old_claim_id:
            old_claim_id = new_claim_id()
        existing = move_to_superseded(existing, lambda ln: _comparable(ln) == old,
                                      claim_id=old_claim_id if verification else '')
    existing, fresh_claim_id = _append_new_fact(
        vault, existing, entry, new, check_all=retire_old, fresh_id="")
    source_present, source_sha = _source_snapshot(vault, entry)
    tx = {
        "version": 1, "key": decision_tx.key_for(entry), "choice": choice, "why": why,
        "kind": "replace", "note_rel": _rel(vault, note),
        "before_sha": _sha256(before), "after_sha": _sha256(existing),
        "after_text": existing, "old_claim_id": old_claim_id,
        "fresh_claim_id": fresh_claim_id, "carrier_old": old, "replacement": new,
        "transaction_id": decision_tx.key_for(entry),
        "entry_snapshot": decision_tx.entry_snapshot(entry),
        "source_present": source_present, "source_sha": source_sha,
        "stage": "prepared", "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _prepare(vault, tx, entry, verification)
    _confirm_verification(vault, tx)
    return _execute_tx(vault, entry, choice, why, tx)


def _prepare(vault: Path, tx: dict, entry: dict, verification: dict | None) -> None:
    tx.setdefault("audit_id", uuid4().hex)
    if verification:
        tx.update(verification=verification, entry=entry)
    decision_tx.save_decision(vault, tx)
    if verification and not still_current(vault, tx, dt.date.fromisoformat(verification['day'])):
        decision_tx.preserve_stale(vault, tx)
        raise RuntimeError('conflict evidence changed before commit')


def _confirm_verification(vault: Path, tx: dict) -> None:
    if not tx.get('verification') or tx['stage'] != 'prepared':
        return
    key = tx['key']
    if not record_audit(vault, 'adjudicator', 'evidence:verified', key, '裁决依据已复核',
                        operation='decide:' + key, object_key=key, event_key='verify:' + (tx.get('audit_id') or tx['verification']['version']),
                        outcome='verified', reason_code='decision'):
        raise OSError('verification audit was not persisted')


def _ledger_after_replace(vault: Path, target: Path, old_claim_id: str, fresh_claim_id: str,
                          verification: dict | None = None) -> None:
    """The ledger projection follows the write (batch D extraction): the new
    claim's row and — when a window closed — the supersedes link + event."""
    conn = get_conn(vault)
    try:
        refresh_doc(conn, vault, target)
        if old_claim_id or fresh_claim_id:
            record_supersedence(
                conn, old_claim_id, fresh_claim_id,
                actor="adjudicator",
                decided_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                effective_from=verification['new_from'] if verification else None,
                prior_from=verification['old_from'] if verification else None,
            )
        conn.commit()
    finally:
        conn.close()


def _enqueue_carriers(
    vault: Path,
    old: str,
    new: str,
    old_claim_id: str,
    fresh_claim_id: str,
    target: Path,
    choice: str,
) -> None:
    """Queue the old value's remaining carriers after a 用新 ruling (P1-3)."""
    if choice != "用新" or not old:
        return
    for hit in scan_propagation(vault, old, exclude=(new,), old_doc=target.name):
        append_conflict(
            vault, hit["new"], hit["old"], PROPAGATION_SOURCE,
            target_file=hit["doc"], cross_doc=hit["crossDoc"],
            extra={"疑似旧值复述": old_claim_id or fresh_claim_id}, locked=True,
        )


_execute_tx = partial(
    decision_tx.execute_tx,
    hooks=(
        lambda *args, **kwargs: archive_settled_source(*args, **kwargs),
        lambda *args, **kwargs: _ledger_after_replace(*args, **kwargs),
        lambda *args, **kwargs: _enqueue_carriers(*args, **kwargs),
        lambda *args, **kwargs: _record_decision_audit(*args, **kwargs),
        lambda *args, **kwargs: _refused(*args, **kwargs),
        lambda *args, **kwargs: _rel(*args, **kwargs),
        lambda *args, **kwargs: remove_conflict(*args, **kwargs),
    ),
)


def _record_only(vault: Path, entry: dict, choice: str, why: str,
                 verification: dict | None = None) -> dict:
    """Prepare a ``保留旧`` / ``跳过`` ruling while the vault lock is held."""
    source_present, source_sha = _source_snapshot(vault, entry)
    tx = {
        "version": 1, "kind": "record-only", "key": decision_tx.key_for(entry),
        "choice": choice, "why": why, "stage": "prepared", "audit_id": uuid4().hex,
        "transaction_id": decision_tx.key_for(entry),
        "entry_snapshot": decision_tx.entry_snapshot(entry),
        "source_present": source_present, "source_sha": source_sha,
        "entry": {field: entry.get(field, "") for field in ("新", "旧", "来源")},
    }
    _prepare(vault, tx, entry, verification)
    return _execute_record_only(vault, tx)


def _execute_record_only(vault: Path, tx: dict) -> dict:
    """Resume from durable inputs even when the original queue block is gone."""
    key, entry, choice, why = tx["key"], tx["entry"], tx["choice"], tx["why"]
    stages = decision_tx.RECORD_ONLY_STAGES
    start = tx["stage"]
    _confirm_verification(vault, tx)
    marker = f" [decision:{tx['audit_id']}]"
    detail = why[:200 - len(marker)] + marker
    snapshot = str(tx.get("entry_snapshot", "") or "")
    if snapshot:
        queued = find_conflict(vault, key)
        if queued is not None and decision_tx.entry_snapshot(queued) != snapshot:
            return _refused(choice, "conflict-changed")
    if tx.get('verification') and not decision_tx.audit_logged(vault, choice, detail):
        _record_decision_audit(vault, entry, choice, detail, operation=key, event_key=tx['audit_id'])
        if not decision_tx.audit_logged(vault, choice, detail):
            raise OSError('decision audit was not persisted')
    for stage in stages[stages.index(start) + 1:]:
        if stage == "logged":
            transaction_id = str(tx.get("transaction_id", "") or "")
            if not decision_tx.adjudication_logged(
                vault, entry, choice, transaction_id=transaction_id,
            ):
                record_adjudication(
                    vault, entry, choice, why=why,
                    transaction_id=transaction_id, locked=True,
                )
        elif stage == "dequeued":
            queued = find_conflict(vault, key)
            if queued is not None:
                if snapshot and decision_tx.entry_snapshot(queued) != snapshot:
                    return _refused(choice, "conflict-changed")
                settle_linked_fact(vault, tx)
                remove_conflict(vault, queued, locked=True)
        elif stage == "archived":
            tx["archive_result"] = archive_settled_source(
                vault,
                entry,
                expected_present=tx.get("source_present"),
                expected_sha=tx.get("source_sha"),
                locked=True,
            )
        elif stage == "audited":
            if not decision_tx.audit_logged(vault, choice, detail):
                _record_decision_audit(vault, entry, choice, detail, operation=key, event_key=tx['audit_id'])
                if not decision_tx.audit_logged(vault, choice, detail):
                    raise OSError("decision audit was not persisted")
        tx["stage"] = stage
        decision_tx.save_decision(vault, tx)
    decision_tx.remove_decision(vault, key, strict=True)
    return {"ok": True, "reason": None, "choice": choice, "applied": False,
            "target": None}


def decide(vault: Path, entry: dict | str, choice: str, why: str = "") -> dict:
    """Resolve one pending conflict by entry or stable queue key."""
    try:
        # The CONFLICT state machine owns this validation: "open" accepts
        # exactly the four rulings, anything else is an illegal transition.
        domain_state.transition("conflict", "open", choice)
    except ValueError:
        return {"ok": False, "reason": "unknown-choice", "choice": choice,
                "applied": False, "target": None}

    with file_lock(vault):
        try:
            recovered = source_tx.recover_pending(vault)
        except Exception:  # noqa: BLE001 — unresolved recovery must keep the queue intact
            return _refused(choice, "recovery-failed")
        if any(record.get("action") == "failed" for record in recovered):
            return _refused(choice, "recovery-failed")
        result = decide_locked(vault, entry, choice, why)
    if result.get("applied"):
        _refresh_index(vault)
    return result


@execution_batch
def decide_locked(vault: Path, entry: dict | str, choice: str, why: str,
                  verification: dict | None = None) -> dict:
    """Execute after recovery, with the vault lock held through verification and commit."""
    key = entry.strip() if isinstance(entry, str) else decision_tx.key_for(entry)
    try:
        pending = decision_tx.load_decision(vault, key)
    except decision_tx.DecisionUnreadableError:
        return _refused(choice, 'transaction-unreadable')
    if pending is not None:
        if pending.get('choice') != choice or pending.get('verification') != verification:
            return _refused(choice, 'in-progress')
        if pending.get('kind') == 'record-only':
            return _execute_record_only(vault, pending)
    if isinstance(entry, str):
        entry = find_conflict(vault, key)
        if entry is None:
            return _refused(choice, 'not-found')
    elif pending is None and _queue_entry_gone(vault, entry):
        return _refused(choice, 'not-found')
    if pending is not None:
        _confirm_verification(vault, pending)
        return _execute_tx(vault, entry, choice, why, pending)
    if choice in ('用新', '并存'):
        target = _resolve_target(vault, entry)
        if choice == '用新' and str(entry.get('来源', '')).strip() == PROPAGATION_SOURCE:
            return _apply_propagation(vault, entry, target, why)
        return _apply_normal(vault, entry, choice, why, target, verification)
    return _record_only(vault, entry, choice, why, verification)


def adjudicate(vault: Path) -> None:
    conflicts = read_conflicts(vault)
    if not conflicts:
        print("no pending conflicts — nothing to adjudicate")
        return
    # Oldest first: a long queue must not bury the conflict that has waited
    # longest. The timestamp is a plain sortable "YYYY-MM-DD HH:MM" string.
    conflicts.sort(key=lambda entry: str(entry.get("at", "")))
    print(f"{len(conflicts)} conflict(s) in {CONFLICT_FILE}:")
    for i, entry in enumerate(conflicts, 1):
        print(f"\n--- conflict {i} ---")
        print(f"  new: {entry.get('新', '')}")
        print(f"  old: {entry.get('旧', '')}")
        print(f"  src: {entry.get('来源', '')}")
        if entry.get("目标"):
            print(f"  doc: {entry.get('目标')}")
        choice = input("decision [用新/保留旧/并存/跳过] (default 跳过): ").strip() or "跳过"
        result = decide(vault, entry, choice)
        if result["ok"]:
            continue
        if result["reason"] == "unknown-choice":
            print(f"  unknown choice {choice!r} — treated as 跳过")
            decide(vault, entry, "跳过")
        else:
            print(f"  cannot apply {choice!r}: {result['reason']} — entry kept for re-review")
    print("\nadjudication recorded in " + str(situation_dir(vault) / ADJUDICATED_FILE))
