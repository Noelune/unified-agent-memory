"""Immutable repair snapshots and explicitly confirmed, journal-bound restoration."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

from ...domain.markdown import bare_fact_line, claim_id_of, doc_lines, redact
from ...domain.model import Change, ChangeSet
from ...infra import journal, vault as files, write_guard
from ...infra.store import open_readonly, record_audit, update_index
from ...infra.store.ledger import occurrence_doc, refresh_ledger
from ...infra.store.maintain import StorageError, recover_cleanup
from .recovery_paths import backup_root, check_direct, dormancy_path, is_dormancy_target


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _encode(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'


def _manifest(vault: Path, operation: str, changes: tuple[Change, ...], restores: str | None) -> dict:
    paths = files.NotePaths(vault)
    targets = []
    for change in changes:
        check_direct(vault, change.doc)
        companion = (restores or operation).startswith('forget-') and is_dormancy_target(vault, change.doc)
        if change.op != 'rewrite_doc' or (not companion and paths.resolve(change.doc, indexed=True) is None):
            raise ValueError('target outside maintenance scope')
        targets.append({'target': change.doc.relative_to(vault).as_posix(), 'backup': occurrence_doc(vault, change.doc),
                        'before': _sha(change.before_text), 'after': _sha(change.after_text),
                        'claims': [identity for line in change.before_text.splitlines() if (identity := claim_id_of(line))]})
    if not targets or len({row['backup'] for row in targets}) != len(targets):
        raise ValueError('empty or ambiguous maintenance scope')
    return {'operation': operation, 'restores': restores, 'targets': targets, 'rebuild': ['index', 'ledger'],
            'scope': journal.maintenance_scope(vault)}


def _immutable(path: Path, text: str) -> None:
    if not files.atomic_create(path, text) or path.read_bytes() != text.encode('utf-8'):
        raise OSError('snapshot publication or readback failed')


def _snapshot(vault: Path, operation: str, changes: tuple[Change, ...], restores: str | None,
              *, create: bool) -> dict:
    root = backup_root(vault, operation)
    manifest = _manifest(vault, operation, changes, restores)
    content = _encode(manifest)
    index = root / 'manifest.json'
    check_direct(vault, index)
    if create and root.exists():
        raise FileExistsError('maintenance snapshot already exists')
    for change, row in zip(changes, manifest['targets']):
        path = root / row['backup']
        check_direct(vault, path)
        if create:
            _immutable(path, change.before_text)
        elif path.read_bytes() != change.before_text.encode('utf-8'):
            raise ValueError('snapshot content differs from journal')
    if create:
        _immutable(index, content)
        return _snapshot(vault, operation, changes, restores, create=False)
    if index.read_bytes() != content.encode('utf-8'):
        raise ValueError('snapshot manifest differs from journal')
    return {'operation': operation, 'restores': restores, 'manifest': _sha(content), 'scope': manifest['scope']}


def prepare(vault: Path, operation: str, plan: tuple[Change, ...], restores: str | None = None) -> dict:
    changes = tuple(change for change in plan if change.op == 'rewrite_doc')
    return _snapshot(vault, operation, changes, restores, create=True)


def _checked_changes(vault: Path, record: dict) -> tuple[Change, ...]:
    reference = record['recovery']
    changes = tuple(Change(row['op'], Path(row['doc']), row['before_text'], row['after_text'])
                    for row in record['changes'])
    if _snapshot(vault, reference['operation'], changes, reference['restores'], create=False) != reference:
        raise ValueError('unverified maintenance snapshot')
    return changes


def _current(changes: tuple[Change, ...], *, mixed: bool = False) -> bool:
    for change in changes:
        try:
            data = change.doc.read_bytes()
        except FileNotFoundError:
            return False
        if data != change.after_text.encode('utf-8') and not (mixed and data == change.before_text.encode('utf-8')):
            return False
    return True


def _receipt(vault: Path, record: dict, *, publish: bool = False) -> bool:
    reference = record['recovery']
    location = journal.journal_path(vault).with_suffix('.receipts') / (reference['operation'] + '.json')
    text = _encode({**reference, 'intent': record['seq'], 'status': 'verified'})
    if location.exists():
        if location.is_symlink() or location.read_bytes() != text.encode('utf-8'):
            raise ValueError('invalid recovery receipt')
        return True
    if publish:
        _immutable(location, text)
    return publish


def _inspect(vault: Path, operation: str) -> tuple[dict, dict, tuple[Change, ...]]:
    backup_root(vault, operation)
    history = journal.maintenance_history(vault, operation)
    if not history or history[0]['recovery']['operation'] != operation or history[0]['recovery']['restores']:
        raise ValueError('unknown maintenance operation')
    original = history[0]
    changes = _checked_changes(vault, original)
    result = {'operation': operation, 'targets': [change.doc.relative_to(vault).as_posix() for change in changes]}
    record = next((row for row in reversed(history) if row['outcome'] != 'rollback'), original)
    if record is not original:
        reverse = _checked_changes(vault, record)
        if reverse != _reverse(changes) or original['outcome'] != 'commit':
            raise ValueError('recovery scope differs from original')
        changes = reverse
    if record['outcome'] == 'rollback':
        status = 'rolled-back'
    elif record['outcome'] == 'pending':
        status = 'interrupted' if _current(changes, mixed=True) else 'conflict'
    elif record is not original and _receipt(vault, record):
        status = 'restored'
    elif not _current(changes):
        status = 'conflict'
    else:
        status = 'preview' if record is original else 'pending-recovery'
    return {**result, 'status': status}, record, changes


def _reverse(changes: tuple[Change, ...]) -> tuple[Change, ...]:
    return tuple(Change('rewrite_doc', change.doc, change.after_text, change.before_text) for change in changes)


def _restore(vault: Path, operation: str, changes: tuple[Change, ...]) -> dict:
    reverse = _reverse(changes)
    restore_id = uuid4().hex
    plan = ChangeSet(actor='maintenance', reason='recover', changes=reverse,
                     validate=lambda: _current(changes),
                     prepare_snapshot=lambda: prepare(vault, restore_id, reverse, operation))
    files.apply(vault, plan, take_lock=False)
    record = journal.maintenance_history(vault, operation)[-1]
    if record['outcome'] != 'commit' or record['recovery']['operation'] != restore_id:
        raise OSError('recovery commit not confirmed')
    return record


def _projection_matches(vault: Path, changes: tuple[Change, ...]) -> bool:
    conn = open_readonly(vault)
    if conn is None:
        return False
    try:
        conn.execute('BEGIN')
        for change in changes:
            if is_dormancy_target(vault, change.doc):
                continue
            doc = str(change.doc)
            text = change.after_text
            row = conn.execute('SELECT digest FROM docs WHERE path = ?', (doc,)).fetchone()
            if not row or row[0] != _sha(text):
                return False
            indexed = redact(text)
            source = conn.execute('SELECT content FROM fts WHERE path = ?', (doc,)).fetchall()
            if len(source) != 1 or source[0][0] != indexed:
                return False
            expected = {}
            for status, line, _raw in doc_lines(indexed):
                expected.setdefault(_sha(doc + '\x1f' + line), (line, status))
            actual = {identity: (line, status) for identity, line, status in conn.execute(
                'SELECT id, line, status FROM memories WHERE doc = ?', (doc,))}
            if actual != expected:
                return False
            claims = {(claim_id_of(line.strip()), number, _sha(bare_fact_line(line.strip()))[:16])
                      for number, line in enumerate(text.splitlines(), 1)
                      if line.strip().startswith('-') and claim_id_of(line.strip()) and bare_fact_line(line.strip())}
            rows = conn.execute('SELECT o.claim_id, o.line, o.quote_hash FROM occurrences o '
                                'JOIN claims c ON c.id = o.claim_id WHERE o.doc = ?', (occurrence_doc(vault, change.doc),))
            if claims != {tuple(row) for row in rows}:
                return False
        return True
    finally:
        conn.close()


def verify_targets(vault: Path, changes: tuple[Change, ...]) -> bool:
    return _projection_matches(vault, changes) and _current(changes)


def committed_target(vault: Path, operation: str, path: Path) -> Change:
    """Only a committed, unreversed local demotion can attest a dormant version."""
    if not re.fullmatch(r'forget-[0-9a-f]{32}', operation):
        raise ValueError('unknown dormancy operation')
    history = journal.maintenance_history(vault, operation)
    committed = [record for record in history if record['outcome'] != 'rollback']
    if (len(committed) != 1 or committed[0]['outcome'] != 'commit'
            or committed[0]['recovery']['scope'] != journal.maintenance_scope(vault)
            or committed[0]['actor'] != 'forgetter'):
        raise ValueError('unverified dormancy operation')
    for row in committed[0]['changes']:
        if row['doc'] == str(path):
            return Change('rewrite_doc', path, row['before_text'], row['after_text'])
    raise ValueError('missing dormancy target')


def apply_dormancy(vault: Path, operation: str, changes: tuple[Change, ...], validate) -> None:
    """Called under the vault lock. Only approved companions may start empty."""
    write_guard.check(vault, 'index')
    for change in changes:
        check_direct(vault, change.doc)
        write_guard.check_document(vault, change.doc)
        if not change.before_text and not change.doc.exists() and is_dormancy_target(vault, change.doc):
            _immutable(change.doc, '')
    plan = ChangeSet(actor='forgetter', reason='demote' if any(change.doc.parent == files.forget_dir(vault)
                     for change in changes) else 'review', changes=changes, validate=validate,
                     prepare_snapshot=lambda: prepare(vault, operation, changes))
    files.apply(vault, plan, take_lock=False)
    if any(change.doc.parent == files.canonical_dir(vault) for change in changes):
        update_index(vault)
        refresh_ledger(vault)
        if not verify_targets(vault, changes):
            raise RuntimeError('dormancy projection not verified')


def _finish(vault: Path, record: dict) -> None:
    changes = _checked_changes(vault, record)
    if not _current(changes):
        raise RuntimeError('target changed before projection')
    if not _projection_matches(vault, changes):
        update_index(vault, force=True)
        refresh_ledger(vault)
    if not verify_targets(vault, changes):
        raise RuntimeError('recovery projection not verified')
    reference = record['recovery']
    if not record_audit(vault, 'maintenance', 'recover', 'repair', operation=reference['restores'],
                        object_key=reference['operation'], event_key='restore:' + reference['operation'],
                        outcome='recovered', reason_code='repair_applied'):
        raise OSError('recovery audit not confirmed')
    _receipt(vault, record, publish=True)


def recover(vault: Path, operation: str, *, confirm: bool = False) -> dict:
    files.ensure_vault(vault)
    if operation.startswith('gc-'):
        try:
            return recover_cleanup(vault, operation, confirm=confirm)
        except StorageError as error:
            raise RuntimeError('cleanup recovery unavailable') from error
    result, record, changes = _inspect(vault, operation)
    if not confirm or result['status'] in ('restored', 'conflict', 'rolled-back'):
        return result
    with files.file_lock(vault):
        result, record, changes = _inspect(vault, operation)
        if result['status'] in ('restored', 'conflict', 'rolled-back'):
            return result
        pending = journal.pending_intent(vault)
        if pending and pending['seq'] != record['seq']:
            raise RuntimeError('another transaction is pending')
        write_guard.check(vault, 'index')
        for change in changes:
            write_guard.check_document(vault, change.doc)
        if result['status'] == 'interrupted':
            journal.recover(vault)
            result, record, changes = _inspect(vault, operation)
            if result['status'] != 'preview':
                return result
        if result['status'] == 'preview':
            record = _restore(vault, operation, changes)
        try:
            _finish(vault, record)
        except Exception:
            return {**result, 'status': 'pending-recovery'}
        return {**result, 'status': 'restored', 'restored': len(changes)}
