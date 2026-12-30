import datetime as dt
import json
import os
import unittest
from contextlib import closing, contextmanager
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from test_write_lock import LocalAgents
from unified_memory import promoter
from unified_memory.app.govern import decide, decision_tx, queue, source_tx
from unified_memory.app.lifecycle import tasks
from unified_memory.app.maintain import recovery
from unified_memory.infra import journal, lock, taskqueue, vault as files, write_guard
from unified_memory.infra.store import audit, get_conn, maintain


RULE = '构建产物必须经过 typecheck 才能合并'
NAME = 'alpha-20260101-01.md'


def _pause(entered, release):
    entered.set()
    if not release.wait(10):
        raise TimeoutError('writer gate')


@contextmanager
def _waiting(event):
    retry = lock._wait_for_retry

    def signal(*args):
        event.set()
        return retry(*args)

    with patch.object(lock, '_wait_for_retry', signal):
        yield


def _promote(vault, waiting):
    with _waiting(waiting):
        result = promoter.auto_promote_outcome(vault)
    return len(result['promoted'])


def _claim_owner(vault, entered, release, crash):
    replace = os.replace
    source = source_tx.inbox_path(vault, NAME)

    def move(origin, target):
        result = replace(origin, target)
        if str(origin) == str(source):
            _pause(entered, release)
            if crash:
                os._exit(23)
        return result

    with patch.object(source_tx.os, 'replace', move):
        return len(promoter.auto_promote_outcome(vault)['promoted'])


def _decide(vault, key, waiting):
    with _waiting(waiting):
        return decide.decide(vault, key, '保留旧')['ok']


def _uncommitted(vault, entered, release):
    def interrupt(*args):
        _pause(entered, release)
        os._exit(24)

    with patch.object(files, '_journal_write_commit', interrupt):
        promoter.auto_promote_outcome(vault)


def _restart(vault, waiting, freeze):
    with _waiting(waiting), write_guard.restrict(vault, {'canonical'} if freeze else set()), lock.file_lock(vault):
        try:
            return [row['action'] for row in source_tx.recover_pending(vault)]
        except PermissionError:
            return 'frozen'
        except RuntimeError:
            return 'conflict'


def _publish(vault, entered, release, freeze):
    intent = files._journal_write_intent
    targets = set()

    def pause(*args, **kwargs):
        result = intent(*args, **kwargs)
        _pause(entered, release)
        if freeze:
            targets.add('canonical')
        return result

    with patch.object(files, '_journal_write_intent', pause), write_guard.restrict(vault, targets):
        try:
            promoter.promote(vault, [{'分类': 'rules', '内容': RULE, '来源': NAME}])
        except (OSError, RuntimeError):
            return 'refused'
    return 'written'


def _restore(vault, operation, entered, release):
    restore = maintain._restore_rows

    def pause(*args):
        _pause(entered, release)
        return restore(*args)

    with patch.object(maintain, '_restore_rows', pause):
        return recovery.recover(vault, operation, confirm=True)['status']


def _cleanup(vault, plan, waiting):
    with _waiting(waiting):
        return maintain.cleanup_rows(vault, {'cache': 30}, apply=True, expected=plan)['status']


def _retry(vault, payload, entered, release, retry_key):
    def deliver(item):
        _pause(entered, release)
        return audit.record_audit(vault, 'alpha', 'submit', item['name'], event_key='one-retry')

    return tasks.execute(vault, 'submit:receipt', payload, deliver, now=1000, retry_key=retry_key)['result']


