# -*- coding: utf-8 -*-
"""source_tx — claim a submission's exact bytes before promoting or archiving.

The vault lock only fences writers that take it; editors and sync clients do
not. Re-reading the inbox path before a write therefore still leaves a race.
The protocol here moves the reviewed source out of the inbox with one atomic
rename into a private claim directory, verifies the moved bytes against the
fingerprint recorded at review time, and only then lets the caller promote or
archive that claimed copy. A concurrently written newer version lands on the
inbox path (or fails the post-move verification) and is preserved for review.

Each claim has a JSON progress record under ``情境信息/.govern-state/records``
so an interrupted archive can be recovered on the next apply/accept run.
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path

from ...domain.policy import NON_SUBMISSION_FILES, SUBMISSION_DIR
from ...infra import journal as journal_mod
from ...infra.vault import atomic_write, canonical_dir, processed_dir, situation_dir
from .oldfact import active_fact_claim
from .snapshot import fingerprint_bytes, source_fingerprint

STATE_DIRNAME = ".govern-state"


def source_name(entry: dict) -> str:
    return str(entry.get("来源") or entry.get("source") or "").strip()


def inbox_path(vault: Path, name: str) -> Path:
    return canonical_dir(vault) / SUBMISSION_DIR / name


def _state_dir(vault: Path) -> Path:
    return situation_dir(vault) / STATE_DIRNAME


def _rel(vault: Path, path: Path) -> str:
    return path.resolve().relative_to(Path(vault).resolve()).as_posix()


def _cleanup_claim_dir(path: Path) -> None:
    parent = path.parent
    try:
        parent.rmdir()
    except OSError:
        pass


def _move_abandoned(vault: Path, path: Path, txn: str, name: str) -> Path:
    dest = _state_dir(vault) / "abandoned" / txn / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest = dest.with_name(dest.stem + "-" + uuid.uuid4().hex[:6] + dest.suffix)
    os.replace(str(path), str(dest))
    return dest


def _record_path(vault: Path, txn: str) -> Path:
    return _state_dir(vault) / "records" / f"{txn}.json"


def _local_path(vault: Path, path: Path) -> bool:
    return path.resolve() == vault.resolve() / path.relative_to(vault)


def mark_claim(vault: Path, claim: dict, status: str) -> None:
    """Persist the claim's current progress stage."""
    claim["status"] = status
    record = {
        "version": 1,
        "id": claim["id"],
        "name": claim["name"],
        "fingerprint": claim["fingerprint"],
        "claim_rel": claim["claim_rel"],
        "status": status,
        "created_at": claim.get("created_at", ""),
        "entries": claim.get("entries", []),
        'hold_source': bool(claim.get('hold_source')),
    }
    atomic_write(Path(claim["record_path"]), json.dumps(record, ensure_ascii=False, indent=2) + "\n")


def _remove_record(claim: dict) -> bool:
    try:
        Path(claim["record_path"]).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def claim_source(vault: Path, name: str, expected_fp: str, entries: list[dict] | None = None) -> dict:
    """Atomically take over a submission whose bytes match ``expected_fp``.

    On success the inbox path is gone and the claim owns the verified bytes.
    Returns ``{"ok": False, "state": ...}`` for missing/changed/invalid input,
    restoring or abandoning the moved file so no content is lost.
    """
    if (
        not name or Path(name).name != name or name in NON_SUBMISSION_FILES
        or not name.lower().endswith(".md") or not expected_fp
    ):
        return {"ok": False, "state": "invalid"}
    src = inbox_path(vault, name)
    if not _local_path(vault, src) or not src.is_file():
        return {"ok": False, "state": "missing"}
    txn = time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]
    claim_path = _state_dir(vault) / "claims" / txn / name
    record_path = _record_path(vault, txn)
    if not _local_path(vault, claim_path) or not _local_path(vault, record_path):
        return {"ok": False, "state": "invalid"}
    claim_path.parent.mkdir(parents=True, exist_ok=False)
    claim = {
        "ok": True, "state": "claimed", "id": txn, "name": name, "fingerprint": expected_fp,
        "claim_path": claim_path, "claim_rel": _rel(vault, claim_path), "record_path": record_path,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "entries": list(entries or []),
    }
    mark_claim(vault, claim, 'preparing')
    try:
        os.replace(str(src), str(claim_path))
    except OSError as exc:
        if not claim_path.exists():
            _remove_record(claim)
            _cleanup_claim_dir(claim_path)
        return {"ok": False, "state": "missing" if isinstance(exc, FileNotFoundError) else "changed"}
    try:
        actual = fingerprint_bytes(claim_path.read_bytes())
    except OSError:
        actual = ""
    if actual != expected_fp:
        abort_claim(vault, claim, 'changed')
        return {"ok": False, "state": "changed"}
    mark_claim(vault, claim, "claimed")
    return claim


