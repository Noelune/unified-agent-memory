"""Version-checked, reversible hygiene of the same notes that doctor inspects."""
from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import uuid4

from ...domain.markdown import bare_fact_line, claim_id_of
from ...domain.model import Change, ChangeSet
from ...domain.policy import CANONICAL_DOCS
from ...infra import vault as vault_mod
from ...infra.store import record_audit, update_index
from ...infra.store.audit import execution_batch
from ...infra.store.ledger import occurrence_doc, refresh_ledger
from ...infra.vault import NotePaths, canonical_dir, canonical_path, ensure_vault, indexed_files, read_maybe, situation_dir
from ...infra.conflicts import blocked_facts
from ..govern.review import classify
from . import recovery
from .duplicates import removal_plan


def _direct(vault: Path, path: Path) -> bool:
    return path.is_relative_to(vault) and path.resolve() == vault.resolve() / path.relative_to(vault)


def _plan_note(vault: Path, path: Path, root: Path, disputed: set[str], *, version: str = '',
               templates: bool = False) -> tuple[Change, ...]:
    if not _direct(vault, path):
        return ()
    content = path.read_bytes()
    if version and hashlib.sha256(content).hexdigest() != version:
        return ()
    text = content.decode("utf-8")
    lines = text.splitlines(keepends=True)
    top_level = path.parent == canonical_dir(vault)
    templates = templates and top_level and path.name in CANONICAL_DOCS.values() and path.name != CANONICAL_DOCS['index']
    drops = removal_plan(lines, disputed, templates=templates)
    if not drops:
        return ()
    name = occurrence_doc(vault, path)
    backup = root / name
    if not _direct(vault, backup):
        raise ValueError("unsafe repair backup path")
    kept = "".join(raw for position, raw in enumerate(lines) if position not in drops)
    survivors = sorted({pos for pos in drops.values() if pos is not None})
    meta = {"name": name, "drops": [lines[pos] for pos in drops], 'survivors': len(survivors), 'templates': templates,
            "retained": [claim_id_of(lines[pos]) for pos in survivors if claim_id_of(lines[pos])]}
    return (Change(op="backup_doc", doc=backup, after_text=text),
            Change(op="rewrite_doc", doc=path, before_text=text, after_text=kept, meta=meta))


def _valid(vault: Path, changes: tuple[Change, ...], disputed: set[str]) -> bool:
    if not changes:
        return True
    paths = NotePaths(vault)
    if blocked_facts(vault) != disputed:
        return False
    for change in changes:
        if not _direct(vault, change.doc):
            return False
        if change.op == 'backup_doc':
            continue
        if paths.resolve(change.doc, indexed=True) is None:
            return False
        content = change.doc.read_bytes()
        if content != change.before_text.encode('utf-8'):
            return False
        lines = content.decode('utf-8').splitlines(keepends=True)
        drops = removal_plan(lines, disputed, templates=change.meta['templates'])
        if ''.join(line for pos, line in enumerate(lines) if pos not in drops) != change.after_text:
            return False
    return True


@execution_batch
def repair_duplicates(vault: Path, path: Path, version: str, *, operation: str | None = None,
                      receipt: dict | None = None) -> int:
    """Apply only the confirmed version. Never perform template cleanup on patrol."""
    if not version or NotePaths(vault).resolve(path, indexed=True) is None:
        return 0
    operation = operation or uuid4().hex
    root = recovery.backup_root(vault, operation)
    disputed = blocked_facts(vault)
    changes = _plan_note(vault, path, root, disputed, version=version)
    if not changes:
        return 0
    plan = ChangeSet(actor="maintenance", reason="duplicate-facts", changes=changes,
                     validate=lambda: _valid(vault, changes, disputed),
                     prepare_snapshot=lambda: recovery.prepare(vault, operation, changes))
    applied = vault_mod.apply(vault, plan)
    if not applied.changes:
        return 0
    meta = applied.changes[-1].meta
    removed = len(meta["drops"])
    if receipt is not None:
        receipt.update(operation=operation, changed=removed, retained=meta['survivors'],
                       afterVersion=hashlib.sha256(applied.changes[-1].after_text.encode()).hexdigest())
    confirmed = record_audit(vault, "maintenance", "duplicate-facts", meta["name"],
                 f"{removed} lines removed; retained={','.join(meta['retained'])}; backup={root.name}",
                 operation=operation, object_key=operation,
                 reason_code="deduplicated")
    if not confirmed:
        raise OSError('deduplication receipt unavailable')
    return removed


def plan_repair(vault: Path, *, templates: bool = False) -> ChangeSet:
    """Plan exact duplicates everywhere; only clean templates in the legacy fixed notes."""
    operation = uuid4().hex
    root = recovery.backup_root(vault, operation)
    disputed = blocked_facts(vault)
    changes = tuple(change for path in indexed_files(vault)
                    for change in _plan_note(vault, path, root, disputed, templates=templates))
    return ChangeSet(actor="maintenance", reason="repair", changes=changes,
                     validate=lambda: _valid(vault, changes, disputed),
                     prepare_snapshot=lambda: recovery.prepare(vault, operation, changes))


