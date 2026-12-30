# -*- coding: utf-8 -*-
"""decision_tx — durable progress records for one conflict ruling.

A ruling touches canonical markdown, the claim ledger, the adjudication log,
the audit chain, the conflict queue and the inbox. Without a durable record a
failure between those steps leaves the entry dequeued and the ordinary retry
answers not-found. Each ruling keeps a small JSON progress record under
``情境信息/.govern-state/decisions/``; ``decide`` resumes from its stage so
retries are idempotent and complete the remaining work.
"""
from __future__ import annotations

import json
import hashlib
import re
import stat
from pathlib import Path

from ...domain.conflict import entry_key
from ...domain.policy import ADJUDICATED_FILE
from ...infra.store import audit_rows, get_conn
from ...infra.store.ledger import claim_row, superseding_claims
from ...infra import write_guard
from ...infra.vault import atomic_write, read_maybe, situation_dir
from .oldfact import locate_active_fact
from .queue import read_conflicts, record_adjudication, remove_conflict, settle_linked_fact

STAGES = ("prepared", "written", "logged", "ledger", "audited", "carriers", "dequeued", "archived")
RECORD_ONLY_STAGES = ("prepared", "logged", "dequeued", "archived", "audited")


class DecisionUnreadableError(RuntimeError):
    """A decision record exists but cannot be safely resumed."""


def key_for(entry: dict) -> str:
    return entry_key(entry)


def record_path(vault: Path, key: str) -> Path:
    safe = re.sub(r"[^0-9A-Za-z_.-]", "_", str(key or "unknown"))[:180]
    return situation_dir(vault) / ".govern-state" / "decisions" / f"{safe}.json"