def claim_viable(vault: Path, claim: dict) -> tuple[bool, str]:
    """Pre-write check: claimed bytes still match AND no newer inbox file."""
    path = Path(claim["claim_path"])
    if not path.is_file():
        return False, "missing"
    try:
        actual = fingerprint_bytes(path.read_bytes())
    except OSError:
        return False, "missing"
    if actual != claim["fingerprint"]:
        return False, "changed"
    if inbox_path(vault, claim["name"]).exists():
        return False, "new-version"
    return True, "ok"


def abort_claim(vault: Path, claim: dict, reason: str) -> None:
    """Give up a claim before canonical work: preserve whichever file is newest."""
    path = Path(claim["claim_path"])
    src = inbox_path(vault, claim["name"])
    if path.exists():
        try:
            if src.exists():
                _move_abandoned(vault, path, claim["id"], claim["name"])
            else:
                os.replace(str(path), str(src))
        except OSError:
            pass
    if not path.exists():
        _cleanup_claim_dir(path)
        _remove_record(claim)
    claim["state"] = "aborted"
    claim["abort_reason"] = reason if reason in ("missing", "changed", "new-version") else "changed"


def restore_claim(vault: Path, claim: dict) -> bool:
    """Return a claimed submission to the inbox (used for held conflicts)."""
    path = Path(claim["claim_path"])
    src = inbox_path(vault, claim["name"])
    new_version = src.exists()
    if path.exists():
        if new_version:
            _move_abandoned(vault, path, claim["id"], claim["name"])
        else:
            os.replace(str(path), str(src))
    elif not new_version:
        raise OSError(f"claimed source missing: {claim['name']}")
    _cleanup_claim_dir(path)
    if not _remove_record(claim):
        raise OSError(f"recovery record could not be removed: {claim['name']}")
    claim["state"] = "restored"
    return new_version


def _archive_destination(vault: Path, name: str) -> Path:
    done = processed_dir(vault)
    done.mkdir(parents=True, exist_ok=True)
    candidate = Path(name)
    target = done / candidate.name
    for suffix in range(2, 1000):
        if not target.exists():
            return target
        target = done / f"{candidate.stem}-{suffix}{candidate.suffix}"
    raise RuntimeError(f"could not allocate an archive path for {name}")


def archive_claim(vault: Path, claim: dict) -> dict:
    """Move the claimed bytes into 已处理/ and verify the destination hash."""
    path = Path(claim["claim_path"])
    if not path.is_file():
        raise OSError(f"claimed source missing: {claim['name']}")
    actual = fingerprint_bytes(path.read_bytes())
    if actual != claim["fingerprint"]:
        raise OSError(f"claimed source changed before archive: {claim['name']}")
    new_version = inbox_path(vault, claim["name"]).exists()
    target = _archive_destination(vault, claim["name"])
    shutil.move(str(path), str(target))
    new_version = new_version or inbox_path(vault, claim["name"]).exists()
    if not target.is_file() or fingerprint_bytes(target.read_bytes()) != claim["fingerprint"]:
        raise OSError(f"archive verification failed: {claim['name']}")
    _cleanup_claim_dir(path)
    _remove_record(claim)
    claim["state"] = "archived"
    claim["destination"] = str(target)
    claim["new_version"] = new_version
    return {"destination": target, "new_version": new_version}


