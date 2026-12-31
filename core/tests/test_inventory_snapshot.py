import datetime as dt
import json
import os
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app import system
from unified_memory.app.govern import forget, queue
from unified_memory.app.lifecycle import tasks
from unified_memory.app.maintain import recovery
from unified_memory.domain.conflict import entry_key
from unified_memory.domain.policy import CONFLICT_FILE
from unified_memory.infra import hookstate, taskqueue
from unified_memory.infra.conflicts import fact_path, quarantine_path
from unified_memory.infra.store import get_conn, search_index, update_index
from unified_memory.infra.vault import canonical_path, forget_dir, indexed_files, situation_dir


class InventorySnapshotTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.enterContext(patch.dict(os.environ, {
            taskqueue.STATE_ENV: str(self.vault / 'test-retry'), hookstate.STATE_ENV: str(self.vault / 'test-hooks'),
        }))
        for note in indexed_files(self.vault):
            note.write_text('# Notes\n', encoding='utf-8')
        self.doc = canonical_path(self.vault, 'ui')
        self.conflicts = situation_dir(self.vault) / CONFLICT_FILE
        self.conflicts.write_text('# Queue\n', encoding='utf-8')
        update_index(self.vault)
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    def snapshot(self):
        result = system.inventory_snapshot(self.vault)
        self.assertIsNotNone(result)
        return result

    def empty_queues(self):
        taskqueue.save(self.vault, taskqueue.empty_queue())
        hookstate.vault_dir(self.vault).mkdir(parents=True, exist_ok=True)
        hookstate.queue_path(self.vault).write_text('', encoding='utf-8')
        hookstate.done_path(self.vault).write_text('', encoding='utf-8')

    def test_measured_empty_is_not_missing_and_scope_is_not_basename(self):
        missing = self.snapshot()
        self.assertEqual(missing['backlogState'], 'unknown')
        self.assertIsNone(missing['oldestBacklogHours'])
        self.empty_queues()
        empty = self.snapshot()
        self.assertEqual(empty['backlogState'], 'empty')
        self.assertIsNone(empty['oldestBacklogHours'])
        self.assertTrue(empty['comparable'])
        self.assertEqual([empty[key] for key in ('isolated', 'disputed', 'dormant', 'effectiveFacts')], [0] * 4)
        other = self.vault / 'another' / self.vault.name
        other.mkdir(parents=True)
        unrelated = system.inventory_snapshot(other)
        self.assertNotEqual(empty['scopeId'], unrelated['scopeId'])
        self.assertFalse(unrelated['comparable'])
        self.assertIsNone(unrelated['isolated'])
        self.assertIsNone(unrelated['effectiveFacts'])

    @patch.object(search_index, 'os', SimpleNamespace(name='nt'))
    def test_windows_refresh_repairs_empty_versions_without_rebuilding_docs(self):
        self.doc.write_text('- violet\n', encoding='utf-8')
        update_index(self.vault)
        with closing(get_conn(self.vault)) as conn, conn:
            count = conn.execute('SELECT COUNT(*) FROM docs').fetchone()[0]
            self.assertGreater(count, 0)
            conn.execute('DELETE FROM doc_versions')
        missing = self.snapshot()
        self.assertFalse(missing['comparable'])
        self.assertIsNone(missing['effectiveFacts'])
        self.assertEqual(update_index(self.vault)['changed_docs'], 0)
        with closing(get_conn(self.vault)) as conn:
            verified = conn.execute('SELECT COUNT(*) FROM docs JOIN doc_versions USING (path, digest)').fetchone()[0]
            self.assertEqual(verified, count)
        repaired = self.snapshot()
        self.assertTrue(repaired['comparable'])
        self.assertEqual(repaired['effectiveFacts'], 1)

    @patch.object(search_index, 'os', SimpleNamespace(name='nt'))
    @patch.object(search_index, '_kernel32')
    def test_windows_inventory_requires_change_time_not_creation_time(self, kernel):
        change_time = 134_000_000_000_000_001

        def basic_info(handle, kind, output, size):
            output.contents.CreationTime = 133_000_000_000_000_001
            output.contents.ChangeTime = change_time
            return bool(change_time)

        kernel.CreateFileW.return_value = 1
        kernel.GetFileInformationByHandleEx.side_effect = basic_info
        update_index(self.vault)
        self.assertTrue(self.snapshot()['comparable'])
        change_time += 1
        self.assertFalse(self.snapshot()['comparable'])
        change_time = 0
        update_index(self.vault)
        self.assertFalse(self.snapshot()['comparable'])
        self.assertEqual(kernel.CloseHandle.call_count, kernel.CreateFileW.call_count)

    def test_anchor_versions_disputes_and_deferred_sides_are_exclusive(self):
        self.doc.write_text('- violet ^c-1111111111111111\n- purple ^c-1111111111111111\n- amber\n', encoding='utf-8')
        update_index(self.vault)
        self.assertEqual(self.snapshot()['effectiveFacts'], 2)
        queue.append_conflict(self.vault, 'green', 'violet', 'one.md')
        queue.append_conflict(self.vault, 'green', 'blue', 'two.md')
        disputed = self.snapshot()
        self.assertEqual((disputed['isolated'], disputed['disputed'], disputed['effectiveFacts']), (0, 3, 1))
        receipt = quarantine_path(self.vault, entry_key(queue.read_conflicts(self.vault)[0]))
        receipt.parent.mkdir(parents=True, exist_ok=True)
        for stage in (0, 1, 2):
            receipt.write_text(json.dumps({'version': 'a' * 64, 'first': 100, 'stage': stage}), encoding='utf-8')
            result = self.snapshot()
            self.assertEqual((result['isolated'], result['disputed'], result['effectiveFacts']), (2, 1, 1))
        queue.hold_fact(self.vault, 'green', 'one.md', 'b' * 64)
        queue.hold_fact(self.vault, 'green', 'two.md', 'c' * 64)
        tasks.record_failure(self.vault, 'technical', {}, 'quarantined', 'unavailable')
        self.assertEqual(self.snapshot()['isolated'], 2)

    def test_incomplete_and_unlinked_records_do_not_claim_precision(self):
        self.conflicts.write_text('## 冲突\n- 新：orange\n', encoding='utf-8')
        result = self.snapshot()
        self.assertIsNone(result['disputed'])
        self.assertIsNone(result['dormant'])
        self.assertFalse(result['comparable'])
        self.conflicts.write_text('', encoding='utf-8')
        orphan = quarantine_path(self.vault, 'unlinked')
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_text('{"version":"unmapped"}', encoding='utf-8')
        self.assertIsNone(self.snapshot()['isolated'])
        broken = fact_path(self.vault, 'invalid')
        broken.parent.mkdir(parents=True, exist_ok=True)
        broken.write_text('broken', encoding='utf-8')
        self.assertIsNone(self.snapshot()['isolated'])

    def test_dormancy_restore_redemotion_and_precedence(self):
        self.doc.write_text('- violet memo（写入 2020-01-01｜来源：test.md） ^c-3333333333333333\n', encoding='utf-8')
        update_index(self.vault)
        first = forget.forget_outcome(self.vault, apply=True)
        self.assertEqual(self.snapshot()['dormant'], 1)
        self.assertEqual(recovery.recover(self.vault, first['operation'], confirm=True)['status'], 'restored')
        self.assertEqual(self.snapshot()['dormant'], 0)
        self.assertEqual(self.snapshot()['effectiveFacts'], 1)
        forget.forget_outcome(self.vault, apply=True)
        self.assertEqual(self.snapshot()['dormant'], 1)
        queue.append_conflict(self.vault, 'orange', 'violet memo', 'one.md')
        self.assertEqual(self.snapshot()['dormant'], 0)
        queue.hold_fact(self.vault, 'violet memo', 'one.md', 'a' * 64)
        result = self.snapshot()
        self.assertEqual((result['isolated'], result['disputed'], result['dormant']), (1, 1, 0))

    def test_legacy_archive_is_not_a_fact_source(self):
        (forget_dir(self.vault) / self.doc.name).write_text('- legacy\n- legacy\n', encoding='utf-8')
        result = self.snapshot()
        self.assertIsNone(result['dormant'])
        self.assertFalse(result['comparable'])
        self.assertEqual(result['disputed'], 0)

    def test_legacy_archive_isolated_in_a_subdirectory_no_longer_blocks_inventory(self):
        self.empty_queues()
        legacy = forget_dir(self.vault) / 'legacy-unmapped-20261231'
        legacy.mkdir(parents=True)
        (legacy / self.doc.name).write_bytes('- legacy\r\n- legacy\r\n'.encode('utf-8'))
        result = self.snapshot()
        self.assertTrue(result['comparable'])
        self.assertEqual(result['dormant'], 0)
        self.assertIsNotNone(result['effectiveFacts'])

    def test_retry_age_first_capture_completion_and_future_or_missing_time(self):
        self.empty_queues()
        now = self.now.timestamp()
        for age in (7200, 600):
            tasks.record_failure(self.vault, 'sync', {'doc': 'ui'}, 'transient', 'busy', now=now - age)
        entry = {'vault_id': hookstate.vault_id(self.vault), 'path': str(self.vault / 'unread')}
        pending = hookstate.queue_path(self.vault)
        entries = [{**entry, 'ts': (self.now - dt.timedelta(hours=age)).isoformat()} for age in (3, 1)]
        pending.write_text('\n'.join(map(json.dumps, entries)), encoding='utf-8')
        self.assertEqual(system.inventory_snapshot(self.vault, self.now)['oldestBacklogHours'], 3)
        hookstate.done_path(self.vault).write_text(entry['path'] + '\n', encoding='utf-8')
        self.assertEqual(system.inventory_snapshot(self.vault, self.now)['oldestBacklogHours'], 2)
        hookstate.done_path(self.vault).write_text('', encoding='utf-8')
        for row in [entry, {**entry, 'ts': '2999-01-01T00:00:00Z'}, {'invalid': True}]:
            pending.write_text(json.dumps(row), encoding='utf-8')
            result = self.snapshot()
            self.assertEqual(result['backlogState'], 'unknown')
            self.assertIsNone(result['oldestBacklogHours'])

    def test_concurrent_queue_or_same_count_index_change_invalidates_snapshot(self):
        original = system._inventory_counts

        def change(vault, observed):
            counts = original(vault, observed)
            self.conflicts.write_text('# changed\n', encoding='utf-8')
            return counts

        with patch.object(system, '_inventory_counts', side_effect=change):
            self.assertIsNone(system.inventory_snapshot(self.vault))
        first = self.snapshot()
        self.doc.write_text('# Change without a count delta\n', encoding='utf-8')
        self.assertFalse(self.snapshot()['comparable'])
        update_index(self.vault)
        self.assertNotEqual(first['indexVersion'], self.snapshot()['indexVersion'])
        with closing(get_conn(self.vault)) as conn:
            conn.execute('DELETE FROM fts WHERE path = ?', (str(self.doc),))
            conn.commit()
        self.assertIsNone(self.snapshot()['effectiveFacts'])
