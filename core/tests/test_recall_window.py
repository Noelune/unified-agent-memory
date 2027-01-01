import datetime as dt
import json
import os
import unittest
from contextlib import closing
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.retrieve import pipeline
from unified_memory.infra import taskqueue
from unified_memory.infra.store import audit, readonly, schema, update_index
from unified_memory.infra.vault import canonical_path


class RecallWindowTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.end = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(hours=2)
        self.start = self.end - dt.timedelta(hours=24)
        self.enterContext(patch.object(pipeline.embed, 'configured', return_value=False))

    def trace(self, request='a', agent='b', at=None):
        return {'scopeId': taskqueue.vault_tag(self.vault), 'agentId': agent * 64, 'requestId': request * 64,
                'startedAt': (at or self.start).isoformat()}

    def stages(self, trace, *stages, at=None):
        for stage in stages:
            self.assertTrue(audit.record_recall(self.vault, trace, stage, at=at or self.end))

    def read(self, *, end=None, full=False, as_of=None):
        with closing(readonly.open_readonly(self.vault)) as conn:
            conn.execute('BEGIN')
            if full:
                since = (self.start - dt.timedelta(hours=2)).isoformat()
                with patch.object(readonly, '_activity_range', return_value={'activity_covered_since': since}):
                    return readonly.recall_window(conn, self.vault, end or self.end, observed_since=since, as_of=as_of)
            return readonly.recall_window(conn, self.vault, end or self.end, as_of=as_of)

    def test_half_open_dedup_same_request_for_different_agents_and_late_confirmation(self):
        first = self.trace()
        self.stages(first, 'initiated', 'normal', 'admitted', 'offered')
        self.stages(self.trace(at=self.start + dt.timedelta(minutes=3)), 'initiated', 'normal')
        self.stages(self.trace(agent='c'), 'initiated', 'normal', 'no_candidates')
        self.stages(self.trace('d', at=self.start - dt.timedelta(milliseconds=1)), 'initiated', 'degraded')
        self.stages(self.trace('e', at=self.end), 'initiated', 'normal', 'blocked')
        late = self.end + dt.timedelta(minutes=30)
        self.stages(first, 'confirmed', 'confirmed', at=late)
        partial = self.read()
        self.assertEqual((partial['initiated'], partial['injected'], partial['degraded']), (2, None, None))
        self.assertEqual((partial['coverage'], partial['unit']), ('partial', 'requests'))
        observed = self.read(full=True, as_of=late)
        self.assertEqual((observed['initiated'], observed['injected'], observed['degraded']), (2, 1, False))
        self.assertEqual(dt.datetime.fromisoformat(observed['from']), self.start)
        self.assertEqual(dt.datetime.fromisoformat(observed['to']), self.end)
        following = self.read(end=self.end + dt.timedelta(days=1), full=True)
        self.assertEqual((following['initiated'], following['injected']), (1, 0))
        self.assertTrue(audit.audit_verify(self.vault)[0])

    def test_host_feedback_deduplicates_within_request_and_source_and_stays_in_original_window(self):
        trace = self.trace()
        self.stages(trace, 'initiated', 'normal', 'admitted', 'offered')
        feedback = {'adopted': True, 'injectedSources': ['canonical', 'knowledge', 'canonical']}
        with patch.dict(os.environ, {'UNIFIED_MEMORY_RECALL_FEEDBACK': json.dumps(feedback)}):
            for _ in range(2):
                self.assertTrue(audit.record_host_receipt(self.vault, trace, 'confirmed'))
            self.assertFalse(audit.record_host_receipt(self.vault, {**trace, 'scopeId': 'other'}, 'confirmed'))
            self.assertTrue(audit.record_host_receipt(self.vault, self.trace('c'), 'confirmed'))
        self.assertIsNone(self.read(full=True)['adopted'])
        result = self.read(full=True, as_of=dt.datetime.now(dt.timezone.utc))
        self.assertEqual((result['initiated'], result['injected'], result['adopted']), (1, 1, 1))
        self.assertEqual((result['feedbackRequests'], result['feedbackCoverage']), (1, 1))
        self.assertEqual(result['bySource'], [{'category': 'canonical', 'injected': 1},
                                              {'category': 'knowledge', 'injected': 1}])
        following = self.read(full=True, end=self.end + dt.timedelta(days=1))
        self.assertIsNone(following['adopted'])
        self.assertIsNone(following['feedbackCoverage'])
        self.assertIsNone(following['bySource'])
        self.assertTrue(audit.audit_verify(self.vault)[0])

    def test_negative_feedback_covers_a_request_but_missing_feedback_is_not_a_negative(self):
        self.stages(self.trace(), 'initiated', 'admitted', 'confirmed', 'not_adopted', 'not_adopted')
        negative = self.read(full=True)
        self.assertEqual((negative['adopted'], negative['feedbackCoverage']), (0, 1))
        self.assertIsNone(negative['bySource'])
        self.stages(self.trace('c'), 'initiated', 'admitted', 'confirmed')
        mixed = self.read(full=True)
        self.assertIsNone(mixed['adopted'])
        self.assertEqual(mixed['feedbackCoverage'], 0.5)
        self.assertIsNone(self.read()['feedbackCoverage'])
        self.stages(self.trace('d'), 'initiated', 'admitted', 'offered')
        unresolved = self.read(full=True)
        self.assertIsNone(unresolved['injected'])
        self.assertIsNone(unresolved['feedbackCoverage'])

    def test_unattributed_conflicting_and_out_of_order_feedback_never_prove_adoption(self):
        self.stages(self.trace(), 'initiated', 'admitted', 'adopted', 'source:canonical', 'confirmed')
        self.stages(self.trace('c'), 'initiated', 'admitted', 'confirmed', 'not_adopted', 'adopted')
        self.stages(self.trace(agent='d'), 'initiated', 'admitted', 'rejected', 'adopted')
        result = self.read(full=True)
        self.assertEqual(result['injected'], 2)
        for field in ('adopted', 'feedbackRequests', 'feedbackCoverage', 'bySource'):
            self.assertIsNone(result[field])
        with patch.dict(os.environ, {'UNIFIED_MEMORY_RECALL_FEEDBACK': json.dumps(
                {'adopted': True, 'injectedSources': ['unlisted/path']})}):
            self.assertFalse(audit.record_host_receipt(self.vault, self.trace(), 'confirmed'))
        self.assertNotIn('unlisted/path', json.dumps(audit.audit_rows(self.vault)))

    def test_no_candidates_blocked_and_rejection_are_not_unknown_delivery(self):
        for request, outcome in [('a', 'no_candidates'), ('b', 'blocked'), ('c', 'rejected')]:
            self.stages(self.trace(request), 'initiated', 'normal', outcome)
        verified = self.read(full=True)
        self.assertEqual((verified['initiated'], verified['injected'], verified['degraded']), (3, 0, False))
        self.stages(self.trace('d'), 'initiated', 'normal', 'confirmed')
        self.assertIsNone(self.read()['injected'])
        self.stages(self.trace('e'), 'initiated', 'host_failed')
        self.assertTrue(self.read()['degraded'])

    def test_empty_requires_coverage_and_degradation_requires_an_applicable_request(self):
        update_index(self.vault)
        self.assertIsNone(self.read())
        measured = self.read(full=True)
        self.assertEqual((measured['initiated'], measured['injected'], measured['degraded']), (0, 0, None))
        self.stages(self.trace(), 'initiated')
        gap = self.read(full=True)
        self.assertIsNone(gap['degraded'])
        self.assertIsNone(gap['injected'])

    def test_coverage_break_cannot_turn_unknown_into_no_fallback(self):
        self.stages(self.trace(), 'initiated', 'normal', 'no_candidates')
        with closing(schema.get_conn(self.vault)) as conn:
            conn.execute("DELETE FROM audit WHERE action='recall:normal'")
            conn.commit()
        with closing(readonly.open_readonly(self.vault)) as conn:
            result = readonly.recall_window(conn, self.vault, self.end, observed_since=self.start.isoformat())
        self.assertEqual(result['coverage'], 'partial')
        self.assertIsNone(result['degraded'])

    def test_manual_and_check_mode_do_not_record_and_actual_fallback_is_scoped(self):
        note = canonical_path(self.vault, 'ui')
        note.write_text('- violet meadow\n', encoding='utf-8')
        trace = self.trace(at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1))
        with patch.dict(os.environ, {'UNIFIED_MEMORY_RECALL_MODE': 'check',
                                     'UNIFIED_MEMORY_RECALL_TRACE': json.dumps(trace)}):
            pipeline.hybrid_search(self.vault, 'violet', automatic=True)
            self.assertIsNone(readonly.index_snapshot(self.vault)['recall_window'])
            os.environ['UNIFIED_MEMORY_RECALL_MODE'] = 'write'
            pipeline.hybrid_search(self.vault, 'violet')
            self.assertIsNone(readonly.index_snapshot(self.vault)['recall_window'])
            proposal = pipeline.hybrid_search(self.vault, 'violet', automatic=True)['proposal']
            self.assertTrue(proposal['observed'])
            self.assertTrue(proposal['items'])
            rendered = pipeline.recheck_recall(self.vault, json.dumps(proposal))
            self.assertIn('violet meadow', rendered)
        result = readonly.index_snapshot(self.vault)['recall_window']
        self.assertEqual((result['initiated'], result['injected'], result['degraded']), (1, None, True))
        rows = [row for row in audit.audit_rows(self.vault) if row['action'].startswith('recall:')]
        self.assertNotIn('violet', json.dumps(rows))
        self.assertIn('lexical_only', [row['detail'] for row in rows])
        self.assertIn('recall:admitted', [row['action'] for row in rows])
        self.assertNotIn('recall:confirmed', [row['action'] for row in rows])
        self.assertTrue(audit.record_host_receipt(self.vault, trace, 'offered'))
        feedback = {'adopted': True, 'injectedSources': ['canonical']}
        with patch.dict(os.environ, {'UNIFIED_MEMORY_RECALL_FEEDBACK': json.dumps(feedback)}):
            self.assertTrue(audit.record_host_receipt(self.vault, trace, 'confirmed'))
        actions = [row['action'] for row in audit.audit_rows(self.vault)]
        self.assertEqual(actions.count('recall:confirmed'), 1)
        self.assertEqual(actions.count('recall:adopted'), 1)
        self.assertTrue(audit.audit_verify(self.vault)[0])
        self.assertFalse(audit.record_recall(self.vault, {**trace, 'scopeId': 'other'}, 'confirmed'))
        self.assertFalse(audit.record_recall(self.vault, {**trace, 'extra': 'text'}, 'initiated'))
        self.assertFalse(audit.record_recall(self.vault, trace, 'degraded', 'arbitrary text'))
        self.assertTrue(all(dt.datetime.fromisoformat(row['occurred_at']).tzinfo for row in rows))

    def test_empty_vector_results_do_not_prove_a_runtime_fallback(self):
        with patch.object(pipeline.embed, 'configured', return_value=True), \
                patch.object(pipeline.embed, 'circuit_open', return_value=False), \
                patch.object(pipeline.embed, 'embed_query_cached', return_value=[1.0]), \
                patch.object(pipeline.embed, 'vector_search', return_value=[]), \
                patch.object(pipeline.graph_mod, 'expand_search', return_value=[]):
            self.assertNotIn('fallback', pipeline.hybrid_search(self.vault, 'violet', automatic=True))
