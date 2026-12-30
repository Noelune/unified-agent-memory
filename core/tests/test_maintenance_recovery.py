"""Local, byte-exact maintenance recovery under interruption and conflicting edits."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import memory
from unified_memory.app.govern import forget
from unified_memory.app.maintain import commands, health, recovery, repair
from unified_memory.infra import journal, vault as files
from unified_memory.infra.store import audit_rows, get_conn, index_db_for, update_index
from unified_memory.infra.store.ledger import refresh_ledger
from unified_memory.infra.store import maintain


class MaintenanceRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        for path in files.indexed_files(self.vault):
            path.write_bytes(b'# Notes\n')
        self.first = files.canonical_path(self.vault, 'prefs')
        self.second = files.canonical_path(self.vault, 'env')
        self.first.write_bytes(b'- violet marker\r\n- violet marker ^c-1111111111111111\r\n')
        self.second.write_bytes(b'- gold marker\n- gold marker\n')
        self.original = self.contents()
        update_index(self.vault)
        refresh_ledger(self.vault)

    def contents(self):
        return {path: path.read_bytes() for path in (self.first, self.second)}

    def snapshots(self):
        return sorted(files.situation_dir(self.vault).glob('_repair_backup_*'))

    def inventory(self):
        paths = [path for path in self.vault.rglob('*') if path.is_file()]
        paths.extend([journal.journal_path(self.vault), index_db_for(self.vault)])
        return {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in paths if path.is_file()}

    def repair(self):
        with redirect_stdout(io.StringIO()):
            result = repair.repair_existing(self.vault)
        self.assertEqual(result['changed_count'], 2)
        return result['operation']

    def cli(self, operation, *options):
        with patch.object(commands, 'resolve_vault', return_value=self.vault), redirect_stdout(io.StringIO()) as output:
            memory.main(['recover', '--operation', operation, '--json', *options])
        return json.loads(output.getvalue())['data']

    def test_no_snapshot_no_write_even_when_second_backup_fails(self):
        publish = files.atomic_create
        published = []

        def interrupted(path, text):
            if published:
                raise OSError('snapshot interrupted')
            published.append(path)
            return publish(path, text)

        with patch.object(files, 'atomic_create', side_effect=interrupted), self.assertRaises(OSError):
            self.repair()
        self.assertTrue(published[0].is_file())
        self.assertEqual(self.contents(), self.original)
        self.assertIsNone(journal.pending_intent(self.vault))

    def test_before_and_after_snapshot_interruptions_preserve_every_target(self):
        with patch.object(recovery, 'prepare', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.repair()
        self.assertEqual(self.snapshots(), [])
        with patch.object(files, '_journal_write_intent', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.repair()
        root, = self.snapshots()
        self.assertTrue((root / 'manifest.json').is_file())
        self.assertEqual(self.contents(), self.original)
        for path, data in self.original.items():
            self.assertEqual((root / path.name).read_bytes(), data)

    def test_bad_readback_never_reaches_intent(self):
        publish = files.atomic_create

        def corrupt(path, text):
            return publish(path, 'incomplete' if path.name == 'manifest.json' else text)

        with patch.object(files, 'atomic_create', side_effect=corrupt), self.assertRaises(OSError):
            self.repair()
        self.assertIsNone(journal.pending_intent(self.vault))
        self.assertEqual(self.contents(), self.original)

    def test_first_write_interruption_replays_only_uncommitted_documents(self):
        write = files.atomic_write

        def crash(path, text, **options):
            write(path, text, **options)
            raise KeyboardInterrupt

        with patch.object(files, 'atomic_write', side_effect=crash), self.assertRaises(KeyboardInterrupt):
            self.repair()
        intent = journal.pending_intent(self.vault)
        self.assertEqual(len(intent['changes']), 2)
        self.assertEqual(sum(data != self.original[path] for path, data in self.contents().items()), 1)
        operation = intent['recovery']['operation']
        self.assertEqual(recovery.recover(self.vault, operation)['status'], 'interrupted')
        self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'rolled-back')
        self.assertEqual(self.contents(), self.original)
        root, = self.snapshots()
        self.assertEqual(len(list(root.glob('*.md'))), 2)
        before = self.inventory()
        self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'rolled-back')
        self.assertEqual(self.inventory(), before)

    def test_preview_then_explicit_restore_preserves_identity_and_both_snapshots(self):
        operation = self.repair()
        changed = self.contents()
        before = self.inventory()
        preview = self.cli(operation)
        self.assertEqual(preview['status'], 'preview')
        self.assertCountEqual(preview['targets'], [path.relative_to(self.vault).as_posix() for path in changed])
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.cli(operation, '--confirm')['status'], 'restored')
        self.assertEqual(self.contents(), self.original)
        self.assertEqual(len(self.snapshots()), 2)
        history = journal.maintenance_history(self.vault, operation)
        self.assertEqual([record['outcome'] for record in history], ['commit', 'commit'])
        for record, expected in zip(history, [self.original, changed]):
            root = recovery.backup_root(self.vault, record['recovery']['operation'])
            self.assertEqual({path: (root / path.name).read_bytes() for path in expected}, expected)
        with get_conn(self.vault) as conn:
            row = conn.execute('SELECT claim_id, line FROM occurrences WHERE doc = ?', (self.first.name,)).fetchone()
            self.assertEqual(tuple(row), ('1111111111111111', 2))
        self.assertEqual(sum(row['action'] == 'recover' for row in audit_rows(self.vault)), 1)
        before = self.inventory()
        self.assertEqual(self.cli(operation, '--confirm')['status'], 'restored')
        self.assertEqual(self.inventory(), before)

    def test_interrupted_reverse_has_its_own_snapshot_and_resumes_once(self):
        operation = self.repair()
        with patch.object(files, '_journal_write_commit', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            recovery.recover(self.vault, operation, confirm=True)
        self.assertEqual(len(self.snapshots()), 2)
        self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'restored')
        self.assertEqual(self.contents(), self.original)
        self.assertEqual([item['outcome'] for item in journal.maintenance_history(self.vault, operation)],
                         ['commit', 'rollback', 'commit'])
        self.assertEqual(len(self.snapshots()), 3)

    def test_before_projection_restart_never_rewrites_documents(self):
        operation = self.repair()
        with patch.object(recovery, 'update_index', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            recovery.recover(self.vault, operation, confirm=True)
        self.assertEqual(self.contents(), self.original)
        self.assertEqual(recovery.recover(self.vault, operation)['status'], 'pending-recovery')
        with patch.object(files, 'apply', side_effect=AssertionError), patch.object(recovery, 'update_index', wraps=update_index) as rebuild:
            for _ in range(2):
                self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'restored')
            rebuild.assert_called_once()
        self.assertEqual(len(self.snapshots()), 2)

    def test_after_projection_restart_only_finishes_receipt_once(self):
        operation = self.repair()
        publish = recovery._receipt

        def crash(vault, record, *, publish=False):
            if publish:
                raise KeyboardInterrupt
            return False

        with patch.object(recovery, '_receipt', side_effect=crash), self.assertRaises(KeyboardInterrupt):
            recovery.recover(self.vault, operation, confirm=True)
        with patch.object(recovery, 'update_index', side_effect=AssertionError), patch.object(files, 'apply', side_effect=AssertionError):
            self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'restored')
        record = journal.maintenance_history(self.vault, operation)[-1]
        self.assertTrue(publish(self.vault, record))
        self.assertEqual(sum(row['action'] == 'recover' for row in audit_rows(self.vault)), 1)

    def test_projection_or_receipt_failure_is_not_success(self):
        operation = self.repair()
        with patch.object(recovery, 'refresh_ledger', return_value={}), patch.object(recovery, 'record_audit') as audit:
            self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'pending-recovery')
            audit.assert_not_called()
        with patch.object(recovery, 'record_audit', return_value=False):
            self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'pending-recovery')
        self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'restored')
        self.assertEqual(len(self.snapshots()), 2)

    def test_foreign_scope_invalid_operation_and_damaged_material_refuse_without_writes(self):
        operation = self.repair()
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        before = self.inventory()
        for vault, identity in ((other, operation), (self.vault, '../outside'), (self.vault, 'absent')):
            with self.assertRaises(ValueError), patch.object(files, 'file_lock', side_effect=AssertionError):
                recovery.recover(vault, identity, confirm=True)
        self.assertEqual(self.inventory(), before)
        root, = self.snapshots()
        manifest = root / 'manifest.json'
        manifest.write_text('{}', encoding='utf-8')
        before = self.inventory()
        with self.assertRaises(ValueError):
            recovery.recover(self.vault, operation, confirm=True)
        self.assertEqual(self.inventory(), before)

    def test_later_edit_stops_whole_group_without_touching_other_note(self):
        operation = self.repair()
        self.second.write_bytes(b'- later user edit\n')
        before = self.inventory()
        self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'conflict')
        self.assertEqual(self.inventory(), before)
        self.assertEqual(len(self.snapshots()), 1)

    def demotion(self):
        original = ('# Notes\r\n- before\r\n- violet sample（写入 2020-01-01｜来源：old.md） '
                    '^c-3333333333333333\r\n- after').encode()
        self.first.write_bytes(original)
        update_index(self.vault)
        refresh_ledger(self.vault)
        result = forget.forget_outcome(self.vault, apply=True)
        self.assertEqual(result['moved'], 1)
        self.assertEqual(self.first.read_bytes(), b'# Notes\r\n- before\r\n- after')
        return result['operation'], original

    def test_demote_explicit_recovery_exact_identity_projections_and_idempotence(self):
        operation, original = self.demotion()
        before = self.inventory()
        self.assertEqual(self.cli(operation)['status'], 'preview')
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.cli(operation, '--confirm')['status'], 'restored')
        self.assertEqual(self.first.read_bytes(), original)
        with get_conn(self.vault) as conn:
            self.assertEqual(conn.execute('SELECT line FROM occurrences WHERE claim_id = ?',
                                          ('3333333333333333',)).fetchone()[0], 3)
            self.assertEqual(conn.execute('SELECT status FROM memories WHERE doc = ? AND line = ?',
                                          (str(self.first), 'violet sample')).fetchone()[0], 'active')
        self.assertEqual(len(self.snapshots()), 2)
        restored = self.inventory()
        self.assertEqual(self.cli(operation, '--confirm')['status'], 'restored')
        self.assertEqual(self.inventory(), restored)

    def test_demote_recovery_refuses_changed_note_or_archive_as_a_group(self):
        operation, _original = self.demotion()
        for target in (self.first, files.forget_dir(self.vault) / self.first.name):
            with self.subTest(target=target.name):
                previous = target.read_bytes()
                target.write_bytes(previous + b'\nconcurrent edit')
                before = self.inventory()
                with self.assertRaises(SystemExit) as stopped:
                    self.cli(operation, '--confirm')
                self.assertNotEqual(stopped.exception.code, 0)
                self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'conflict')
                self.assertEqual(self.inventory(), before)
                target.write_bytes(previous)

    def seed_gc(self):
        with get_conn(self.vault) as conn:
            identity = conn.execute('SELECT id FROM memories LIMIT 1').fetchone()[0]
            conn.executemany('INSERT INTO access_log(memory_id, at, event) VALUES (?,?,?)', [
                (identity, '2001-01-01', 'retrieved'), (identity, '2001-01-01', 'retrieved'),
                (identity, '2001-01-01', 'used'), (identity, '2999-01-01', 'retrieved'),
                ('unmapped', '2001-01-01', 'retrieved'), (identity, '0000-invalid', 'retrieved')])
            conn.executemany('INSERT INTO query_cache(query_hash, vector, at, model_id) VALUES (?,?,?,?)', [
                ('expired', b'\x01\x02\x03\x04', '2001-01-01', 'local'), ('new', b'keep', '2999-01-01', 'local'),
                ('unknown', b'keep', '2001-01-01', '')])

    def gc_rows(self):
        with get_conn(self.vault) as conn:
            return [[tuple(row) for row in conn.execute(query)] for query in (
                'SELECT memory_id,at,event FROM access_log ORDER BY 1,2,3',
                'SELECT query_hash,vector,at,model_id FROM query_cache ORDER BY 1')]

    def test_gc_read_only_preview_exact_rows_protection_and_undo(self):
        self.seed_gc()
        original = self.gc_rows()
        before = self.inventory()
        with patch.object(maintain, 'atomic_create', side_effect=AssertionError):
            preview = health.gc(self.vault)
        self.assertEqual(self.inventory(), before)
        self.assertEqual(preview['planned'], {'access': 2, 'cache': 1})
        self.assertEqual((preview['accessPruned'], preview['queryCachePruned']), (0, 0))
        with patch.object(commands, 'resolve_vault', return_value=self.vault), redirect_stdout(io.StringIO()) as output:
            memory.main(['gc', '--apply', '--plan', preview['plan'], '--json'])
        result = json.loads(output.getvalue())['data']
        self.assertEqual((result['status'], result['changed']), ('verified', preview['planned']))
        self.assertTrue(result['vacuumed'])
        access, cache = self.gc_rows()
        self.assertEqual(len(access), 4)
        self.assertTrue(any(row[2] == 'used' for row in access))
        self.assertTrue(any(row[0] == 'unmapped' for row in access))
        self.assertEqual([row[0] for row in cache], ['new', 'unknown'])
        operation = result['operation']
        self.assertEqual(self.cli(operation)['status'], 'preview')
        self.assertEqual(self.gc_rows(), [access, cache])
        self.assertEqual(self.cli(operation, '--confirm')['restored'], result['changed'])
        self.assertEqual(self.gc_rows(), original)
        self.assertEqual(self.cli(operation, '--confirm')['status'], 'restored')
        self.assertEqual(self.gc_rows(), original)
        self.assertTrue(maintain._snapshot_path(self.vault, operation).exists())
        self.assertTrue(maintain._snapshot_path(self.vault, operation, reverse=True).exists())

    def test_gc_snapshot_and_partial_execution_failure_preserve_rows(self):
        self.seed_gc()
        original = self.gc_rows()

        def partial(conn, inventory):
            conn.execute("DELETE FROM query_cache WHERE query_hash = 'expired'")

        for target, failure in [('atomic_create', OSError('cannot publish')), ('_prune_rows', partial)]:
            with self.subTest(target=target), patch.object(maintain, target, side_effect=failure):
                result = health.gc(self.vault, apply=True)
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['changed'], {'access': 0, 'cache': 0})
                self.assertFalse(result['vacuumed'])
                self.assertEqual(self.gc_rows(), original)

    def test_gc_newer_cache_entry_blocks_group_restore_and_stale_preview(self):
        self.seed_gc()
        plan = health.gc(self.vault)['plan']
        with get_conn(self.vault) as conn:
            conn.execute("UPDATE query_cache SET vector=? WHERE query_hash='expired'", (b'next',))
        self.assertEqual(health.gc(self.vault, apply=True, plan=plan)['status'], 'conflict')
        result = health.gc(self.vault, apply=True, vacuum=False)
        with get_conn(self.vault) as conn:
            conn.execute("INSERT INTO query_cache VALUES ('expired', ?, '2999-01-01', 'local')", (b'late',))
        before = self.gc_rows()
        self.assertEqual(recovery.recover(self.vault, result['operation'], confirm=True)['status'], 'conflict')
        self.assertEqual(self.gc_rows(), before)

    def test_gc_vacuum_failure_is_separate_from_verified_row_changes(self):
        self.seed_gc()
        with patch.object(health, 'vacuum_index', return_value=False):
            result = health.gc(self.vault, apply=True)
        self.assertEqual((result['status'], result['failed']), ('partial', ['vacuum']))
        self.assertFalse(result['vacuumed'])
        self.assertEqual(result['changed'], {'access': 2, 'cache': 1})
        self.assertEqual(tuple(map(len, self.gc_rows())), (4, 2))
