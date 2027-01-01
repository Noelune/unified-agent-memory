# -*- coding: utf-8 -*-
"""journal — the write-ahead log for canonical rewrites (batch B).

Every ``infra.vault.apply`` writes one ``intent`` record BEFORE touching any
file and one ``commit`` record AFTER all files are written. If a process dies
in between, the next writer's ``recover()`` rolls back only the writes that
still match the intent. An external edit blocks the entire rollback.

The journal lives OUTSIDE the vault (``~/.unified-memory/journal/<vault-tag>.jsonl``):
the vault syncs through OneDrive and a synced journal would race its own
recovery. The per-vault tag is the same sha256[:16] scheme the index database
uses (infra.store.schema).

Records are one JSON object per line, appended (``open(..., "a")`` + fsync) —
that is why this module is on the architecture test's WRITES_OK list (the B0
comment reserved the seat). Lines:

  {"seq": n, "kind": "intent", "at": ..., "actor": ..., "reason": ...,
   "changes": [{"op", "doc", "before_exists", "before_text", "after_text"}, ...]}
  {"seq": n, "kind": "commit", "at": ..., "intent_seq": n}
  {"seq": n, "kind": "rollback", "at": ..., "intent_seq": n, "restored": n}

Because every writer takes the vault lock before applying, and ``recover``
runs inside that lock, the last line decides: if it is an ``intent``, the
change set it describes was never committed.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from .identity import stable_device

from . import write_guard

# Tests rebind this to a temp dir (the same pattern memory.INDEX_DB uses);
# production default is under the user profile, next to the index databases.
JOURNAL_BASE = Path.home() / ".unified-memory" / "journal"


def _base_dir() -> Path:
    """``JOURNAL_BASE``, unless ``UNIFIED_MEMORY_JOURNAL_DIR`` overrides it.

    The env override exists for the same reason ``UNIFIED_MEMORY_INDEX_DB``
    does: a spawned child re-imports this module and cannot inherit a rebound
    global, so the redirect has to travel through the environment. Without it
    every test that spawns the CLI writes a journal under the developer's real
    ``~/.unified-memory/`` (the vault itself is redirected, the journal was not).
    """
    override = os.environ.get("UNIFIED_MEMORY_JOURNAL_DIR")
    return Path(override) if override else JOURNAL_BASE


def journal_path(vault: Path) -> Path:
    """The per-vault journal file (same vault tag as the index database)."""
    tag = hashlib.sha256(str(Path(vault).resolve()).encode("utf-8")).hexdigest()[:16]
    return _base_dir() / f"{tag}.jsonl"


def _append(record: dict) -> None:
    path = record["_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({k: v for k, v in record.items() if k != "_path"}, ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a torn tail line is the crash we are here to reason about
    return records


def _next_seq(records: list[dict]) -> int:
    return (records[-1]["seq"] + 1) if records else 1


def _read_exact(doc: Path) -> str | None:
    try:
        return doc.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None


def _fingerprint(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    return hashlib.sha256(raw).hexdigest()


def snapshot(changeset) -> dict[Path, str | None]:
    """Capture the pre-write state without collapsing missing files or newlines."""
    return {change.doc: _read_exact(change.doc) for change in changeset.changes}


def write_intent(vault: Path, changeset, *, before: dict[Path, str | None] | None = None,
                 recovery: dict | None = None) -> int:
    """Record the planned changes BEFORE any file is touched. Returns its seq."""
    path = journal_path(vault)
    records = _read(path)
    if records and records[-1].get("kind") == "intent":
        raise RuntimeError(
            f"pending journal intent {records[-1]['seq']} in {path}; recover it before retrying"
        )
    if before is None:
        before = snapshot(changeset)
    record = {
        "seq": _next_seq(records),
        "kind": "intent",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "actor": changeset.actor,
        "reason": changeset.reason,
        "changes": [
            {
                "op": change.op,
                "doc": str(change.doc),
                "before_exists": before[change.doc] is not None,
                "before_text": before[change.doc] or "",
                "after_text": change.after_text,
                "after_sha": _fingerprint(change.after_text.encode("utf-8")),
            }
            for change in changeset.changes
            if change.before_text != change.after_text
        ],
        "_path": path,
    }
    if recovery is not None:
        record['recovery'] = recovery
    _append(record)
    if recovery is not None and pending_intent(vault) != {key: value for key, value in record.items() if key != '_path'}:
        raise OSError('maintenance journal intent not confirmed')
    return record["seq"]


def maintenance_scope(vault: Path) -> str:
    info = vault.stat()
    return hashlib.sha256(f'{vault.resolve()}:{stable_device(info)}:{info.st_ino}'.encode()).hexdigest()


def maintenance_history(vault: Path, operation: str) -> list[dict]:
    records = _read(journal_path(vault))
    history = []
    for position, record in enumerate(records):
        reference = record.get('recovery')
        if not reference or operation not in (reference.get('operation'), reference.get('restores')):
            continue
        outcome = 'pending'
        if position + 1 < len(records):
            following = records[position + 1]
            if following.get('intent_seq') != record['seq'] or following.get('kind') not in ('commit', 'rollback'):
                raise ValueError('inconsistent maintenance journal')
            outcome = following['kind']
        history.append({**record, 'outcome': outcome})
    return history


def write_commit(vault: Path, intent_seq: int) -> None:
    path = journal_path(vault)
    records = _read(path)
    _append({
        "seq": _next_seq(records),
        "kind": "commit",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "intent_seq": intent_seq,
        "_path": path,
    })


def pending_intent(vault: Path) -> dict | None:
    """The last intent record without a commit/rollback after it, if any."""
    path = journal_path(vault)
    records = _read(path)
    if not records or records[-1].get("kind") != "intent":
        return None
    return records[-1]


def _restore(doc: Path, text: str, expected_after: str | None = None) -> None:
    """Atomic, byte-exact restore (same temp + fsync + rename as vault.atomic_write).

    ``newline=""`` matters on Windows: a text-mode write turned every LF of the
    restored note into CRLF, and a crash mid-write could truncate it.
    """
    doc.parent.mkdir(parents=True, exist_ok=True)
    tmp = doc.with_name(f".{doc.name}.rollback.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if expected_after is not None and _fingerprint(doc.read_bytes()) != expected_after:
            raise RuntimeError(f"journal recovery conflict: {doc} changed during rollback")
        os.replace(tmp, doc)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _preflight_recovery(intent: dict) -> tuple[list[tuple[Path, str | None, str]], list[str]]:
    undo: list[tuple[Path, str | None, str]] = []
    conflicts: list[str] = []
    for change in intent["changes"]:
        doc = Path(change["doc"])
        if change.get('op') == 'backup_doc':
            continue
        before = change["before_text"]
        if not change.get("before_exists", bool(before)):
            before = None
        try:
            current = _read_exact(doc)
        except (UnicodeDecodeError, IsADirectoryError):
            conflicts.append(str(doc))
            continue
        if current == before:
            continue
        if ("before_exists" not in change and current is not None
                and current.replace("\r\n", "\n").replace("\r", "\n") == change["before_text"]):
            continue
        if current is not None and current == change.get("after_text"):
            after_sha = change.get("after_sha") or _fingerprint(change["after_text"].encode("utf-8"))
            undo.append((doc, before, after_sha))
        else:
            conflicts.append(str(doc))
    return undo, conflicts


def recover(vault: Path) -> dict:
    """Roll back an uncommitted intent. Call under the vault lock.

    Preflight every path before undoing any write. Legacy intents used an
    empty before_text for absence and read existing notes with universal
    newlines. Only an exact after_text match authorizes a rewrite or unlink.
    """
    intent = pending_intent(vault)
    if intent is None:
        return {"recovered": False, "restored": 0}
    if intent.get('recovery'):
        if intent['recovery'].get('scope') != maintenance_scope(vault):
            raise RuntimeError('journal recovery conflict: vault identity changed')
        for change in intent['changes']:
            doc = Path(change['doc'])
            if (not change.get('before_exists') or change.get('op') != 'rewrite_doc'
                    or not doc.is_relative_to(vault) or '..' in doc.parts
                    or doc.resolve() != vault.resolve() / doc.relative_to(vault)):
                raise RuntimeError('journal recovery conflict: maintenance scope changed')
    undo, conflicts = _preflight_recovery(intent)
    if conflicts:
        raise RuntimeError(
            f"journal recovery conflict: intent {intent['seq']} in {journal_path(vault)} remains pending; "
            f"no files changed. Back up external edits to {', '.join(conflicts)}. "
            "Manually restore each path to its exact recorded before or after state "
            "(including absence for a new file), retry the command, then merge the saved edits."
        )
    for doc, _, _ in undo:
        write_guard.check_document(vault, doc)
    for doc, before, after_sha in undo:
        try:
            if _fingerprint(doc.read_bytes()) != after_sha:
                raise RuntimeError(f"journal recovery conflict: {doc} changed during rollback")
            if before is None:
                doc.unlink()
            else:
                _restore(doc, before, after_sha)
        except FileNotFoundError as exc:
            raise RuntimeError(f"journal recovery conflict: {doc} changed during rollback") from exc
    restored = len(undo)
    path = journal_path(vault)
    records = _read(path)
    _append({
        "seq": _next_seq(records),
        "kind": "rollback",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "intent_seq": intent["seq"],
        "restored": restored,
        "_path": path,
    })
    return {"recovered": True, "restored": restored}