def _entries_all_active(vault: Path, entries: list[dict]) -> str:
    """'none' | 'all' | 'some' — how many recorded facts are active now."""
    facts = [str(e.get("fact") or e.get("内容") or "").strip() for e in entries]
    facts = [f for f in facts if f]
    if not facts:
        return "none"
    active = sum(1 for fact in facts if active_fact_claim(vault, fact)[0])
    if active == 0:
        return "none"
    return "all" if active == len(facts) else "some"


def recover_pending(vault: Path) -> list[dict]:
    """Recover claims/records left by an interrupted apply (call under lock)."""
    journal_mod.recover(vault)
    return recover_claims(vault)


def _read_claim(vault: Path, record_path: Path) -> tuple[dict, dict]:
    if not _local_path(vault, record_path):
        raise ValueError('invalid recovery record')
    rec = json.loads(record_path.read_text(encoding="utf-8"))
    claim_rel = rec["claim_rel"]
    name = rec['name']
    path = _state_dir(vault) / 'claims' / record_path.stem / name
    if (rec['id'] != record_path.stem or not name or Path(name).name != name
            or name in NON_SUBMISSION_FILES or not name.lower().endswith('.md')
            or claim_rel != path.relative_to(vault).as_posix() or not _local_path(vault, path)
            or not _local_path(vault, inbox_path(vault, name))):
        raise ValueError('claim does not belong to this vault and transaction')
    claim = {
        "id": rec["id"],
        "name": rec["name"],
        "fingerprint": rec["fingerprint"],
        "claim_path": path,
        "claim_rel": claim_rel,
        "record_path": str(record_path),
        "entries": rec.get("entries", []),
        "created_at": rec.get("created_at", ""),
    }
    return rec, claim


def recover_claims(vault: Path) -> list[dict]:
    """Process claims only after journal recovery succeeded under the same lock."""
    records_dir = _state_dir(vault) / "records"
    if not _local_path(vault, records_dir):
        raise ValueError('invalid recovery directory')
    if not records_dir.is_dir():
        return []
    recovered: list[dict] = []
    for record_path in sorted(records_dir.glob("*.json")):
        try:
            rec, claim = _read_claim(vault, record_path)
            status = rec.get("status")
            if status in ("claimed", "preparing") or rec.get('hold_source'):
                restore_claim(vault, claim)
                recovered.append({"name": claim["name"], "action": "restored"})
            elif status == "promoting":
                state = _entries_all_active(vault, claim.get("entries", []))
                if state == "none":
                    restore_claim(vault, claim)
                    recovered.append({"name": claim["name"], "action": "restored"})
                elif state == "all":
                    mark_claim(vault, claim, "promoted")
                    result = archive_claim(vault, claim)
                    recovered.append({"name": claim["name"], "action": "archived",
                                      "destination": str(result["destination"]),
                                      "new_version": result["new_version"]})
                else:
                    mark_claim(vault, claim, "partial")
                    recovered.append({"name": claim["name"], "action": "partial"})
            elif status in ("promoted", "archive_failed"):
                try:
                    result = archive_claim(vault, claim)
                    recovered.append({"name": claim["name"], "action": "archived",
                                      "destination": str(result["destination"]),
                                      "new_version": result["new_version"]})
                except Exception as exc:  # noqa: BLE001 — keep the record for the next retry
                    mark_claim(vault, claim, "archive_failed")
                    recovered.append({"name": claim["name"], "action": "failed", "detail": str(exc)})
            else:
                recovered.append({"name": claim["name"], "action": str(status or "skipped")})
        except Exception as exc:  # noqa: BLE001 — one corrupt record must not block apply
            recovered.append({"name": record_path.stem, "action": "failed", "detail": str(exc)})
    return recovered

