import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.ingest import commands, digest
from unified_memory.app.lifecycle import maintenance, tasks
from unified_memory.infra import hookstate, taskqueue
from unified_memory.infra.vault import canonical_dir

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[2] / 'integrations/hooks'), *sys.path]):
    import memory_hook


class CaptureReconcileTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {hookstate.STATE_ENV: str(self.root / 'hooks')}))
        self.enterContext(patch.object(digest.embed, 'configured', return_value=True))
        self.extract = self.enterContext(patch.object(digest, 'chat_extract_facts', return_value=['sample fact']))
        self.path = self.root / 'session.jsonl'
        self.write('first event')
        self.event = {'source': 'clear', 'session_id': 'same', 'transcript_path': str(self.path)}

    def write(self, content):
        self.path.write_text(json.dumps({'type': 'user', 'message': {'content': content}}) + '\n', encoding='utf-8')

    def enqueue(self, vault=None, **overrides):
        memory_hook._session_end(vault or self.vault, {**self.event, **overrides})

    def drain(self, **kwargs):
        return digest.digest(self.vault, source='queue', **kwargs)

    def candidates(self):
        return list((canonical_dir(self.vault) / 'Agent提交区').glob('digest-*.md'))

    def config(self, paths, complete=True, marker=None):
        now = datetime.now(timezone.utc)
        manifest = {'vaultId': hookstate.vault_id(self.vault), 'complete': complete,
                    'from': (now - timedelta(days=1)).isoformat(), 'to': now.isoformat(),
                    'archives': [{'path': path.relative_to(canonical_dir(self.vault)).as_posix(),
                                  'version': hookstate.transcript_version(path), 'captureId': marker} for path in paths]}
        return {'archive.manifest': json.dumps(manifest), 'digest.enabled': 'true'}

    def archive(self, name, text):
        path = canonical_dir(self.vault) / '会话归档' / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_missed_event_and_late_archive_resume_two_chunks_despite_old_cursor(self):
        digest.set_meta(self.vault, digest.CURSOR_KEY, '2026-12-29')
        path = self.archive('2020-01-01.md', '内容' * 7000)
        self.archive('2021-01-01.md', 'not authorized')
        config = self.config([path])
        with patch.object(digest, '_archive_files', side_effect=AssertionError('no discovery')):
            first = maintenance.reconcile_capture(self.vault, config, set())
            self.assertEqual((first['archive']['chunks'], first['coverage']['closed']), (2, 0))
            self.assertEqual(first['coverage']['unresolved'], ['budget'])
            self.assertFalse(self.candidates())
            second = maintenance.reconcile_capture(self.vault, config, set())
            self.assertEqual((second['archive']['chunks'], second['coverage']['closed']), (1, 1))
            self.assertTrue(second['coverage']['complete'])
            self.assertEqual(maintenance.reconcile_capture(self.vault, config, set())['archive']['written'], 0)
        self.assertEqual(self.extract.call_count, 3)
        self.assertEqual(len(self.candidates()), 1)
        self.assertEqual(digest.get_meta(self.vault, digest.CURSOR_KEY), '2026-12-29')

    def test_linked_queue_archive_and_handoff_share_one_claim_even_after_processing(self):
        self.enqueue()
        marker, = hookstate.pending_entries(self.vault)
        path = self.archive('2021-01-02.md', '### 候选长期事实\n- sample fact\n')
        config = self.config([path], marker=marker)
        with patch.object(digest, 'claude_code_transcript', side_effect=AssertionError('double read')):
            result = maintenance.reconcile_capture(self.vault, config, set())
            self.assertEqual((result['coverage']['expected'], result['coverage']['closed']), (1, 1))
            self.assertEqual(tasks.hook_queue_pending(self.vault), 0)
            inbox = canonical_dir(self.vault) / 'Agent提交区'
            candidate, = inbox.glob('hermes-archive-*.md')
            (inbox / '已处理').mkdir(exist_ok=True)
            candidate.rename(inbox / '已处理' / candidate.name)
            maintenance.reconcile_capture(self.vault, config, set())
        self.assertFalse(self.candidates())
        self.assertFalse(list(inbox.glob('hermes-archive-*.md')))
        self.extract.assert_called_once()

    def test_missing_changed_and_partial_manifests_never_certify_an_empty_interval(self):
        path = self.archive('2020-01-02.md', 'not read')
        config = self.config([path])
        self.archive(path.name, 'changed')
        report = maintenance.reconcile_capture(self.vault, config, set())['coverage']
        self.assertEqual(report['unresolved'], ['source_changed'])
        path.rename(self.root / 'moved.md')
        report = maintenance.reconcile_capture(self.vault, config, set())['coverage']
        self.assertEqual((report['expected'], report['closed'], report['complete']), (1, 0, False))
        for invalid in ({}, self.config([], complete=False), {'archive.manifest': 'broken'}):
            report = maintenance.reconcile_capture(self.vault, invalid, set())['coverage']
            self.assertIsNone(report['expected'])
            self.assertFalse(report['complete'])
        empty = maintenance.reconcile_capture(self.vault, self.config([]), set())['coverage']
        self.assertEqual((empty['expected'], empty['closed'], empty['complete']), (0, 0, True))
        self.extract.assert_not_called()

    def test_distinct_queue_and_archive_share_budget_and_denominator(self):
        self.write('conversation' * 1200)
        self.enqueue()
        config = self.config([self.archive('2022-04-05.md', 'approved')])
        first = maintenance.reconcile_capture(self.vault, config, set())
        self.assertEqual((first['coverage']['expected'], first['coverage']['closed']), (2, 1))
        self.assertEqual((self.extract.call_count, first['queue']['deferred']), (2, 1))
        second = maintenance.reconcile_capture(self.vault, config, set())
        self.assertEqual((self.extract.call_count, second['coverage']['closed']), (4, 2))
        self.assertTrue(second['coverage']['complete'])

    def test_cutover_reuses_claims_and_does_not_enable_extraction(self):
        path = self.archive('2022-04-05.md', 'approved session')
        config = self.config([path])
        with patch.dict(os.environ, {'UNIFIED_MEMORY_CUTOVER_CAPTURE': '1'}), \
                patch.object(maintenance, 'read_active_config', return_value=config):
            config.pop('digest.enabled')
            maintenance.archive_handoff_job(self.vault, True)
            self.extract.assert_not_called()
            config['digest.enabled'] = 'true'
            for _ in range(2):
                self.assertTrue(maintenance.archive_handoff_job(self.vault, True)[1]['reconciled'])
            maintenance.reconcile_capture(self.vault, config, set())
        self.extract.assert_called_once()
        self.assertEqual(len(self.candidates()), 1)

    def test_interrupted_archive_receipt_keeps_one_group_and_reuses_prior_facts_on_edit(self):
        path = self.archive('2022-04-05.md', 'approved')
        config = self.config([path])
        self.extract.side_effect = [['first', 'second'], ['second', 'third']]
        with patch.object(digest, 'record_audit', return_value=False):
            interrupted = maintenance.reconcile_capture(self.vault, config, set())
        self.assertTrue(interrupted['archive']['blocked'])
        self.assertFalse(interrupted['coverage']['complete'])
        resumed = maintenance.reconcile_capture(self.vault, config, set())
        self.assertTrue(resumed['coverage']['complete'])
        self.assertEqual(len(self.candidates()), 1)
        self.extract.assert_called_once()
        path.write_text('later approved revision', encoding='utf-8')
        updated = maintenance.reconcile_capture(self.vault, self.config([path]), set())
        self.assertTrue(updated['coverage']['complete'])
        self.assertEqual(len(self.candidates()), 2)
        lines = [line for item in self.candidates() for line in item.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(lines.count('- second'), 1)

    def test_repeated_end_and_concurrent_drains_commit_once_per_vault(self):
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.enqueue, [self.vault, self.vault, other]))
            self.assertEqual(len(hookstate.queue_path(self.vault).read_text().splitlines()), 1)
            self.assertEqual(tasks.hook_queue_pending(self.vault), 1)
            results = list(pool.map(lambda vault: digest.digest(vault, source='queue'), [self.vault, self.vault]))
        self.assertEqual(sum(result['written'] for result in results), 1)
        self.enqueue()
        self.assertEqual(tasks.hook_queue_pending(self.vault), 0)
        self.assertEqual(digest.digest(other, source='queue')['written'], 1)
        self.assertEqual(self.extract.call_count, 2)

    def test_same_path_new_session_source_and_revision_have_distinct_receipts(self):
        self.enqueue()
        self.enqueue(session_id='other')
        self.enqueue(source='logout')
        self.assertEqual(self.drain()['written'], 3)
        self.write('new authorized revision')
        self.enqueue()
        self.enqueue()
        self.assertEqual(self.drain()['written'], 1)
        self.assertEqual(len(self.candidates()), 4)
        self.assertEqual(tasks.hook_queue_pending(self.vault), 0)

    def test_append_failure_returns_replay_signal_and_retry_is_unique(self):
        original = Path.open
        def fail_append(path, mode='r', *args, **kwargs):
            if path == hookstate.queue_path(self.vault) and mode == 'a':
                raise OSError('injected write failure')
            return original(path, mode, *args, **kwargs)
        with patch.object(memory_hook, '_resolve_vault_or_none', return_value=self.vault), \
                patch.object(sys, 'stdin', io.StringIO(json.dumps(self.event))), \
                patch.object(sys, 'stderr', io.StringIO()) as errors, patch.object(Path, 'open', fail_append):
            self.assertNotEqual(memory_hook.main(['session-end']), 0)
            self.assertIn('replay', errors.getvalue())
        self.assertFalse(hookstate.queue_path(self.vault).exists())
        self.enqueue()
        self.enqueue()
        self.assertEqual(self.drain()['written'], 1)

    def test_stale_missing_and_redirected_references_are_not_opened(self):
        self.enqueue()
        self.write('changed without another authorized end')
        with patch.object(digest, 'claude_code_transcript') as adapter:
            self.assertEqual(self.drain()['unread'], 1)
            moved = self.path.rename(self.root / 'other.jsonl')
            self.assertEqual(self.drain()['unread'], 1)
            self.path.symlink_to(moved)
            self.assertEqual(self.drain()['unread'], 1)
            adapter.assert_not_called()
        self.assertEqual(tasks.hook_queue_pending(self.vault), 1)
        self.assertFalse(hookstate.done_path(self.vault).exists())
        self.extract.assert_not_called()

    def test_only_scoped_references_are_read_and_no_event_never_scans(self):
        with patch.object(digest, '_archive_files') as scan, patch.object(digest, 'claude_code_transcript') as adapter:
            self.assertIsNone(self.drain()['files'])
            self.enqueue()
            queue = hookstate.queue_path(self.vault)
            entry = json.loads(queue.read_text())
            bad = [{**entry, 'vault_id': 'foreign'}, {**entry, 'path': str(self.root / 'elsewhere')},
                   {**entry, 'source': 'changed'}, {**entry, 'path': 'relative.jsonl'}]
            queue.write_text(''.join(json.dumps(item) + '\n' for item in bad))
            self.assertEqual(self.drain()['pending'], 0)
            scan.assert_not_called()
            adapter.assert_not_called()

    def test_chunk_restart_and_acknowledgement_do_not_repeat_completed_work(self):
        self.write('first ' + 'x' * 6800)
        self.enqueue()
        self.extract.side_effect = [['first'], TimeoutError(), ['second']]
        self.assertEqual(self.drain()['failed'], 1)
        self.assertEqual(self.candidates(), [])
        with patch.object(digest, '_mark_queue_done', side_effect=OSError()):
            self.assertEqual(self.drain()['failed'], 1)
        self.path.rename(self.root / 'moved.jsonl')
        with patch.object(digest, 'claude_code_transcript') as adapter:
            self.assertEqual(self.drain()['skipped'], [])
            adapter.assert_not_called()
        self.assertEqual(self.extract.call_count, 3)
        self.assertEqual(tasks.hook_queue_pending(self.vault), 0)
        candidate, = self.candidates()
        self.assertIn('- first\n- second', candidate.read_text(encoding='utf-8'))

    def test_submission_with_unconfirmed_receipt_reports_pending_not_success(self):
        with patch.object(commands, 'resolve_vault', return_value=self.vault), \
                patch.object(commands, 'record_audit', return_value=False), \
                patch.object(sys, 'stdout', io.StringIO()) as output, patch.object(sys, 'stderr', io.StringIO()) as errors:
            commands.cmd_submit(Namespace(agent='tester', fact='sample fact'))
        self.assertNotIn('submitted', output.getvalue())
        self.assertIn('receipt pending', errors.getvalue())
        item, = taskqueue.load(self.vault)['items'].values()
        self.assertEqual(item['kind'], 'submit:receipt')
