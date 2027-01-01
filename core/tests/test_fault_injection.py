import multiprocessing
import os
import sqlite3
import time
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import test_auto_adjudication as adjudication
import test_capture_reconcile as capture
import test_inventory_snapshot as inventory
from unified_memory import catchup
from unified_memory.app import system
from unified_memory.app.maintain.health import doctor
from unified_memory.infra.lock import file_lock
from unified_memory.infra.store import index_db_for, update_index
from unified_memory.infra.store.search_index import fts_search
from unified_memory.infra.vault import canonical_dir, indexed_files, resolve_canonical_note


@unittest.skipUnless('fork' in multiprocessing.get_all_start_methods(), 'requires fork')
class ProcessExitTest(unittest.TestCase):
    def fixture(self, case):
        fixture = case()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def interrupt(self, operation):
        process = multiprocessing.get_context('fork').Process(target=operation)
        process.start()
        process.join(15)
        self.assertEqual(process.exitcode, 37)

    def test_adjudication_exit_after_dequeue(self):
        case = self.fixture(adjudication.AutoAdjudicationTest)
        case.enqueue()
        case.correction()
        key = adjudication.entry_key(adjudication.queue.read_conflicts(case.vault)[0])

        def decide():
            with patch.object(adjudication.decide, 'archive_settled_source', side_effect=lambda *args, **kwargs: os._exit(37)):
                case.consume()

        self.interrupt(decide)
        self.assertEqual(adjudication.queue.read_conflicts(case.vault), [])
        self.assertEqual(adjudication.decision_tx.load_decision(case.vault, key)['stage'], 'dequeued')
        self.assertEqual(case.consume()['用新'], 1)
        self.assertEqual(case.consume()['tasks'], [])
        self.assertIsNone(adjudication.decision_tx.load_decision(case.vault, key))
        self.assertFalse(case.source.exists())
        self.assertEqual(len(case.audits()), 1)
        self.assertEqual(adjudication.read_maybe(case.log).count('裁决：用新'), 1)

    def test_capture_exit_before_completion(self):
        case = self.fixture(capture.CaptureReconcileTest)
        case.enqueue()
        self.assertEqual(capture.tasks.hook_queue_pending(case.vault), 1)

        def drain():
            with patch.object(capture.digest, '_mark_queue_done', side_effect=lambda *args, **kwargs: os._exit(37)):
                case.drain()

        self.interrupt(drain)
        candidate, = case.candidates()
        original = candidate.read_bytes()
        self.assertEqual(original.count(b'sample fact'), 1)
        case.drain()
        case.drain()
        self.assertEqual(case.candidates(), [candidate])
        self.assertEqual(candidate.read_bytes(), original)
        self.assertEqual(capture.tasks.hook_queue_pending(case.vault), 0)

    def test_live_writer_timeout_and_retry(self):
        case = self.fixture(capture.CaptureReconcileTest)
        context = multiprocessing.get_context('fork')
        ready, release = context.Event(), context.Event()

        def hold():
            with file_lock(case.vault):
                ready.set()
                release.wait(5)

        writer = context.Process(target=hold)
        writer.start()
        try:
            self.assertTrue(ready.wait(5))
            started = time.monotonic()
            with self.assertRaises(TimeoutError), file_lock(case.vault, timeout_s=0.15, poll_s=0.02):
                self.fail('live writer was displaced')
            self.assertLess(time.monotonic() - started, 2)
            self.assertTrue(writer.is_alive())
        finally:
            release.set()
            writer.join(5)
        self.assertEqual(writer.exitcode, 0)
        with file_lock(case.vault, timeout_s=1):
            self.assertTrue((case.vault / '.lock').exists())

    def test_concurrent_submits_and_patrols(self):
        case = self.fixture(capture.CaptureReconcileTest)
        context = multiprocessing.get_context('fork')
        facts = ['构建产物必须经过 typecheck 才能合并', '部署之前必须运行 integration 检查']

        def submit(fact, start):
            with patch.object(capture.commands, 'resolve_vault', return_value=case.vault), redirect_stdout(StringIO()):
                start.wait(5)
                capture.commands.cmd_submit(Namespace(agent='tester', fact=fact))

        def patrol(worker, start):
            with patch.object(capture.digest.embed, 'configured', return_value=False):
                start.wait(5)
                catchup.run(case.vault, config={'digest.enabled': 'false'})

        def compete(action):
            start = context.Barrier(2)
            children = [context.Process(target=action, args=(fact, start)) for fact in facts]
            for process in children:
                process.start()
            for process in children:
                process.join(15)
            self.assertEqual([process.exitcode for process in children], [0, 0])

        inbox = canonical_dir(case.vault) / 'Agent提交区'

        def contents():
            return {path.name: path.read_bytes() for path in inbox.glob('*.md')}

        baseline = contents()
        compete(submit)
        submissions = {name: body for name, body in contents().items() if name not in baseline}
        self.assertEqual(len(submissions), 2)
        submitted = b''.join(submissions.values()).decode('utf-8')
        self.assertEqual([submitted.count(fact) for fact in facts], [1, 1])
        compete(patrol)
        self.assertEqual(contents(), baseline)
        body = ''.join(path.read_text(encoding='utf-8') for path in indexed_files(case.vault))
        self.assertEqual([body.count(fact) for fact in facts], [1, 1])