class MultiAgentRecoveryTest(LocalAgents, unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.source = source_tx.inbox_path(self.vault, NAME)
        self.archive = files.processed_dir(self.vault) / NAME
        self.note = files.canonical_path(self.vault, 'rules')
        self.body = f'- {RULE}\n'.encode()
        self.records = files.situation_dir(self.vault) / '.govern-state' / 'records'
        self.entered, self.release, self.waiting = (self.context.Event() for _ in range(3))

    def start_pair(self, owner, args, follower, other_args=(), exitcode=0):
        first = self.start_agent(self.vault, owner, *args)
        try:
            self.assertTrue(self.entered.wait(10))
            second = self.start_agent(self.vault, follower, *other_args)
            self.assertTrue(self.waiting.wait(10))
        finally:
            self.release.set()
        return self.finish_agent(first, exitcode), self.finish_agent(second)

    def assert_settled(self, actions):
        self.assertIsNone(journal.pending_intent(self.vault))
        self.assertFalse(list(self.records.glob('*.json')))
        self.assertFalse(queue.read_conflicts(self.vault))
        rows = [row for row in audit.audit_rows(self.vault) if row['action'] in ('promote', 'submit')
                or row['action'].startswith('decide:')]
        self.assertCountEqual([row['action'] for row in rows], actions)
        self.assertTrue(all(row['outcome'] == 'executed' for row in rows))
        self.assertTrue(audit.audit_verify(self.vault)[0])

    def assert_once(self):
        self.assertEqual(self.note.read_bytes().count(RULE.encode()), 1)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.archive.read_bytes(), self.body)
        self.assertEqual(list(self.archive.parent.glob('alpha-*.md')), [self.archive])
        self.assert_settled(['promote'])

    def test_only_one_promoter_claims_the_same_source(self):
        self.source.write_bytes(self.body)
        results = self.start_pair(_claim_owner, (self.entered, self.release, False), _promote, (self.waiting,))
        self.assertEqual(results, (1, 0))
        self.assert_once()

    def test_restart_after_atomic_move_before_claim_receipt(self):
        self.source.write_bytes(self.body)
        results = self.start_pair(_claim_owner, (self.entered, self.release, True), _promote, (self.waiting,), 23)
        self.assertEqual(results, (None, 1))
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _promote, self.waiting)), 0)
        self.assert_once()

    def test_decision_waits_for_promotion_and_keeps_mixed_source_until_full_review(self):
        note = files.canonical_path(self.vault, 'env')
        old = note.read_bytes() + '\n- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old.md）\n'.encode()
        note.write_bytes(old)
        conflict = '- 同步端口为 9443\n'.encode()
        self.source.write_bytes(conflict)
        promoter.auto_promote_outcome(self.vault)
        entry, = queue.read_conflicts(self.vault)
        key = decision_tx.key_for(entry)
        self.source.write_bytes(conflict + self.body)
        results = self.start_pair(_claim_owner, (self.entered, self.release, False), _decide, (key, self.waiting))
        self.assertEqual(results, (1, True))
        self.assertEqual(note.read_bytes(), old)
        self.assertEqual(self.note.read_bytes().count(RULE.encode()), 1)
        self.assertEqual(self.source.read_bytes(), conflict + self.body)
        self.assertFalse(self.archive.exists())
        self.assertIsNone(decision_tx.load_decision(self.vault, key))
        self.assertFalse(decide.decide(self.vault, key, '保留旧')['ok'])
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _promote, self.waiting)), 0)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.archive.read_bytes(), conflict + self.body)
        self.assert_settled(['promote', 'decide:保留旧'])

    def test_interrupted_writer_keeps_intent_and_claim_while_recovery_is_frozen(self):
        self.source.write_bytes(self.body)
        original = self.note.read_bytes()
        _, result = self.start_pair(_uncommitted, (self.entered, self.release), _restart, (self.waiting, True), 24)
        self.assertEqual(result, 'frozen')
        self.assertIsNotNone(journal.pending_intent(self.vault))
        self.assertEqual(len(list(self.records.glob('*.json'))), 1)
        self.assertIn(RULE.encode(), self.note.read_bytes())
        self.assertFalse(self.source.exists())
        self.assertFalse(audit.audit_rows(self.vault))
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _restart, self.waiting, False)), ['restored'])
        self.assertEqual(self.note.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), self.body)
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _promote, self.waiting)), 1)
        self.assert_once()

    def test_late_writer_rechecks_version_and_retains_conflicting_intent(self):
        owner = self.start_agent(self.vault, _publish, self.entered, self.release, False)
        try:
            self.assertTrue(self.entered.wait(10))
            self.note.write_bytes(b'- newer version\n')
        finally:
            self.release.set()
        self.assertEqual(self.finish_agent(owner), 'refused')
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _restart, self.waiting, False)), 'conflict')
        self.assertEqual(self.note.read_bytes(), b'- newer version\n')
        self.assertIsNotNone(journal.pending_intent(self.vault))
        self.assertEqual([row['outcome'] for row in audit.audit_rows(self.vault)], ['failed'])

    def test_freeze_after_intent_stops_publication(self):
        original = self.note.read_bytes()
        self.release.set()
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _publish, self.entered, self.release, True)),
                         'refused')
        self.assertEqual(self.note.read_bytes(), original)
        self.assertIsNotNone(journal.pending_intent(self.vault))
        self.assertEqual([row['outcome'] for row in audit.audit_rows(self.vault)], ['failed'])

    def test_claim_from_another_vault_is_rejected_before_access(self):
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        target = source_tx.inbox_path(other, NAME)
        target.write_bytes(self.body)
        self.source.write_bytes(self.body)
        with lock.file_lock(self.vault):
            claim = source_tx.claim_source(self.vault, NAME, source_tx.source_fingerprint(self.vault, NAME))
            record = claim['record_path']
            data = json.loads(record.read_text(encoding='utf-8'))
            record.write_text(json.dumps({**data, 'claim_rel': str(target)}), encoding='utf-8')
            with patch.object(source_tx, 'restore_claim', side_effect=AssertionError) as restore:
                result = source_tx.recover_pending(self.vault)
            restore.assert_not_called()
        self.assertEqual(result[0]['action'], 'failed')
        self.assertTrue(record.exists())
        self.assertEqual(claim['claim_path'].read_bytes(), self.body)
        self.assertEqual(target.read_bytes(), self.body)
        self.assertFalse(self.source.exists())

    def test_stale_cleanup_loses_to_confirmed_recovery_and_preserves_both_snapshots(self):
        recent = (dt.date.today() - dt.timedelta(days=100)).isoformat()
        with closing(get_conn(self.vault)) as conn, conn:
            conn.executemany('INSERT INTO query_cache(query_hash,vector,at,model_id) VALUES (?,?,?,?)',
                             [('older', b'abcd', '2001-01-01', 'local'), ('recent', b'efgh', recent, 'local')])
        operation = maintain.cleanup_rows(self.vault, {'cache': 365}, apply=True)['operation']
        plan = maintain.cleanup_rows(self.vault, {'cache': 30}, apply=False)['plan']
        before = self.note.read_bytes()
        results = self.start_pair(_restore, (operation, self.entered, self.release), _cleanup, (plan, self.waiting))
        self.assertEqual(results, ('restored', 'conflict'))
        self.assertEqual(recovery.recover(self.vault, operation, confirm=True)['status'], 'restored')
        with closing(get_conn(self.vault)) as conn:
            self.assertEqual(dict(conn.execute('SELECT query_hash,vector FROM query_cache')),
                             {'older': b'abcd', 'recent': b'efgh'})
        for reverse in (False, True):
            self.assertTrue(maintain._snapshot_path(self.vault, operation, reverse).is_file())
        self.assertEqual(self.note.read_bytes(), before)
        self.assert_settled([])

    def test_retry_claim_is_single_flight_and_rechecked_after_restart(self):
        payload = {'name': NAME, 'version': 'one', 'stage': 'receipt'}
        key = tasks.idempotency_key('submit:receipt', payload)
        tasks.record_failure(self.vault, 'submit:receipt', payload, 'transient', 'pending', now=1)
        args = (payload, self.entered, self.release, key)
        owner = self.start_agent(self.vault, _retry, *args)
        try:
            self.assertTrue(self.entered.wait(10))
            self.assertEqual(self.finish_agent(self.start_agent(self.vault, _retry, *args)), 'busy')
            self.assertEqual(taskqueue.load(self.vault)['items'][key]['status'], tasks.RETRYABLE)
        finally:
            self.release.set()
        self.assertEqual(self.finish_agent(owner), 'ok')
        self.assertEqual(self.finish_agent(self.start_agent(self.vault, _retry, *args)), 'already_done')
        self.assertEqual(taskqueue.load(self.vault)['items'][key]['status'], tasks.DONE)
        self.assert_settled(['submit'])
