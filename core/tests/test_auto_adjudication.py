from __future__ import annotations

import datetime as dt
import hashlib
import json
import unittest
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup
from unified_memory.app.govern import adjudication, decide, decision_tx, queue
from unified_memory.app.lifecycle import progress
from unified_memory.app.maintain.conflict_scan import SCAN_SOURCE
from unified_memory.app.retrieve import pipeline
from unified_memory.domain.conflict import entry_key
from unified_memory.domain.facts import active_fact_lines
from unified_memory.domain.markdown import write_stamp
from unified_memory.domain.policy import ADJUDICATED_FILE
from unified_memory.infra.schedule import mark_schedule_run
from unified_memory.infra.store import audit_rows, get_conn
from unified_memory.infra.vault import canonical_dir, canonical_path, read_maybe, situation_dir


NOW = dt.datetime(2026, 12, 28, 9)
OLD = '【项目：甲】同步端口：8443（自2026-12-01起）'
NEW = '【项目：甲】同步端口改为 9443（自2026-12-21起）'
OTHER = '【项目：乙】同步端口：9443（自2026-12-21起）'


class AutoAdjudicationTest(unittest.TestCase):
    def test_restatements_wrong_version_and_scores_do_not_supply_independent_proof(self):
        self.enqueue()
        self.evidence('revision.md', '来源：原始记录', f'原件：{OLD}', f'更正：{OLD} → {NEW}')
        self.evidence('copy.md', '来源：原始记录', f'实测：{NEW}', '模型评分：100')
        self.evidence('wrong.md', f'实测：{OTHER}')
        self.evidence('stale.md', '来源版本：' + '0' * 64, f'实测：{NEW}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertIn('独立实测', self.audits()[0]['detail'])
        self.evidence('copy.md', '来源：原始记录', f'实测：{NEW}', '模型评分：99')
        self.assertEqual(self.consume(hours=1)['checked'], 0)
        version = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.evidence('stale.md', '来源版本：' + version, f'实测：{NEW}')
        self.assertEqual(self.consume(hours=2)['用新'], 1)
        self.assertEqual(self.consume(hours=3)['checked'], 0)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [NEW])

    def test_single_fact_only_wakes_on_its_evidence_not_deadlines_or_technical_state(self):
        from unified_memory import promoter
        fact = '【项目：甲】上传端口：8011（自2026-12-01起）'
        self.note.write_text('', encoding='utf-8')
        self.source.write_text(f'- 【待证】{fact}\n', encoding='utf-8')
        promoter.auto_promote_outcome(self.vault)
        first = self.consume()
        self.assertEqual(first['fact_reviews'][0]['status'], 'held')
        self.assertFalse(first['tasks'])
        self.assertFalse(queue.read_conflicts(self.vault))
        self.evidence('other.md', f'原件：{OTHER}')
        self.assertEqual(self.consume(days=8)['checked'], 0)
        self.evidence('one.md', f'原件：{fact}', f'实测：{fact}')
        self.assertEqual(self.consume(days=9)['fact_reviews'][0]['status'], 'held')
        self.assertEqual(self.consume(days=60)['checked'], 0)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [])
        self.evidence('two.md', f'实测：{fact}')
        self.assertTrue(adjudication.adjudication_due(self.vault, NOW + dt.timedelta(days=61)))
        with patch.object(adjudication, 'record_audit', return_value=False), self.assertRaises(OSError):
            self.consume(days=61)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [])
        self.assertEqual(self.consume(days=61)['fact_reviews'][0]['status'], 'settled')
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [fact])
        self.assertFalse(list(queue.pending_facts(self.vault)))
        self.assertEqual(self.consume(days=62)['checked'], 0)
        self.assertEqual(promoter.auto_promote(self.vault, verbose=False), 0)
        self.assertFalse(self.source.exists())

    def test_technical_quarantine_is_not_a_fact_review(self):
        from unified_memory.app.lifecycle import tasks
        from unified_memory.infra import taskqueue
        payload = {'stage': 'receipt', 'version': 'old', 'name': 'missing.md'}
        tasks.record_failure(self.vault, 'submit:receipt', payload, 'transient', 'missing')
        data = taskqueue.load(self.vault)
        for item in data['items'].values():
            item['status'] = tasks.QUARANTINED
        taskqueue.save(self.vault, data)
        self.assertFalse(adjudication.adjudication_due(self.vault, NOW))
        self.assertEqual(self.consume(days=8)['checked'], 0)

    def test_failed_deferral_audit_does_not_advance_either_clock(self):
        self.enqueue()
        key = entry_key(queue.read_conflicts(self.vault)[0])
        with patch.object(adjudication, 'record_audit', return_value=False), self.assertRaises(OSError):
            self.consume()
        self.assertFalse(queue.quarantine_path(self.vault, key).exists())
        self.assertEqual(self.consume()['暂缓'], 1)
        for days in (1,):
            before = queue.quarantine_path(self.vault, key).read_bytes()
            with patch.object(adjudication, 'record_audit', return_value=False), self.assertRaises(OSError):
                self.consume(days=days)
            self.assertEqual(queue.quarantine_path(self.vault, key).read_bytes(), before)
            self.assertEqual(self.consume(days=days)['暂缓'], 1)
        self.assertEqual(self.consume(days=7)['保留旧'], 1)
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertEqual(self.consume(days=30)['checked'], 0)

    def test_keep_audit_interruption_cannot_dequeue_or_archive(self):
        self.enqueue()
        self.evidence('current.md', f'原件：{OLD}')
        self.evidence('withdrawn.md', f'撤回：{NEW}')
        with patch.object(decide, '_record_decision_audit', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.consume()
        self.assertTrue(self.source.is_file())
        self.assertEqual(queue.disputed_facts(self.vault), {NEW, OLD})
        self.assertNotIn('裁决：', read_maybe(self.log))
        self.assertEqual(self.consume()['保留旧'], 1)
        self.assertEqual(len(self.audits()), 1)

    def test_final_keep_recovers_after_audit_interruption(self):
        self.enqueue()
        key = entry_key(queue.read_conflicts(self.vault)[0])
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(self.consume(days=1)['暂缓'], 1)
        with patch.object(decide, '_record_decision_audit', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.consume(days=7)
        self.assertTrue(self.source.is_file())
        self.assertEqual(queue.disputed_facts(self.vault), {NEW, OLD})
        self.assertNotIn('裁决：', read_maybe(self.log))
        pending = decision_tx.load_decision(self.vault, key)
        self.assertEqual(pending['stage'], 'prepared')
        self.assertIs(pending['verification']['fallback'], True)
        self.assertTrue(decision_tx.recovery_version(pending))
        self.assertTrue(adjudication.adjudication_due(self.vault, NOW + dt.timedelta(days=8)))
        self.assertEqual(self.consume(days=8)['保留旧'], 1)
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertIsNone(decision_tx.load_decision(self.vault, key))
        self.assertFalse(self.source.exists())
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertEqual(read_maybe(self.log).count('裁决：保留旧'), 1)
        self.assertEqual([row['action'] for row in self.audits()].count('decide:保留旧'), 1)
        self.assertEqual(self.consume(days=9)['checked'], 0)

    def test_restart_after_write_checks_original_and_receipts_before_finishing(self):
        self.enqueue()
        self.correction()
        with patch.object(decide, '_record_decision_audit', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.consume()
        written = self.note.read_bytes()
        self.assertEqual(queue.disputed_facts(self.vault), {NEW, OLD})
        self.evidence('probe.md', f'实测：{OLD}')
        with self.assertRaisesRegex(RuntimeError, 'receipts'):
            self.consume(hours=1)
        self.assertEqual(self.note.read_bytes(), written)
        self.correction()
        original = self.source.read_bytes()
        self.source.write_text('- changed submission\n', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'source'):
            self.consume(hours=2)
        self.assertEqual(queue.disputed_facts(self.vault), {NEW, OLD})
        self.source.write_bytes(original)
        self.assertEqual(self.consume(hours=3)['用新'], 1)
        self.assertEqual(self.note.read_bytes(), written)
        self.assertEqual(len(self.audits()), 1)
        self.assertEqual(read_maybe(self.log).count('裁决：用新'), 1)

    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.note = canonical_path(self.vault, 'env')
        self.note.write_text(f'- {OLD}{write_stamp("prior.md", "2026-12-01")} ^c-0123456789abcdef\n',
                             encoding='utf-8')
        self.source = canonical_dir(self.vault) / 'Agent提交区' / 'revision.md'
        self.source.write_text(f'- {NEW}\n', encoding='utf-8')
        self.originals = situation_dir(self.vault) / '裁决证据'
        self.originals.mkdir()
        self.log = situation_dir(self.vault) / ADJUDICATED_FILE
        self.enterContext(patch.object(pipeline.embed, 'embed_query_cached', return_value=None))

    def evidence(self, name, *lines):
        (self.originals / name).write_text(''.join(f'- {line}\n' for line in lines), encoding='utf-8')

    def enqueue(self, new=NEW):
        self.source.write_text(f'- {new}\n', encoding='utf-8')
        queue.append_conflict(self.vault, new, OLD, self.source.name, 'env')

    def consume(self, **delta):
        return adjudication.consume_conflicts(self.vault, NOW + dt.timedelta(**delta))

    def audits(self):
        return [row for row in audit_rows(self.vault) if row['action'].startswith('decide:')]

    def correction(self):
        self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {NEW}')
        self.evidence('probe.md', f'实测：{NEW}')

    def test_clear_correction_through_automatic_promotion_and_catchup(self):
        self.correction()
        report = catchup.run(self.vault, NOW, config={})
        self.assertEqual(report['jobs']['promote']['conflicts'], 1)
        self.assertEqual(report['jobs']['adjudicate']['用新'], 1)
        receipt, = report['jobs']['adjudicate']['tasks']
        self.assertEqual((receipt['stage'], receipt['status'], receipt['choice']), ('adjudicate', 'settled', '用新'))
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [NEW])
        self.assertIn(OLD, read_maybe(self.note).partition('## 已取代')[2])
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertFalse(self.source.exists())
        self.assertIn('裁决：用新', read_maybe(self.log))
        self.assertIn('明确更正', self.audits()[0]['detail'])
        self.assertIn('新=100', self.audits()[0]['detail'])
        conn = get_conn(self.vault)
        try:
            rows = conn.execute('SELECT text, valid_from, valid_to FROM claims').fetchall()
            windows = {row['text']: (row['valid_from'], row['valid_to']) for row in rows}
            self.assertEqual(windows[OLD][1], '2026-12-21')
            self.assertEqual(windows[NEW][0], '2026-12-21')
            self.assertEqual(conn.execute("SELECT count(*) FROM links WHERE kind='supersedes'").fetchone()[0], 1)
        finally:
            conn.close()

    def test_replayed_correction_preserves_history_and_single_decision(self):
        self.correction()
        original = self.source.read_bytes()
        first = catchup.run(self.vault, NOW, config={})['jobs']
        self.assertEqual(first['adjudicate']['用新'], 1)
        self.assertFalse(self.source.exists())
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [NEW])
        self.assertIn(OLD, read_maybe(self.note).partition('## 已取代')[2])
        note, log = self.note.read_bytes(), self.log.read_bytes()

        self.source.write_bytes(original)
        replay = catchup.run(self.vault, NOW + dt.timedelta(days=1), config={})['jobs']
        self.assertEqual(replay['promote']['promoted'], 0)
        self.assertFalse(self.source.exists())
        self.assertEqual(replay['adjudicate']['tasks'], [])
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertEqual(self.note.read_bytes(), note)
        self.assertEqual(self.log.read_bytes(), log)
        self.assertEqual([row['action'] for row in self.audits()], ['decide:用新'])

    def test_dispute_after_prepare_blocks_both_recheck_and_fresh_recall(self):
        proposal = pipeline.hybrid_search(self.vault, '同步端口', automatic=True)['proposal']
        self.assertEqual(len(proposal['items']), 1)
        self.enqueue()
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertNotIn('8443', pipeline.recheck_recall(self.vault, json.dumps(proposal)))
        fresh = pipeline.hybrid_search(self.vault, '同步端口', automatic=True)
        self.assertEqual(fresh['proposal']['items'], [])
        self.assertIn(OLD, self.note.read_text(encoding='utf-8'))

    def test_weak_scoped_facts_do_not_dispute_an_unrelated_attribute(self):
        from unified_memory.app.govern.promote import auto_promote_outcome

        font = '【项目：乙】封面字体：宋体（自2026-12-01起）'
        port = '【项目：甲】上传端口：8011（自2026-12-01起）'
        self.source.write_text(f'- 【待证】{font}\n- 【低置信】{port}\n', encoding='utf-8')
        for _ in range(2):
            result = auto_promote_outcome(self.vault)
            self.assertEqual((result['conflicts'], result['quarantined'], result['promoted']), (0, 2, []))
            self.assertEqual(queue.read_conflicts(self.vault), [])
            self.assertNotIn(OLD, queue.disputed_facts(self.vault))
            self.assertCountEqual([item['key'] for item in queue.pending_facts(self.vault)],
                                  [queue.fact_key(font), queue.fact_key(port)])
            self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])

    def test_weak_same_attribute_still_queues_one_real_conflict(self):
        from unified_memory.app.govern.promote import auto_promote_outcome

        self.source.write_text(f'- 【待证】{NEW}\n', encoding='utf-8')
        for _ in range(2):
            result = auto_promote_outcome(self.vault)
            self.assertEqual((result['conflicts'], result['promoted']), (1, []))
            pending, = queue.read_conflicts(self.vault)
            self.assertEqual((pending['新'], pending['旧']), (NEW, OLD))
            self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])

    def test_low_confidence_blocks_both_sides_without_settling_or_reinforcement(self):
        other = canonical_path(self.vault, 'rules')
        other.write_text(f'- {NEW}\n- 同步端口维护手册\n', encoding='utf-8')
        original = self.source.read_bytes()
        with patch.object(pipeline, 'record_access'):
            before = pipeline.hybrid_search(self.vault, '同步端口', limit=10)['results']
        self.assertCountEqual([hit['line'] for hit in before], [OLD, NEW, '同步端口维护手册'])

        jobs = catchup.run(self.vault, NOW, config={})['jobs']
        self.assertEqual(jobs['promote']['conflicts'], 1)
        receipt, = jobs['adjudicate']['tasks']
        self.assertEqual((receipt['status'], receipt['choice']), ('held', '暂缓'))
        self.assertFalse(catchup.due(self.vault, NOW + dt.timedelta(hours=23))['adjudicate'])
        pending, = queue.read_conflicts(self.vault)
        self.assertTrue(queue.quarantine_path(self.vault, entry_key(pending)).is_file())
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertNotIn('裁决：', read_maybe(self.log))
        audit, = self.audits()
        self.assertEqual(audit['action'], 'decide:暂缓')
        self.assertIn('旧=', audit['detail'])
        for limit in (1, 10):
            with self.subTest(limit=limit), patch.object(pipeline, 'record_access') as access:
                hits = pipeline.hybrid_search(self.vault, '同步端口', limit=limit)['results']
                self.assertEqual([hit['line'] for hit in hits], ['同步端口维护手册'])
                access.assert_called_once_with(self.vault, [hits[0]['id']])

    def test_receipt_tracks_evidence_not_review_day_or_deferred_completion(self):
        self.enqueue()
        conflict = entry_key(queue.read_conflicts(self.vault)[0])
        held, = self.consume()['tasks']
        self.assertEqual(held, {**progress.task(self.vault, 'adjudicate', conflict, held['version'], 'held'),
                                'choice': '暂缓'})
        self.assertEqual(self.consume(hours=23)['tasks'], [])
        self.assertEqual(self.consume(hours=24)['tasks'], [held])
        self.correction()
        settled, = self.consume(hours=25)['tasks']
        self.assertEqual((settled['status'], settled['choice']), ('settled', '用新'))
        self.assertEqual(settled['object'], held['object'])
        self.assertNotEqual(settled['version'], held['version'])
        self.assertNotEqual(settled['operation'], held['operation'])
        self.assertEqual(self.consume(hours=26)['tasks'], [])

    def test_review_clock_dormancy_and_immediate_new_evidence(self):
        self.enqueue()
        self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {NEW}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(self.consume(hours=24)['暂缓'], 1)
        self.assertEqual(self.consume(days=6)['checked'], 0)
        self.assertEqual(self.consume(days=7)['保留旧'], 1)
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertEqual(self.consume(days=30)['checked'], 0)
        self.assertEqual(len(self.audits()), 3)
        self.assertFalse(self.source.exists())

    def test_distinct_verified_projects_coexist(self):
        self.enqueue(OTHER)
        self.evidence('records.md', f'原件：{OLD}', f'原件：{OTHER}')
        self.assertEqual(self.consume()['并存'], 1)
        self.assertCountEqual(active_fact_lines(read_maybe(self.note)), [OLD, OTHER])
        self.assertNotIn('## 已取代', read_maybe(self.note))
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertIn('范围', self.audits()[0]['detail'])

    def test_same_scope_wins_over_an_earlier_lookalike_and_does_not_quarantine_it(self):
        unrelated = OLD.replace('项目：甲', '项目：乙')
        self.note.write_text(f'- {unrelated}\n' + read_maybe(self.note), encoding='utf-8')
        self.correction()
        report = catchup.run(self.vault, NOW, config={})
        self.assertEqual(report['jobs']['adjudicate']['用新'], 1)
        self.assertCountEqual(active_fact_lines(read_maybe(self.note)), [unrelated, NEW])
        self.assertEqual(queue.disputed_facts(self.vault), set())

    def test_keep_requires_counterevidence_not_just_a_weak_submission(self):
        self.enqueue()
        self.evidence('current.md', f'原件：{OLD}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.evidence('withdrawal.md', f'撤回：{NEW}')
        self.assertEqual(self.consume(minutes=1)['保留旧'], 1)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertEqual(queue.read_conflicts(self.vault), [])

    def test_same_source_measurement_and_advice_are_not_independent_verification(self):
        self.enqueue()
        self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {NEW}', f'实测：{NEW}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertIn('新=90', self.audits()[0]['detail'])
        entry = queue.read_conflicts(self.vault)[0]
        queue.record_advice(self.vault, entry, '用新', '建议采用')
        self.assertEqual(self.consume(minutes=1)['checked'], 0)
        queue.append_conflict(self.vault, NEW, OLD, self.source.name, 'env', extra={'证据': '新增线索'})
        self.assertEqual(self.consume(minutes=2)['暂缓'], 1)
        self.assertEqual(len(queue.read_conflicts(self.vault)), 1)
        self.assertIn('新证据', self.audits()[0]['detail'])
        self.assertEqual(self.consume(hours=24)['暂缓'], 1)

    def test_contradictory_observations_block_strong_correction(self):
        self.enqueue()
        self.correction()
        self.evidence('second-probe.md', f'实测：{OLD}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertIn('反证', self.audits()[0]['detail'])

    def test_no_time_overlap_or_scope_proof_even_with_strong_receipts(self):
        for new in (NEW.replace('2026-12-21', '2027-01-01'), NEW.replace('项目：甲', '全局'),
                    NEW.replace('2026-12-21起', '2026-12-02起至2026-12-24止'),
                    NEW.replace('（自2026-12-21起）', '')):
            with self.subTest(new=new):
                self.enqueue(new)
                self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {new}')
                self.evidence('probe.md', f'实测：{new}')
                self.assertGreater(self.consume()['暂缓'], 0)
                self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
                queue.remove_conflict(self.vault, queue.read_conflicts(self.vault)[0])

    def test_future_effective_date_wakes_dormant_item(self):
        future = NEW.replace('2026-12-21', '2027-01-12')
        self.enqueue(future)
        self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {future}')
        self.evidence('probe.md', f'实测：{future}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(self.consume(days=1)['暂缓'], 1)
        self.assertEqual(self.consume(days=7)['暂缓'], 1)
        self.assertEqual(self.consume(days=14)['checked'], 0)
        self.assertEqual(self.consume(days=15)['用新'], 1)

    def test_final_review_defers_expired_or_undated_submission(self):
        for new in (NEW.replace('2026-12-21起', '2026-12-21起至2026-12-31止'),
                    NEW.replace('（自2026-12-21起）', '')):
            with self.subTest(new=new):
                self.enqueue(new)
                self.assertEqual(self.consume()['暂缓'], 1)
                result = self.consume(days=7)
                self.assertEqual(result['暂缓'], 1)
                self.assertEqual(result['并存'], 0)
                self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
                self.assertEqual(queue.disputed_facts(self.vault), {new, OLD})
                self.assertTrue(self.source.is_file())
                queue.remove_conflict(self.vault, queue.read_conflicts(self.vault)[0])

    def test_final_review_defers_withdrawals_on_either_side(self):
        self.enqueue()
        self.evidence('withdrawal.md', f'撤回：{OLD}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(self.consume(days=7)['暂缓'], 1)
        self.evidence('withdrawal.md', f'撤回：{NEW}')
        self.assertEqual(self.consume(days=8)['暂缓'], 1)
        self.assertEqual(queue.disputed_facts(self.vault), {OLD, NEW})

    def test_final_fallback_keeps_old_when_scope_is_still_ambiguous(self):
        new = NEW.replace('项目：甲', '全局')
        self.enqueue(new)
        self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {new}')
        self.evidence('probe.md', f'实测：{new}')
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(self.consume(days=1)['暂缓'], 1)
        self.assertEqual(self.consume(days=7)['保留旧'], 1)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertEqual(queue.read_conflicts(self.vault), [])
        self.assertIn('decide:保留旧', [row['action'] for row in self.audits()])

    def test_expired_scanned_new_line_cannot_replace_current_old_value(self):
        other = canonical_path(self.vault, 'rules')
        stamp = '（写入 2026-12-21｜来源：previous.md｜有效至 2026-12-28）'
        other.write_text(f'- {NEW}{stamp}\n', encoding='utf-8')
        queue.append_conflict(self.vault, NEW, OLD, SCAN_SOURCE, other.name, self.note.name)
        self.correction()
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertEqual(self.consume(days=7)['暂缓'], 1)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertEqual(queue.disputed_facts(self.vault), {OLD, NEW})
        self.assertIn('新行已经过期', self.audits()[0]['detail'])

    def test_final_fallback_rechecks_old_line_replaced_earlier_in_batch(self):
        self.enqueue()
        alternative = NEW.replace('9443', '7443')
        source = self.source.with_name('alternative.md')
        source.write_text(f'- {alternative}\n', encoding='utf-8')
        queue.append_conflict(self.vault, alternative, OLD, source.name, 'env')
        self.assertEqual(self.consume()['暂缓'], 2)
        first, second = queue.read_conflicts(self.vault)
        replacement = first['新']
        self.evidence('revision.md', f'原件：{OLD}', f'更正：{OLD} → {replacement}')
        self.evidence('probe.md', f'实测：{replacement}')
        with self.assertRaisesRegex(RuntimeError, 'evidence changed before commit'):
            self.consume(days=7)
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [replacement])
        self.assertEqual(self.consume(days=7)['暂缓'], 1)
        self.assertEqual(queue.disputed_facts(self.vault), {OLD, second['新']})
        self.assertNotIn('裁决：保留旧', read_maybe(self.log))

    def test_source_edit_during_prepare_does_not_commit_stale_revision(self):
        self.enqueue()
        self.correction()
        save = decision_tx.save_decision

        def edit_on_prepare(vault, tx):
            save(vault, tx)
            if tx['stage'] == 'prepared':
                self.source.write_text('- 新版原稿\n', encoding='utf-8')

        with patch.object(decision_tx, 'save_decision', side_effect=edit_on_prepare):
            with self.assertRaisesRegex(RuntimeError, 'evidence'):
                self.consume()
        self.assertEqual(active_fact_lines(read_maybe(self.note)), [OLD])
        self.assertEqual(self.consume()['暂缓'], 1)
        self.assertIn('新版原稿', read_maybe(self.source))
        self.assertEqual(len(queue.read_conflicts(self.vault)), 1)

    def test_same_day_event_check_is_read_only_and_failure_retries(self):
        for job in ('promote', 'forget', 'drift'):
            mark_schedule_run(self.vault, job, day=NOW.date().isoformat())
        self.enqueue()
        before = {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()}
        self.assertTrue(catchup.due(self.vault, NOW)['adjudicate'])
        self.assertEqual(before, {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()})
        with patch.object(adjudication, 'consume_conflicts', side_effect=OSError('unavailable')):
            self.assertEqual(catchup.run(self.vault, NOW, config={})['jobs']['adjudicate']['status'], 'failed')
        self.assertEqual(catchup.run(self.vault, NOW, config={})['jobs']['adjudicate']['暂缓'], 1)
        self.assertFalse(catchup.due(self.vault, NOW)['adjudicate'])
        self.correction()
        self.assertTrue(catchup.due(self.vault, NOW)['adjudicate'])
        self.assertEqual(catchup.run(self.vault, NOW, config={})['jobs']['adjudicate']['用新'], 1)

    def test_deferred_conflict_is_not_recorded_as_a_failed_repair(self):
        self.enqueue()
        report = catchup.run(self.vault, NOW, config={})
        self.assertEqual(report['jobs']['adjudicate']['暂缓'], 1)
        rows = audit_rows(self.vault)
        self.assertEqual([r for r in rows if r['action'] == 'repair' and r['reason_code'] == 'recheck_failed'], [])
        self.assertTrue(any(r['action'] == 'decide:暂缓' for r in rows))

    def test_resume_after_dequeue_does_not_repeat_the_decision(self):
        self.enqueue()
        self.correction()
        key = entry_key(queue.read_conflicts(self.vault)[0])
        with patch.object(decide, 'archive_settled_source', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.consume()
        self.assertEqual(queue.read_conflicts(self.vault), [])
        pending = decision_tx.load_decision(self.vault, key)
        self.assertEqual(pending['stage'], 'dequeued')
        resumed = self.consume()
        self.assertEqual(resumed['用新'], 1)
        expected = progress.task(self.vault, 'adjudicate', key, pending['verification']['version'], 'settled')
        self.assertEqual(resumed['tasks'], [{**expected, 'choice': '用新'}])
        self.assertEqual(self.consume()['tasks'], [])
        self.assertIsNone(decision_tx.load_decision(self.vault, key))
        self.assertFalse(self.source.exists())
        self.assertEqual(len(self.audits()), 1)
        self.assertEqual(read_maybe(self.log).count('裁决：用新'), 1)