@execution_batch
def repair_existing(vault: Path, dry_run: bool = False, *, templates: bool = False) -> dict:
    """Conservative canonical hygiene: drop exact duplicate fact lines and
    template placeholder lines. Changed notes are backed up first (reversible).

    This rewrites canonical notes, so it is one of the three write paths — but
    the lock now lives in the ONE executor (infra.vault.apply, batch B), and
    ``core/tests/test_write_lock.py`` keeps that shape honest. The plan/apply
    split also means a dry run is a pure read.
    """
    ensure_vault(vault)
    changeset = plan_repair(vault, templates=templates)
    if dry_run:
        touched = {ch.meta["name"]: ch.meta["drops"] for ch in changeset.changes if ch.op == "rewrite_doc"}
        removed = sum(len(v) for v in touched.values())
        print(f"repair (dry-run): {len(touched)} note(s), {removed} line(s) would be removed")
        for name, drops in touched.items():
            print(f"  {name}: {len(drops)} line(s)")
        return {'dry_run': True, 'status': 'preview', 'planned': removed, 'planned_count': len(touched),
                'changed_count': 0, 'removed_items': 0, 'changed': 0}

    applied = vault_mod.apply(vault, changeset)
    repairs = [ch for ch in applied.changes if ch.op == "rewrite_doc"]
    touched = {ch.meta["name"]: ch.meta["drops"] for ch in repairs}
    removed = sum(len(v) for v in touched.values())
    backup_root = next((situation_dir(vault) / ch.doc.relative_to(situation_dir(vault)).parts[0]
                        for ch in applied.changes if ch.op == "backup_doc"), None)
    print(f"repair: {len(touched)} note(s) changed, {removed} line(s) removed")
    for name, drops in touched.items():
        print(f"  {name}: {len(drops)} line(s)")
    print(f"backup: {backup_root}")
    operation = backup_root.name.removeprefix('_repair_backup_') if backup_root else None
    status = 'unchanged'
    if touched:
        print(f'recovery operation: {operation}')
        status = _verify_repair(vault, operation, repairs)
        print(f'repair verification: {status}')
    return {
        "dry_run": False,
        "changed_count": len(touched),
        "removed_items": removed,
        "backup_root": str(backup_root),
        'operation': operation,
        'status': status, 'planned': removed, 'changed': removed,
        'retained': sum(change.meta['survivors'] for change in repairs),
    }


def _unclassified_plan(vault: Path) -> tuple[tuple[Change, ...], int]:
    path = situation_dir(vault) / '未归类事实.md'
    text = read_maybe(path)
    if not text:
        return (), 0
    kept: list[str] = []
    moved: list[tuple[str, str]] = []
    for line in text.splitlines(keepends=True):
        if line.strip().startswith(('- ', '• ', '* ')):
            fact = bare_fact_line(line) or line.strip()
            doc_id = classify(fact)
            if doc_id == 'other':
                doc_id = 'tools'
            moved.append((line, doc_id))
        else:
            kept.append(line)
    if not moved:
        return (), 0
    changes: list[Change] = []
    by_target: dict[Path, list[str]] = {}
    for line, doc_id in moved:
        by_target.setdefault(canonical_path(vault, doc_id), []).append(line)
    for target, lines in by_target.items():
        before = read_maybe(target)
        existing = set(before.splitlines(keepends=True))
        missing = [line for line in lines if line not in existing]
        if not missing:
            continue
        after = before
        if after and not after.endswith('\n'):
            after += '\n'
        after += ''.join(missing)
        changes.append(Change(op='rewrite_doc', doc=target, before_text=before, after_text=after,
                              meta={'kind': 'review-classification'}))
    after_unclassified = ''.join(kept)
    if after_unclassified != text:
        changes.append(Change(op='rewrite_doc', doc=path, before_text=text, after_text=after_unclassified,
                              meta={'kind': 'review-classification'}))
    return tuple(changes), len(moved)


def plan_reclassify(vault: Path) -> ChangeSet:
    changes, _ = _unclassified_plan(vault)
    return ChangeSet(actor='maintenance', reason='review-classification', changes=changes,
                     replan=lambda: plan_reclassify(vault))


@execution_batch
def reclassify_unclassified(vault: Path) -> int:
    """Move unclassified bullets into their canonical note; unknown goes to tools."""
    changes, moved = _unclassified_plan(vault)
    if not changes or not moved:
        return 0
    vault_mod.apply(vault, ChangeSet(actor='maintenance', reason='review-classification', changes=changes,
                                     replan=lambda: plan_reclassify(vault)))
    return moved


def _verify_repair(vault: Path, operation: str, repairs: list[Change]) -> str:
    try:
        update_index(vault, force=True)
        refresh_ledger(vault)
        if not recovery.verify_targets(vault, tuple(repairs)):
            return 'pending-recovery'
        for change in repairs:
            if not record_audit(vault, 'maintenance', 'repair', change.meta['name'],
                                f"{len(change.meta['drops'])} lines removed", operation=operation,
                                event_key=operation + ':' + change.meta['name'], outcome='verified',
                                reason_code='deduplicated'):
                return 'pending-recovery'
        return 'verified'
    except Exception:
        return 'pending-recovery'
