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
import re
from pathlib import Path

from ...domain.conflict import entry_key
from ...domain.policy import ADJUDICATED_FILE
from ...infra.store import audit_rows, get_conn
from ...infra.store.ledger import claim_row, superseding_claims
from ...infra.vault import atomic_write, read_maybe, situation_dir
from .oldfact import locate_active_fact

STAGES = ("prepared", "written", "logged", "ledger", "audited", "carriers", "dequeued", "archived")
RECORD_ONLY_STAGES = ("prepared", "logged", "dequeued", "archived", "audited")


def key_for(entry: dict) -> str:
    return entry_key(entry)


def record_path(vault: Path, key: str) -> Path:
    safe = re.sub(r"[^0-9A-Za-z_.-]", "_", str(key or "unknown"))[:180]
    return situation_dir(vault) / ".govern-state" / "decisions" / f"{safe}.json"


def load_decision(vault: Path, key: str) -> dict | None:
    path = record_path(vault, key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def save_decision(vault: Path, tx: dict) -> None:
    atomic_write(record_path(vault, tx["key"]), json.dumps(tx, ensure_ascii=False, indent=2) + "\n")


def remove_decision(vault: Path, key: str, *, strict: bool = False) -> None:
    try:
        record_path(vault, key).unlink(missing_ok=True)
    except OSError:
        if strict:
            raise


def adjudication_logged(vault: Path, entry: dict, choice: str) -> bool:
    """True when the adjudication log already carries this exact ruling."""
    path = situation_dir(vault) / ADJUDICATED_FILE
    expected = f"{choice}｜新：{entry.get('新', '')}｜旧：{entry.get('旧', '')}"
    return any(
        line.lstrip().startswith("-") and line.partition("｜裁决：")[2] == expected
        for line in read_maybe(path).splitlines()
    )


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
