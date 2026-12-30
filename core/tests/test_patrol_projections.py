"""End-to-end projection convergence on disposable vaults, with a local provider stub."""
import datetime as dt
import io
import json
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup
from unified_memory.app import system
from unified_memory.app.govern import queue
from unified_memory.app.maintain import dispatch, health
from unified_memory.app.retrieve import pipeline
from unified_memory.infra.providers import embed
from unified_memory.infra.schedule import mark_schedule_run
from unified_memory.infra.store import get_conn, pending_vector_rows, update_index, vector_count
from unified_memory.infra.store import search_index
from unified_memory.infra.vault import canonical_path, indexed_files


NOW = dt.datetime(2026, 12, 28, 12)


def vectors(lines):
    return [[0.25, 0.75] for _ in lines]


class PatrolProjectionsTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        for path in indexed_files(self.vault):
            path.write_text("# Facts\n", encoding="utf-8")
        for job in ("promote", "forget", "drift"):
            mark_schedule_run(self.vault, job, day=NOW.date().isoformat())
        self.note = canonical_path(self.vault, "env")
        self.configured = self.enterContext(patch.object(embed, "configured", return_value=True))
        self.open = self.enterContext(patch.object(embed, "circuit_open", return_value=False))
        self.provider = self.enterContext(patch.object(embed, "embed_texts", side_effect=vectors))

    def write(self, total):
        self.note.write_text("".join(f"- numbered entry {number}\n" for number in range(total)), encoding="utf-8")

    def inputs(self):
        return [text for call in self.provider.call_args_list for text in call.args[0]]

    def run_jobs(self, seconds=0):
        return catchup.run(self.vault, NOW + dt.timedelta(seconds=seconds), config={})["jobs"]

    def test_default_patrol_drains_more_than_one_page_and_does_not_resend(self):
        self.write(425)
        jobs = self.run_jobs()
        self.assertEqual((jobs["vectors"]["status"], jobs["vectors"]["missing"]), ("ready", 0))
        self.assertEqual(vector_count(self.vault), 425)
        self.assertEqual((jobs['vectors']['committedBatches'], jobs['vectors']['committedRows']), (14, 425))
        self.assertEqual(len(set(self.inputs())), 425)
        self.assertTrue(all(0 < len(call.args[0]) <= embed.BATCH_SIZE for call in self.provider.call_args_list))
        self.run_jobs(1)
        self.assertEqual(len(self.inputs()), 425)
        self.assertEqual(dispatch.snapshot(self.vault)["embeddings"]["coverage"], 1.0)

    def test_partial_failure_commits_batches_and_retry_only_requests_remainder(self):
        self.write(70)
        self.provider.side_effect = lambda lines: vectors(lines) if self.provider.call_count == 1 else None
        jobs = self.run_jobs()
        saved = self.inputs()[:embed.BATCH_SIZE]
        self.assertEqual(vector_count(self.vault), embed.BATCH_SIZE)
        self.assertEqual(jobs["vectors"]["missing"], 70 - embed.BATCH_SIZE)
        self.assertEqual((jobs['vectors']['committedBatches'], jobs['vectors']['committedRows']), (1, 32))
        self.assertEqual((jobs["vectors"]["status"], jobs["vectors"]["fallback"]), ("degraded", "lexical"))
        self.assertEqual(dispatch.snapshot(self.vault)["embeddings"]["reason"], "projection-failed")
        self.provider.reset_mock()
        self.provider.side_effect = vectors
        self.run_jobs(299)
        self.provider.assert_not_called()
        recovered = self.run_jobs(300)
        self.assertEqual(recovered["retry"]["ok"], 1)
        self.assertEqual(recovered["vectors"]["missing"], 0)
        self.assertEqual(recovered['vectors']['activeVersion'], jobs['vectors']['activeVersion'])
        self.assertEqual((recovered['vectors']['committedBatches'], recovered['vectors']['committedRows']), (3, 70))
        self.assertEqual(len(self.inputs()), 38)
        self.assertTrue(set(saved).isdisjoint(self.inputs()))
        self.assertEqual(vector_count(self.vault), 70)

    def test_sync_and_embed_skip_both_sides_history_expiry_and_ineligible_lines(self):
        self.note.write_text("- new side\n- old side\n- x\n- good entry\n- second entry\n"
                             "- expired entry（写入 2020-01-01｜来源：seed｜有效至 2020-01-02）\n"
                             "## 已取代\n- old revision\n", encoding="utf-8")
        queue.append_conflict(self.vault, "new side", "- old side", "test")
        with redirect_stdout(io.StringIO()) as output:
            system.cmd_sync(Namespace(limit=1, json=True))
            projection = json.loads(output.getvalue())["data"]["vectors"]
            self.assertEqual((projection["status"], projection["remaining"]), ("partial", 1))
            self.assertEqual(len(self.inputs()), 1)
            system.cmd_embed(Namespace(limit=None))
        self.assertCountEqual(self.inputs(), ["good entry", "second entry"])
        for refresh in (False, True):
            report = health.doctor(self.vault, refresh=refresh)
            self.assertEqual(report["index"]["eligibleVectors"], 2)
            self.assertEqual(report["index"]["missingVectors"], 0)
            self.assertEqual(report["embeddings"]["coverage"], 1.0)
        queue.remove_conflict(self.vault, queue.read_conflicts(self.vault)[0])
        dispatch.run(self.vault, NOW, Mock(return_value={}))
        self.assertCountEqual(self.inputs(), ["good entry", "second entry", "new side", "old side"])

    def test_dispute_excludes_existing_vectors_before_ranking_and_from_coverage(self):
        self.write(3)
        embed.embed_missing(self.vault)
        queue.append_conflict(self.vault, "numbered entry 0", "numbered entry 1", "test")
        matches = embed.vector_search(self.vault, [0.25, 0.75])
        self.assertEqual([row["line"] for row in matches], ["numbered entry 2"])
        stats = health.doctor(self.vault, refresh=False)["embeddings"]
        self.assertEqual((stats["eligible"], stats["covered"], stats["missing"]), (1, 1, 0))

    def test_no_provider_or_open_circuit_is_explicit_and_recoverable(self):
        self.write(1)
        for configured, opened, reason in ((False, False, "not-configured"), (True, True, "circuit-open")):
            self.configured.return_value = configured
            self.open.return_value = opened
            status = self.run_jobs()["vectors"]
            self.assertEqual((status["reason"], status["fallback"], status["missing"]), (reason, "lexical", 1))
            self.assertEqual(dispatch.snapshot(self.vault)["embeddings"]["reason"], reason)
            if not configured:
                self.assertIn("embedding-unavailable", [row["code"] for row in dispatch.snapshot(self.vault)["issues"]])
            self.provider.assert_not_called()
        self.open.return_value = False
        self.assertEqual(self.run_jobs(1)["vectors"]["status"], "ready")
        self.provider.assert_called_once()

    def test_interrupted_worker_resumes_at_the_first_uncommitted_batch(self):
        self.write(50)
        self.provider.side_effect = [vectors(range(embed.BATCH_SIZE)), KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.run_jobs()
        checkpoint = health.doctor(self.vault, refresh=False)['embeddings']
        self.assertEqual((checkpoint['committedBatches'], checkpoint['covered'], checkpoint['missing']), (1, 32, 18))
        first_batch = set(self.inputs()[:embed.BATCH_SIZE])
        self.provider.reset_mock()
        self.provider.side_effect = vectors
        self.assertEqual(self.run_jobs(1)["vectors"]["missing"], 0)
        self.assertEqual(len(self.inputs()), 50 - embed.BATCH_SIZE)
        self.assertTrue(first_batch.isdisjoint(self.inputs()))

    def test_fully_filtered_page_does_not_hide_later_eligible_rows(self):
        self.write(35)
        update_index(self.vault)
        rows = pending_vector_rows(self.vault, 35)
        for row in rows[:32]:
            queue.hold_fact(self.vault, row['line'], 'test', 'first')
        report = embed.embed_missing(self.vault, update=False)
        self.assertEqual((report['embedded'], report['batches']), (3, 1))
        self.assertEqual(self.inputs(), [row['line'] for row in rows[32:]])
        stats = health.doctor(self.vault, refresh=False)['embeddings']
        self.assertEqual((stats['eligible'], stats['missing'], stats['committedRows']), (3, 0, 3))

    def test_exact_pages_and_explicit_limits_measure_real_remainder(self):
        self.write(64)
        before = system._embed_projection(self.vault, 0, update=True)
        self.assertEqual((before['status'], before['remaining']), ('partial', 64))
        self.provider.assert_not_called()
        first = system._embed_projection(self.vault, 32, update=False)
        self.assertEqual((first['status'], first['remaining'], first['batches']), ('partial', 32, 1))
        last = system._embed_projection(self.vault, None, update=False)
        self.assertEqual((last['status'], last['remaining'], last['batches']), ('ready', 0, 1))
        self.assertEqual([len(call.args[0]) for call in self.provider.call_args_list], [32, 32])
        self.assertEqual(len(set(self.inputs())), 64)

    def test_timeout_restarts_from_the_committed_page_without_duplicate_requests(self):
        self.write(65)
        self.provider.side_effect = [vectors(range(32)), TimeoutError()]
        first = self.run_jobs()['vectors']
        self.assertEqual((first['reason'], first['committedBatches'], first['missing']), ('projection-failed', 1, 33))
        committed = set(self.inputs()[:32])
        self.provider.reset_mock()
        self.provider.side_effect = vectors
        resumed = self.run_jobs(300)['vectors']
        self.assertEqual((resumed['committedBatches'], resumed['covered'], resumed['missing']), (3, 65, 0))
        self.assertEqual(len(self.inputs()), 33)
        self.assertTrue(committed.isdisjoint(self.inputs()))

    def test_quarantine_during_provider_call_invalidates_old_scope(self):
        self.write(3)
        update_index(self.vault)
        original = health.doctor(self.vault, refresh=False)['embeddings']

        def hold(lines):
            queue.hold_fact(self.vault, lines[0], 'test', 'first')
            return vectors(lines)

        self.provider.side_effect = hold
        result = embed.embed_missing(self.vault, update=False)
        self.assertEqual(result['embedded'], 2)
        current = health.doctor(self.vault, refresh=False)['embeddings']
        self.assertNotEqual(original['activeVersion'], current['activeVersion'])
        self.assertEqual((current['eligible'], current['covered'], current['missing']), (2, 2, 0))
        self.assertIsNone(current['committedBatches'])
        self.assertEqual([row['line'] for row in pending_vector_rows(self.vault, 10)], self.inputs()[:1])

    def test_new_revision_rejects_inflight_vector_and_remeasures_before_resume(self):
        self.write(2)

        def revise(lines):
            with get_conn(self.vault) as conn:
                conn.execute('UPDATE memories SET version = version + 1 WHERE line = ?', (lines[0],))
            return vectors(lines)

        self.provider.side_effect = revise
        first = dispatch.run(self.vault, NOW, Mock(return_value={}))
        self.assertEqual((first['embeddings']['missing'], first['check']['result']), (1, 'partial'))
        self.assertEqual(vector_count(self.vault), 1)
        changed = self.inputs()[0]
        self.provider.reset_mock()
        self.provider.side_effect = vectors
        last = dispatch.run(self.vault, NOW, Mock(return_value={}))
        self.assertEqual(self.inputs(), [changed])
        self.assertEqual((last['embeddings']['missing'], last['embeddings']['committedBatches']), (0, 1))

    def test_unknown_or_empty_denominator_is_not_full_coverage(self):
        self.write(0)
        update_index(self.vault)
        empty = health.doctor(self.vault, refresh=False)['embeddings']
        self.assertEqual(empty['eligible'], 0)
        self.assertIsNone(empty['coverage'])
        self.assertIsNone(empty['missing'])
        self.write(1)
        stale = health.doctor(self.vault, refresh=False)['embeddings']
        self.assertEqual(stale['reason'], 'index-stale')
        self.assertIsNone(stale['eligible'])
        self.assertIsNone(stale['missing'])
        update_index(self.vault)
        path = queue.fact_path(self.vault, queue.fact_key('numbered entry 0'))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{', encoding='utf-8')
        unknown = dispatch.run(self.vault, NOW, Mock(return_value={}))['embeddings']
        self.assertEqual(unknown['reason'], 'projection-unavailable')
        for field in ('activeVersion', 'missing', 'covered', 'eligible', 'coverage', 'committedBatches'):
            self.assertIsNone(unknown[field])
        self.provider.assert_not_called()

    def test_batch_rechecks_active_status_before_next_provider_request(self):
        self.write(70)

        def retire_remainder(lines):
            self.note.write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")
            update_index(self.vault)
            return vectors(lines)

        self.provider.side_effect = retire_remainder
        result = embed.embed_missing(self.vault)
        self.assertEqual((result["embedded"], result["batches"]), (embed.BATCH_SIZE, 1))
        self.provider.assert_called_once()

    def test_expiry_without_a_note_edit_is_reconciled_before_provider_calls(self):
        self.note.write_text("- expires today（写入 2026-01-01｜来源：seed｜有效至 2026-12-28） ^c-0123456789abcdef\n",
                             encoding="utf-8")
        original = self.note.read_bytes()
        self.configured.return_value = False
        with patch.object(search_index.time, "strftime", return_value="2026-12-27"):
            catchup.run(self.vault, NOW - dt.timedelta(days=1), config={})
            active, = search_index.lexical_search(self.vault, "expires")
            self.assertEqual(active["line"], "expires today")
        self.configured.return_value = True
        with patch.object(search_index.time, "strftime", return_value="2026-12-28"):
            result = self.run_jobs()["vectors"]
            self.assertEqual(search_index.lexical_search(self.vault, "expires"), [])
            historical, = search_index.lexical_search(self.vault, "expires", include_inactive=True)
        self.assertEqual(historical["id"], active["id"])
        self.assertEqual(self.note.read_bytes(), original)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["eligible"], 0)
        self.provider.assert_not_called()

    def test_governance_replaces_old_projection_before_embedding(self):
        self.write(1)
        update_index(self.vault)

        def change(*args):
            self.note.write_text("- new revision\n## 已取代\n- numbered entry 0\n", encoding="utf-8")
            return {}

        result = dispatch.run(self.vault, NOW, change)
        self.assertEqual(self.inputs(), ["new revision"])
        self.assertEqual(result["embeddings"]["status"], "ready")

    def test_inflight_retirement_and_dispute_do_not_save_vectors(self):
        self.write(2)

        def change(lines):
            self.note.write_text("- numbered entry 0\n## 已取代\n- numbered entry 1\n", encoding="utf-8")
            queue.append_conflict(self.vault, "other side", "numbered entry 0", "test")
            update_index(self.vault)
            return vectors(lines)

        self.provider.side_effect = change
        outcome = embed.embed_missing(self.vault)
        self.assertEqual(outcome["embedded"], 0)
        self.assertEqual(vector_count(self.vault), 0)
        self.assertEqual(health.doctor(self.vault, refresh=False)["index"]["eligibleVectors"], 0)

    def test_query_failure_returns_only_undisputed_lexical_hits(self):
        self.write(2)
        queue.append_conflict(self.vault, "other side", "numbered entry 0", "test")
        with patch.object(embed, "embed_query_cached", side_effect=OSError()), \
                patch.object(pipeline.graph_mod, "expand_search") as graph:
            report = pipeline.hybrid_search(self.vault, "numbered")
        graph.assert_not_called()
        self.assertEqual(report["fallback"], "lexical")
        self.assertEqual([row["line"] for row in report["results"]], ["numbered entry 1"])

    def test_cached_vector_and_fusion_obey_live_eligibility(self):
        self.note.write_text('- coral control\n- coral held\n- coral timed（写入 2026-01-01｜来源：seed｜有效至 2026-12-28）\n',
                             encoding='utf-8')
        with patch.object(search_index.time, 'strftime', return_value='2026-12-27'), \
                patch.object(search_index.time, 'time', return_value=NOW.timestamp()):
            embed.embed_missing(self.vault)
            queue.hold_fact(self.vault, 'coral held', 'test', 'first')
            with patch.object(embed, 'embed_one', return_value=[0.25, 0.75]) as provider:
                before = pipeline.hybrid_search(self.vault, 'coral')
                self.assertEqual({row['line'] for row in before['results']}, {'coral timed', 'coral control'})
                self.assertEqual(before['streams']['vector'], 2)
                with patch.object(search_index.time, 'strftime', return_value='2026-12-28'):
                    after = pipeline.hybrid_search(self.vault, 'coral')
                    self.assertEqual([row['line'] for row in after['results']], ['coral control'])
                    self.assertEqual(after['streams']['vector'], 1)
                    self.assertEqual([row['line'] for row in embed.vector_search(self.vault, [0.25, 0.75])],
                                     ['coral control'])
                    provider.assert_called_once()