def entry_snapshot(entry: dict) -> str:
    """Stable fingerprint of the queue content a transaction is allowed to remove."""
    ignored = {"format", "heading", "at", "建议", "解释"}
    payload = {
        str(key): value
        for key, value in entry.items()
        if key not in ignored
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def load_decision(vault: Path, key: str) -> dict | None:
    path = record_path(vault, key)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DecisionUnreadableError("decision record cannot be read") from exc
    if path.is_symlink() or not stat.S_ISREG(info.st_mode):
        raise DecisionUnreadableError("decision record is not a regular file")
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as exc:
        raise DecisionUnreadableError("decision record is malformed or unreadable") from exc
    if not isinstance(data, dict):
        raise DecisionUnreadableError("decision record has an invalid shape")
    if data.get("key") != key or not all(data.get(field) for field in ("choice", "kind", "stage")):
        raise DecisionUnreadableError("decision record is incomplete")
    if data["kind"] == "record-only" and not isinstance(data.get("entry"), dict):
        raise DecisionUnreadableError("decision record is incomplete")
    if data['stage'] == 'stale' and data.get('verification'):
        return None
    if data.get('verification') and data['kind'] != 'record-only':
        note = vault / data.get('note_rel', '')
        if note.is_symlink() or not note.resolve().is_relative_to(vault.resolve()):
            raise DecisionUnreadableError('invalid note reference')
    return data


def save_decision(vault: Path, tx: dict) -> None:
    atomic_write(record_path(vault, tx["key"]), json.dumps(tx, ensure_ascii=False, indent=2) + "\n")


def preserve_stale(vault: Path, tx: dict) -> None:
    path = record_path(vault, tx['key'])
    digest = hashlib.sha256(json.dumps(tx, sort_keys=True).encode()).hexdigest()
    atomic_write(path.parent / 'stale' / f'{digest}.json', json.dumps(tx, ensure_ascii=False) + '\n')
    save_decision(vault, {**tx, 'stage': 'stale'})


def remove_decision(vault: Path, key: str, *, strict: bool = False) -> None:
    try:
        record_path(vault, key).unlink(missing_ok=True)
    except OSError:
        if strict:
            raise


def adjudication_logged(
    vault: Path, entry: dict, choice: str, *, transaction_id: str = ""
) -> bool:
    """True when the adjudication log already carries this transaction's ruling."""
    path = situation_dir(vault) / ADJUDICATED_FILE
    expected = f"{choice}｜新：{entry.get('新', '')}｜旧：{entry.get('旧', '')}"
    lines = read_maybe(path).splitlines()
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("-"):
            continue
        verdict = line.partition("｜裁决：")[2]
        if transaction_id:
            marker = f"<!-- decision-tx:{transaction_id} -->"
            if verdict == expected and index + 1 < len(lines) and marker in lines[index + 1]:
                return True
        elif verdict == expected:
            return True
    return False


def audit_logged(vault: Path, choice: str, detail: str) -> bool:
    """Check the transaction-tagged row, including retries after intervening audits."""
    def matches(row: dict) -> bool:
        return (row["agent"] == "adjudicator" and row["action"] == "decide:" + choice
                and row["detail"] == detail)

    latest = audit_rows(vault, limit=1)
    return bool(latest) and (matches(latest[0]) or any(matches(row) for row in audit_rows(vault)))


def resolve_final_successor(vault: Path, entry: dict) -> tuple[str, str, str]:
    """(text, claim-id, refusal-reason) for a propagation entry's final successor.

    Follows the ledger supersedes chain from ``疑似旧值复述`` until an ACTIVE
    claim is found, then verifies that claim's text is still the unique active
    fact in the canonical notes. Missing, branched, retired or inactive chains
    are refused with a reason instead of resurrecting an intermediate value.
    """
    clue_id = str(entry.get("疑似旧值复述") or "").strip()
    if not clue_id:
        return "", "", "replacement-missing"
    conn = get_conn(vault)
    try:
        current = clue_id
        for _ in range(24):
            row = claim_row(conn, current)
            if row is None:
                return "", "", "replacement-missing"
            nxt = superseding_claims(conn, current)
            if len(nxt) > 1:
                return "", "", "replacement-ambiguous"
            if row["status"] == "active":
                if nxt:
                    return "", "", "replacement-ambiguous"
                located = locate_active_fact(vault, row["text"])
                if located["status"] != "unique":
                    return "", "", "replacement-inactive"
                if located["claim_id"] and located["claim_id"] != row["id"]:
                    return "", "", "replacement-mismatch"
                return row["text"], row["id"], ""
            if row["status"] != "superseded":
                return "", "", "replacement-retired"
            if not nxt:
                return "", "", "replacement-retired"
            current = nxt[0][0]
        return "", "", "replacement-cycle"
    finally:
        conn.close()


def _transaction_id(tx: dict) -> str:
    return str(tx.get("transaction_id", "") or "")


def _stage_index(tx: dict) -> int:
    stage = tx.get("stage", "prepared")
    if stage not in STAGES:
        raise DecisionUnreadableError('unknown decision stage')
    return STAGES.index(stage)


def recovery_version(tx: dict) -> str | None:
    stages = RECORD_ONLY_STAGES if tx.get('kind') == 'record-only' else STAGES
    verification = tx.get('verification')
    if tx.get('stage') not in stages or not isinstance(verification, dict) or not verification.get('version'):
        return None
    return str(verification['version'])


def _write_stage(vault: Path, note: Path, choice: str, tx: dict, refused) -> dict | None:
    current = read_maybe(note)
    digest = hashlib.sha256(current.encode("utf-8")).hexdigest()
    if digest == tx["after_sha"]:
        pass
    elif digest == tx["before_sha"]:
        write_guard.check_document(vault, note)
        atomic_write(note, tx["after_text"])
    else:
        remove_decision(vault, tx["key"])
        return refused(choice, "note-changed")
    tx["stage"] = "written"
    save_decision(vault, tx)
    return None


def _dequeue_stage(
    vault: Path, entry: dict, choice: str, key: str, tx: dict, refused, remove_conflict_fn,
) -> dict | None:
    queued = next(
        (pending for pending in read_conflicts(vault) if key_for(pending) == key),
        None,
    )
    if queued is not None:
        snapshot = str(tx.get("entry_snapshot", "") or "")
        if snapshot and entry_snapshot(queued) != snapshot:
            return refused(choice, "conflict-changed")
        settle_linked_fact(vault, tx)
        remove_conflict_fn(vault, queued, locked=True)
    tx["stage"] = "dequeued"
    save_decision(vault, tx)
    return None


def _advance_projection_stages(
    vault: Path,
    entry: dict,
    choice: str,
    why: str,
    note: Path,
    tx: dict,
    idx: int,
    stages: tuple[str, ...],
    hooks: tuple,
) -> int:
    _, ledger_after_replace, enqueue_carriers, record_decision_audit, _, _, _ = hooks
    if tx.get('verification') and idx < stages.index('audited') and not audit_logged(vault, choice, why):
        record_decision_audit(vault, entry, choice, why, operation=tx['key'],
                              event_key=tx.get('audit_id') or tx['after_sha'])
        if not audit_logged(vault, choice, why):
            raise OSError('decision audit was not persisted')
    if idx < stages.index("logged"):
        transaction_id = _transaction_id(tx)
        if not adjudication_logged(vault, entry, choice, transaction_id=transaction_id):
            record_adjudication(
                vault, entry, choice, why=why,
                transaction_id=transaction_id, locked=True,
            )
        tx["stage"] = "logged"
        save_decision(vault, tx)
        idx = stages.index("logged")
    if idx < stages.index("ledger"):
        ledger_after_replace(
            vault, note, str(tx.get("old_claim_id", "")), str(tx.get("fresh_claim_id", "")),
            **({'verification': tx['verification']} if tx.get('verification') else {}),
        )
        tx["stage"] = "ledger"
        save_decision(vault, tx)
        idx = stages.index("ledger")
    if idx < stages.index("audited"):
        if not tx.get('verification'):
            record_decision_audit(vault, entry, choice, why, operation=tx["key"],
                                  event_key=tx.get("audit_id") or tx["after_sha"])
        tx["stage"] = "audited"
        save_decision(vault, tx)
        idx = stages.index("audited")
    if idx < stages.index("carriers"):
        enqueue_carriers(
            vault,
            str(tx.get("carrier_old", "")),
            str(tx.get("replacement", "")),
            str(tx.get("old_claim_id", "")),
            str(tx.get("fresh_claim_id", "")),
            note,
            choice,
        )
        tx["stage"] = "carriers"
        save_decision(vault, tx)
        idx = stages.index("carriers")
    return idx


def execute_tx(
    vault: Path, entry: dict, choice: str, why: str, tx: dict, hooks: tuple,
) -> dict:
    """Run/resume the durable ruling stages in order; every stage is repeatable."""
    key, note = tx["key"], Path(vault) / tx["note_rel"]
    idx, stages = _stage_index(tx), STAGES
    archive_settled_source, _, _, _, refused, relative_path, remove_conflict_fn = hooks
    if tx.get('verification') and idx < stages.index('dequeued'):
        queued = next((row for row in read_conflicts(vault) if key_for(row) == key), None)
        if queued is not None and entry_snapshot(queued) != tx['entry_snapshot']:
            return refused(choice, 'conflict-changed')
        if not note.resolve().is_relative_to(vault.resolve()) or note.is_symlink():
            return refused(choice, 'note-changed')
        if hashlib.sha256(tx['after_text'].encode()).hexdigest() != tx['after_sha']:
            return refused(choice, 'transaction-unreadable')
    if idx < stages.index("written"):
        result = _write_stage(vault, note, choice, tx, refused)
        if result is not None:
            return result
        idx = stages.index("written")
    idx = _advance_projection_stages(vault, entry, choice, why, note, tx, idx, stages, hooks)
    if idx < stages.index("dequeued"):
        result = _dequeue_stage(vault, entry, choice, key, tx, refused, remove_conflict_fn)
        if result is not None:
            return result
        idx = stages.index("dequeued")
    if idx < stages.index("archived"):
        tx["archive_result"] = archive_settled_source(
            vault,
            entry,
            expected_present=tx.get("source_present"),
            expected_sha=tx.get("source_sha"),
            locked=True,
        )
        tx["stage"] = "archived"
        save_decision(vault, tx)
    remove_decision(vault, key)
    return {"ok": True, "reason": None, "choice": choice, "applied": True,
            "target": relative_path(vault, note)}
