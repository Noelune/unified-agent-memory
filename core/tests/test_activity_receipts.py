from __future__ import annotations

import sqlite3
import unittest
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup
from unified_memory.app.govern import forget
from unified_memory.app.ingest import commands
from unified_memory.app.maintain import dispatch
from unified_memory.infra import vault as files
from unified_memory.infra.store import audit, readonly, schema, update_index


class ActivityReceiptTests(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.path = schema.index_db_for(self.vault)

    def watermarks(self):
        snapshot = readonly.index_snapshot(self.vault)
        self.assertIsNotNone(snapshot)
        return snapshot['activity_covered_since'], snapshot['last_change_at']

    def test_missing_producer_and_deleted_middle_restart_only_at_a_new_commit(self):
        for action in ('promote', 'delete', 'recover'):
            self.assertTrue(audit.record_audit(self.vault, 'worker', action, 'note'))
        self.assertIsNotNone(self.watermarks()[0])
        conn = schema.get_conn(self.vault)
        self.addCleanup(conn.close)
        with conn:
            conn.execute('DELETE FROM audit WHERE id=2')
        self.assertEqual(self.watermarks(), (None, None))
        audit.record_audit(self.vault, 'worker', 'check', 'note')
        self.assertIsNotNone(self.watermarks()[0])
        self.assertIsNone(self.watermarks()[1])
        self.assertEqual(conn.execute('SELECT first_id FROM activity_range').fetchone()[0], 4)
        with conn:
            conn.execute("INSERT INTO audit(at, agent, action, target) VALUES('2020-01-01', 'old', 'repair', 'note')")
        self.assertEqual(self.watermarks(), (None, None))
        audit.record_audit(self.vault, 'worker', 'restore', 'note')
        self.assertEqual(self.watermarks()[1], audit.audit_rows(self.vault, 1)[0]['occurred_at'])
        self.assertEqual(conn.execute('SELECT first_id FROM activity_range').fetchone()[0], 6)

    def test_late_commits_do_not_move_the_last_change_back_or_count_inspections(self):
        self.assertTrue(audit.record_audit(self.vault, 'worker', 'delete', 'note'))
        expected = self.watermarks()
        self.assertEqual(expected[1], audit.audit_rows(self.vault, 1)[0]['occurred_at'])
        conn = schema.get_conn(self.vault)
        self.addCleanup(conn.close)
        scope = audit.audit_rows(self.vault, 1)[0]['scope_id']
        receipt = ('batch', 'late', None, 'attempt', scope, 'note', '2001-01-01T00:00:00+01:00', 'executed', None)
        with conn:
            audit._append_audit_row(conn, 'worker', 'promote', 'note', '', receipt)
        for action, outcome in [('read', 'executed'), ('check', 'executed'), ('repair', 'failed'),
                                ('recover', 'verified'), ('demote', 'unchanged'), ('submit-duplicate', 'executed')]:
            self.assertTrue(audit.record_audit(self.vault, 'worker', action, 'note', outcome=outcome))
        self.assertEqual(self.watermarks(), expected)
        self.assertTrue(audit.record_audit(self.vault, 'worker', 'recover', 'note', outcome='recovered'))
        self.assertEqual(self.watermarks()[1], audit.audit_rows(self.vault, 1)[0]['occurred_at'])

    def test_unzoned_receipt_breaks_proof_only_when_committed(self):
        audit.record_audit(self.vault, 'worker', 'promote', 'note')
        expected = self.watermarks()
        scope = audit.audit_rows(self.vault, 1)[0]['scope_id']
        receipt = ('batch', 'invalid', None, 'attempt', scope, 'note', '2020-01-01T00:00:00', 'executed', None)
        conn = schema.get_conn(self.vault)
        self.addCleanup(conn.close)
        audit._append_audit_row(conn, 'worker', 'delete', 'note', '', receipt)
        conn.rollback()
        self.assertEqual(self.watermarks(), expected)
        with conn:
            audit._append_audit_row(conn, 'worker', 'delete', 'note', '', receipt)
        self.assertEqual(self.watermarks(), (None, None))

    def test_lost_producer_and_clock_regression_cannot_revive_an_old_interval(self):
        audit.record_audit(self.vault, 'worker', 'promote', 'note')
        conn = schema.get_conn(self.vault)
        self.addCleanup(conn.close)
        with conn:
            conn.execute("INSERT INTO audit(at, agent, action, target) VALUES('2020', 'old', 'repair', 'note')")
            conn.execute('DELETE FROM audit WHERE id=2')
        self.assertEqual(self.watermarks(), (None, None))
        audit.record_audit(self.vault, 'worker', 'restore', 'note')
        self.assertIsNotNone(self.watermarks()[1])
        with conn:
            conn.execute("UPDATE activity_range SET observed_at='2999-01-01T00:00:00.000+00:00'")
        self.assertEqual(self.watermarks(), (None, None))
        audit.record_audit(self.vault, 'worker', 'check', 'note')
        self.assertEqual(self.watermarks(), (None, None))

    def test_legacy_reads_do_not_migrate_and_write_migration_is_repeatable(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.executescript("CREATE TABLE audit(id INTEGER PRIMARY KEY, at TEXT, agent TEXT, action TEXT, "
                           "target TEXT, detail TEXT, prev_hash TEXT, entry_hash TEXT, batch_id TEXT);"
                           "INSERT INTO audit(id,action) VALUES(1,'promote');")
        conn.close()
        before = self.path.read_bytes()
        self.assertIsNone(audit.audit_rows(self.vault)[0]['event_id'])
        self.assertTrue(audit.audit_verify(self.vault)[0])
        self.assertEqual(before, self.path.read_bytes())
        for _ in range(2):
            schema.get_conn(self.vault).close()
        self.assertEqual(self.watermarks(), (None, None))
        self.assertIsNone(audit.audit_rows(self.vault)[0]['batch_id'])
        self.assertTrue(audit.record_audit(self.vault, 'worker', 'repair', 'note', operation='edit'))
        row = audit.audit_rows(self.vault)[0]
        self.assertEqual(len(row['batch_id']), 32)
        self.assertIsNotNone(datetime.fromisoformat(row['occurred_at']).utcoffset())
        self.assertTrue(audit.audit_verify(self.vault)[0])

    def test_interrupted_append_rolls_back_chain_and_receipt_and_replay_is_unique(self):
        append = audit._append_audit_row

        def interrupt(*args):
            append(*args)
            raise sqlite3.OperationalError('interrupted')

        def write():
            return audit.record_audit(self.vault, 'worker', 'promote', 'note', operation='op', event_key='commit')

        with patch.object(audit, '_append_audit_row', interrupt):
            self.assertFalse(write())
        self.assertEqual(audit.audit_rows(self.vault), [])
        self.assertEqual(self.watermarks(), (None, None))
        self.assertTrue(write())
        self.assertTrue(write())
        self.assertFalse(audit.record_audit(self.vault, 'worker', 'repair', 'other', event_key='commit'))
        self.assertEqual(len(audit.audit_rows(self.vault)), 1)
        self.assertTrue(audit.audit_verify(self.vault)[0])

    def test_parallel_batches_do_not_share_execution_or_attempt_ids(self):
        schema.get_conn(self.vault).close()
        barrier = Barrier(2)

        @audit.execution_batch
        def worker(name):
            barrier.wait(timeout=5)
            for outcome in ('failed', 'executed'):
                self.assertTrue(audit.record_audit(self.vault, name, 'repair', 'note', operation='same', outcome=outcome))

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(worker, ['first', 'second']))
        rows = audit.audit_rows(self.vault)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row['batch_id'] for row in rows}), 2)
        for name in ('first', 'second'):
            self.assertEqual(len({row['batch_id'] for row in rows if row['agent'] == name}), 1)
        for column in ['attempt_id', 'event_id']:
            self.assertEqual(len({row[column] for row in rows}), 4)
        self.assertEqual(len({row['operation_id'] for row in rows}), 1)
        self.assertEqual(self.watermarks()[1], max(row['occurred_at'] for row in rows if row['outcome'] == 'executed'))
        self.assertTrue(audit.audit_verify(self.vault)[0])

    def test_no_committed_demotion_on_interrupted_file_write_or_empty_plan(self):
        source = files.canonical_path(self.vault, 'ui')
        line = '- obsolete release note（写入 2020-01-01｜来源：test.md）'
        original = source.read_bytes() + f'\n{line}\n'.encode()
        source.write_bytes(original)
        update_index(self.vault)
        with patch.object(files, 'atomic_write', side_effect=OSError('interrupted')) as write:
            with self.assertRaisesRegex(OSError, '^interrupted$'):
                forget._apply_forget(self.vault, [(source, line)])
        self.assertEqual(write.call_args.args[0], source)
        forget._apply_forget(self.vault, [])
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual([row['outcome'] for row in audit.audit_rows(self.vault)], ['unchanged', 'failed'])

    def test_restricted_reasons_and_receipt_integrity(self):
        audit.record_audit(self.vault, 'worker', 'repair', 'note', reason_code='arbitrary text', operation='op')
        self.assertIsNone(audit.audit_rows(self.vault)[0]['reason_code'])
        conn = schema.get_conn(self.vault)
        conn.execute("UPDATE audit SET outcome='verified'")
        conn.commit()
        conn.close()
        self.assertFalse(audit.audit_verify(self.vault)[0])

    def test_catchup_propagates_one_batch_and_submission_retry_preserves_operation(self):
        def patrol(vault, now, govern):
            args = Namespace(agent='tester', fact='local sample for a receipt')
            with patch.object(commands, 'atomic_create', side_effect=OSError('interrupted')):
                with self.assertRaises(OSError):
                    commands.cmd_submit(args)
            commands.cmd_submit(args)
            return {'embeddings': {}}

        with patch.object(dispatch, 'run', patrol):
            catchup.run(self.vault, config={})
        first, failed = audit.audit_rows(self.vault)
        self.assertEqual((first['outcome'], failed['outcome']), ('executed', 'failed'))
        self.assertEqual(first['operation_id'], failed['operation_id'])
        self.assertEqual(first['batch_id'], failed['batch_id'])
        self.assertNotEqual(first['attempt_id'], failed['attempt_id'])
        commands.cmd_submit(Namespace(agent='tester', fact='local sample for a receipt'))
        self.assertNotEqual(audit.audit_rows(self.vault)[0]['batch_id'], first['batch_id'])

    def test_retry_retains_the_operation_without_claiming_verification(self):
        payload = {'operation': 'maintenance-operation'}
        with patch.object(dispatch, '_retry_target', side_effect=[dispatch.ProjectionUnavailable(), OSError(), 'ran']):
            for error in (dispatch.ProjectionUnavailable, OSError):
                with self.assertRaises(error):
                    dispatch._retry_stage(self.vault, 'refresh-index', payload)
            dispatch._retry_stage(self.vault, 'refresh-index', payload)
        rows = audit.audit_rows(self.vault)
        self.assertEqual([row['outcome'] for row in rows], ['recovered', 'failed', 'deferred'])
        self.assertEqual(len({row['operation_id'] for row in rows}), 1)
        self.assertEqual(len({row['attempt_id'] for row in rows}), 3)