class IndexFaultTest(unittest.TestCase):
    def setUp(self):
        fixture = inventory.InventorySnapshotTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.vault = fixture.vault
        self.root = canonical_dir(self.vault)
        self.note = self.root / 'probe.md'
        self.note.write_text('# Notes\n- jasper meadow\n', encoding='utf-8')
        self.database = index_db_for(self.vault)
        self.assertEqual(self.search('jasper')['count'], 1)

    def search(self, word):
        return fts_search(self.vault, word, 10)

    def test_damaged_index(self):
        original = self.database.read_bytes()
        for damage in (b'not a database' * 40, original[:100], b''):
            with self.subTest(length=len(damage)):
                self.database.write_bytes(damage)
                report = doctor(self.vault, refresh=False)
                self.assertTrue(report['index']['unreadable'])
                self.assertEqual(report['index']['reason'], 'index-unreadable')
                result = self.search('jasper')
                self.assertTrue(result['degraded'])
                self.assertEqual(result['reason'], 'index-unreadable')
                self.assertEqual(result['count'], 1)
                self.assertEqual(self.database.read_bytes(), damage)
                self.database.write_bytes(original)
                self.assertNotIn('reason', self.search('jasper'))

    def test_future_schema(self):
        connection = sqlite3.connect(self.database)
        with connection:
            connection.execute("UPDATE index_meta SET value='999' WHERE key='schema_version'")
        connection.close()
        original = self.database.read_bytes()
        self.note.write_text('# Notes\n- quartz meadow\n', encoding='utf-8')
        self.assertEqual(doctor(self.vault, refresh=False)['index']['reason'], 'index-newer-schema')
        result = self.search('quartz')
        self.assertEqual(result['reason'], 'index-newer-schema')
        self.assertEqual(result['count'], 1)
        self.assertEqual(self.database.read_bytes(), original)

    def test_external_changes(self):
        def snapshot():
            return system.inventory_snapshot(self.vault)

        initial = snapshot()
        self.note.write_text('# Notes\n- quartz meadow\n- basalt grove\n', encoding='utf-8')
        self.assertEqual(self.search('jasper')['count'], 0)
        self.assertEqual(self.search('quartz')['count'], 1)
        edited = snapshot()
        self.assertEqual(edited['effectiveFacts'], initial['effectiveFacts'] + 1)
        self.assertNotEqual(initial['version'], edited['version'])
        renamed = self.note.rename(self.root / 'renamed.md')
        self.assertEqual(self.search('quartz')['results'][0]['doc'], renamed.name)
        moved = snapshot()
        self.assertNotEqual(edited['indexVersion'], moved['indexVersion'])
        self.assertEqual(edited['effectiveFacts'], moved['effectiveFacts'])
        nested = self.root / 'parts' / renamed.name
        nested.parent.mkdir()
        nested.write_text('# Notes\n- nested granite\n', encoding='utf-8')
        update_index(self.vault)
        self.assertEqual(resolve_canonical_note(self.vault, renamed.name, subdirs=True), renamed)
        renamed.unlink()
        self.assertEqual(self.search('quartz')['count'], 0)
        self.assertEqual(resolve_canonical_note(self.vault, renamed.name, subdirs=True), nested)
        self.assertEqual(self.search('granite')['count'], 1)
        self.assertEqual(snapshot()['effectiveFacts'], initial['effectiveFacts'])
        nested.unlink()
        self.assertEqual(self.search('granite')['count'], 0)
        final = snapshot()
        self.assertNotEqual(edited['version'], final['version'])
        self.assertEqual(final['effectiveFacts'], 0)
