# -*- coding: utf-8 -*-
"""Tests for hybrid retrieval (unified_memory.search)."""
import json
import os
import struct
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.retrieve import pipeline as search
from unified_memory.app.govern import queue
from unified_memory.infra.store import fts_search
from unified_memory.infra.store import active_memories, get_conn, lexical_search, update_index
from unified_memory.infra.store import search_index as index_store
from unified_memory.infra.vault import canonical_path
from integrations.hermes.inject_context import _fact_lines, build_pack
from integrations.hooks.memory_hook import _render_recall

class RrfFuseTest(unittest.TestCase):
    def test_multi_stream_agreement_ranks_higher(self):
        a = [{"id": "x1"}, {"id": "x2"}, {"id": "x3"}]
        b = [{"id": "x3"}, {"id": "x1"}]
        c = []
        fused = search.rrf_fuse([a, b, c])
        self.assertEqual(fused[0][0], "x1")  # appears in both streams at top ranks
        self.assertEqual(fused[1][0], "x3")

    def test_missing_stream_is_ignored(self):
        fused = search.rrf_fuse([[], [], []])
        self.assertEqual(fused, [])

    def test_weights_affect_ranking(self):
        a = [{"id": "only-in-a"}]
        b = [{"id": "in-b"}]
        fused = search.rrf_fuse([a, b], weights=(2.0, 1.0, 1.0))
        self.assertEqual(fused[0][0], "only-in-a")

class ConfidenceFloorTest(unittest.TestCase):
    """Batch C1: absolute abstain floor + relative tail floor."""

    def test_absolute_floor_suppresses_weak_top(self):
        kept, abstained = search._apply_confidence_floor([("a", 0.015), ("b", 0.010)])
        self.assertEqual(kept, [])
        self.assertTrue(abstained)

    def test_absolute_floor_keeps_normal_top(self):
        kept, abstained = search._apply_confidence_floor([("a", 0.0164), ("b", 0.0145)])
        self.assertEqual(kept, [("a", 0.0164), ("b", 0.0145)])
        self.assertFalse(abstained)

    def test_relative_floor_drops_the_tail(self):
        kept, abstained = search._apply_confidence_floor(
            [("a", 0.03), ("b", 0.02), ("c", 0.005)]
        )
        self.assertEqual(kept, [("a", 0.03), ("b", 0.02)])
        self.assertFalse(abstained)

    def test_relative_floor_keeps_double_stream_husks(self):
        # 0.0145 >= 0.25 × 0.0311: RRF followers that are real hits stay.
        kept, _abstained = search._apply_confidence_floor([("a", 0.0311), ("b", 0.0145)])
        self.assertEqual(kept, [("a", 0.0311), ("b", 0.0145)])

    def test_empty_selection_is_not_an_abstain(self):
        kept, abstained = search._apply_confidence_floor([])
        self.assertEqual(kept, [])
        self.assertFalse(abstained)

class HybridSearchTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        # Isolate from any real SiliconFlow key so tests never hit the network.
        import unified_memory.infra.providers.embed as emb

        self._old_secrets = emb.SECRETS_PATH
        self._old_key = os.environ.pop("SILICONFLOW_API_KEY", None)
        emb.SECRETS_PATH = Path(__file__).parent / "no-such-secrets.yaml"

    def tearDown(self):
        import unified_memory.infra.providers.embed as emb

        emb.SECRETS_PATH = self._old_secrets
        if self._old_key is not None:
            os.environ["SILICONFLOW_API_KEY"] = self._old_key
        destroy_scratch(self.vault)

    def test_hybrid_without_vectors_returns_bm25(self):
        prefs = canonical_path(self.vault, "prefs")
        prefs.write_text(prefs.read_text(encoding="utf-8") + "\n- prefers indigo terminal prompts\n", encoding="utf-8")
        result = search.hybrid_search(self.vault, "indigo", limit=5)
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["streams"]["vector"], 0)
        self.assertTrue(any("indigo" in r["line"] for r in result["results"]))

    def test_sensitive_query_still_returns_local_matches(self):
        prefs = canonical_path(self.vault, "prefs")
        prefs.write_text(prefs.read_text(encoding="utf-8") + "\n- prefers indigo terminal prompts\n", encoding="utf-8")
        with patch.object(search.embed, "get_api_key", return_value="FICTIONAL_TEST_KEY"), \
                patch("urllib.request.urlopen", side_effect=TimeoutError) as http:
            result = search.hybrid_search(self.vault, "password=indigo-<test-only-placeholder>", limit=5)
        self.assertTrue(any("indigo" in row["line"] for row in result["results"]))
        http.assert_not_called()

    def test_hybrid_reports_high_confidence_for_a_real_hit(self):
        prefs = canonical_path(self.vault, "prefs")
        prefs.write_text(prefs.read_text(encoding="utf-8") + "\n- prefers indigo terminal prompts\n", encoding="utf-8")
        result = search.hybrid_search(self.vault, "indigo", limit=5)
        self.assertEqual(result["confidence"], "high")

    def test_hybrid_abstains_on_graph_only_noise(self):
        # A graph-only rank-0 hit scores 0.9/61 ≈ 0.01475 < ABSTAIN_TOP_SCORE:
        # the absolute floor must empty the set and flag low confidence.
        from unittest.mock import patch

        weak = [{"id": "x1", "doc": "a.md", "line": "junk"}]
        with patch.object(search, "_streams", return_value=([], [], weak)):
            result = search.hybrid_search(self.vault, "anything", limit=5)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["confidence"], "low")
        self.assertEqual(result["results"], [])

    def test_hybrid_uses_bigram_stream_for_chinese(self):
        prefs = canonical_path(self.vault, "prefs")
        prefs.write_text(
            prefs.read_text(encoding="utf-8") + "\n- 记忆索引保存在本地 SQLite\n",
            encoding="utf-8",
        )
        result = search.hybrid_search(self.vault, "记忆", limit=5)
        # The one lexical table covers Chinese via bigram tokens (batch A).
        self.assertGreater(result["streams"]["lexical"], 0)
        self.assertTrue(any("记忆索引" in r["line"] for r in result["results"]))

    def test_search_never_calls_the_embedding_provider_for_maintenance(self):
        """Retrieval must not top up vectors.

        Vector maintenance used to run inside every hybrid search (up to 64
        provider calls per query on a changed vault), which made recall latency
        whatever the provider felt like. `memory sync` owns that work now; a
        search may still *read* vectors, but it must never write new ones.
        """
        from unittest.mock import patch

        with patch.object(search.embed, "configured", return_value=True), patch.object(
            search.embed,
            "embed_missing",
            return_value={"ok": True, "embedded": 0, "total": 0, "reason": ""},
        ) as topup:
            search.hybrid_search(self.vault, "indigo", limit=3)
            search.hybrid_search(self.vault, "indigo", limit=3)
        self.assertEqual(topup.call_count, 0, "recall must stay local; sync owns the top-up")

    def test_hybrid_diversifies_per_doc(self):
        # Many facts in one note; hybrid must not flood a single doc.
        prefs = canonical_path(self.vault, "prefs")
        lines = "".join(f"\n- fact number {i} about quantum toggles\n" for i in range(10))
        prefs.write_text(prefs.read_text(encoding="utf-8") + lines, encoding="utf-8")
        result = search.hybrid_search(self.vault, "quantum", limit=20)
        docs = {r["doc"] for r in result["results"]}
        self.assertLessEqual(len(docs), len(result["results"]))
        # With a single note, at most MAX_PER_DOC results survive.
        self.assertLessEqual(len(result["results"]), search.MAX_PER_DOC)

    def test_render_hybrid_redacts(self):
        out = search.render_hybrid(
            [{"doc": "n.md", "line": "api_key: secret-here", "type": "fact", "importance": 0.5}],
            "q",
        )
        self.assertIn("<memory-data>", out)
        # Escaped by encode_untrusted (batch A): same readable marker,
        # no longer able to terminate a tag. The source needs the doubled
        # backslash so the Python string value is the six characters \u003c.
        self.assertIn("\\u003cREDACTED\\u003e", out)
        self.assertNotIn("secret-here", out)

    def test_format_budget_caps_results(self):
        prefs = canonical_path(self.vault, "prefs")
        prefs.write_text(
            prefs.read_text(encoding="utf-8")
            + "\n- prefers indigo terminal prompts\n- prefers amber terminal prompts\n",
            encoding="utf-8",
        )
        result = search.hybrid_search(self.vault, "terminal", limit=5, budget=30)
        self.assertLessEqual(len(result["results"]), 5)
        # Budget is applied; at least one result fits in 30 "tokens" (~120 chars).
        self.assertGreater(len(result["results"]), 0)
        self.assertIn("budget", result)
        self.assertGreaterEqual(result["budget"]["usedTokens"], 0)

    def test_budget_fill_skips_an_oversized_item(self):
        # 10 candidates: the first is huge, the other nine are tiny. Arrival-
        # order truncation stopped at the huge one and returned ~1 result;
        # value fill skips it and keeps the nine.
        results = [
            {"doc": "a.md", "line": "x" * 800, "type": "fact", "importance": 0.5,
             "score": 0.9, "source_agent": ""},
        ] + [
            {"doc": "b.md", "line": f"tiny fact {i}", "type": "fact",
             "importance": 0.5, "score": 0.5 - i * 0.01, "source_agent": ""}
            for i in range(9)
        ]
        kept, stats = search._format_results(list(results), "full", budget=100)
        self.assertGreaterEqual(len(kept), 9)
        self.assertEqual(stats["dropped"], 1)
        self.assertLessEqual(stats["usedTokens"], 100)

    def test_budget_order_puts_second_best_last(self):
        results = [
            {"doc": "a.md", "line": "alpha", "type": "fact", "importance": 0.5,
             "score": 0.9, "source_agent": ""},
            {"doc": "b.md", "line": "beta", "type": "fact", "importance": 0.5,
             "score": 0.8, "source_agent": ""},
            {"doc": "c.md", "line": "gamma", "type": "fact", "importance": 0.5,
             "score": 0.7, "source_agent": ""},
            {"doc": "d.md", "line": "delta", "type": "fact", "importance": 0.5,
             "score": 0.6, "source_agent": ""},
        ]
        kept, _ = search._format_results(list(results), "full", budget=200)
        self.assertEqual(kept[0]["line"], "alpha")
        self.assertEqual(kept[-1]["line"], "beta")

    def test_compact_marks_truncated_lines(self):
        results = [
            {"doc": "a.md", "line": "x" * 120, "type": "fact", "importance": 0.5,
             "score": 0.9, "source_agent": ""},
        ]
        kept, _ = search._format_results(list(results), "compact", budget=None)
        self.assertTrue(kept[0]["truncated"])
        self.assertLessEqual(len(kept[0]["line"]), 78)


class ReviewDateAndSupersessionRecallTest(unittest.TestCase):
    def test_delivery_rechecks_dispute_pending_and_corrupt_receipts(self):
        self._append('prefs', '\n- amber first\n- amber other\n- amber control\n')
        self._append('env', '\n- amber held\n')
        with patch.object(search.embed, 'configured', return_value=False):
            proposal = json.dumps(search.hybrid_search(self.vault, 'amber', automatic=True)['proposal'])
        queue.append_conflict(self.vault, 'amber first', 'amber other', 'test')
        queue.hold_fact(self.vault, 'amber held', 'test', 'first')
        for text in (search.recheck_recall(self.vault, proposal), build_pack(self.vault, notes=7),
                     _render_recall(self.vault, 'amber', 2000, 3000)):
            self.assertIn('amber control', text)
            for excluded in ('amber first', 'amber other', 'amber held'):
                self.assertNotIn(excluded, text)
        queue.fact_path(self.vault, queue.fact_key('amber held')).write_text('{', encoding='utf-8')
        with self.assertRaises(ValueError):
            search.recheck_recall(self.vault, proposal)
        self.assertEqual(build_pack(self.vault), '')
        self.assertEqual(_render_recall(self.vault, 'amber', 2000, 3000), '')

    def test_version_and_day_checked_against_original_vault(self):
        self._append('prefs', '\n- teal timed（写入 2026-01-01｜来源：seed｜有效至 2026-12-28）\n- teal control\n')
        self._append('env', '\n- teal mutable\n')
        with patch.object(index_store.time, 'strftime', return_value='2026-12-27'), \
                patch.object(search.embed, 'configured', return_value=False):
            proposal = json.dumps(search.hybrid_search(self.vault, 'teal', automatic=True)['proposal'])
            self.assertIn('teal timed', search.recheck_recall(self.vault, proposal))
        self._append('env', '\n- new revision\n')
        with patch.object(index_store.time, 'strftime', return_value='2026-12-28'):
            rendered = search.recheck_recall(self.vault, proposal)
            self.assertIn('teal control', rendered)
            self.assertNotIn('teal timed', rendered)
            self.assertNotIn('teal mutable', rendered)
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        canonical_path(other, 'prefs').write_bytes(canonical_path(self.vault, 'prefs').read_bytes())
        update_index(other)
        self.assertNotIn('teal control', search.recheck_recall(other, proposal))

    def test_no_delivery_of_retired_or_unverified_rows(self):
        self._append('prefs', '\n- ochre control\n- ochre sleeping\n- ochre removed\n')
        self._append('env', '\n- 【待证】ochre weak\n## 休眠\n- ochre dormant\n')
        with patch.object(search.embed, 'configured', return_value=False):
            proposal = json.dumps(search.hybrid_search(self.vault, 'ochre', automatic=True)['proposal'])
        with get_conn(self.vault) as conn:
            for line, status in [('ochre sleeping', 'dormant'), ('ochre removed', 'forgotten')]:
                conn.execute('UPDATE memories SET status = ? WHERE line = ?', (status, line))
        for text in (search.recheck_recall(self.vault, proposal), build_pack(self.vault, notes=7)):
            self.assertIn('ochre control', text)
            self.assertEqual(text.count('ochre'), 1)

    def test_changed_revision_and_unreadable_quarantine_never_reach_delivery(self):
        self._append('prefs', '\n- violet control\n- violet revised\n')
        with patch.object(search.embed, 'configured', return_value=False):
            proposal = json.dumps(search.hybrid_search(self.vault, 'violet', automatic=True)['proposal'])
        with get_conn(self.vault) as conn:
            conn.execute("UPDATE memories SET version = version + 1 WHERE line = 'violet revised'")
        rendered = search.recheck_recall(self.vault, proposal)
        self.assertIn('violet control', rendered)
        self.assertNotIn('violet revised', rendered)
        path = queue.quarantine_path(self.vault, 'unresolved')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{', encoding='utf-8')
        with self.assertRaises(ValueError):
            search.recheck_recall(self.vault, proposal)
        with patch.object(search.embed, 'configured', return_value=False):
            report = search.hybrid_search(self.vault, 'violet')
        self.assertFalse(report['ok'])
        self.assertIsNone(report['count'])

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _append(self, doc_id, text):
        path = canonical_path(self.vault, doc_id)
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")

    def test_review_due_today_skips_auto_but_manual_searches_and_keeps_entry(self):
        today = date.today().isoformat()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self._append(
            "prefs",
            "\n"
            f"- review-due-today fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 {today}）\n"
            f"- review-due-tomorrow fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 {tomorrow}）\n",
        )

        auto_today = search.hybrid_search(self.vault, "review-due-today", limit=5)
        self.assertFalse(
            any("review-due-today" in row["line"] for row in auto_today["results"]),
            "a fact due for review today must be absent from automatic recall",
        )
        auto_tomorrow = search.hybrid_search(self.vault, "review-due-tomorrow", limit=5)
        self.assertTrue(
            any("review-due-tomorrow" in row["line"] for row in auto_tomorrow["results"]),
            "a fact whose review date is tomorrow remains eligible for automatic recall",
        )

        manual = fts_search(self.vault, "review-due-today", 8)
        self.assertTrue(
            any("review-due-today" in row["snippet"] for row in manual["results"]),
            "manual search must still show a due fact",
        )
        body = canonical_path(self.vault, "prefs").read_text(encoding="utf-8")
        self.assertIn("review-due-today fact", body, "recall must not delete the canonical entry")

    def test_superseded_fact_skips_auto_but_manual_searches_and_keeps_history(self):
        self._append(
            "env",
            "\n"
            "- replacement-current fact（写入 2026-01-02｜来源：Agent提交区/test.md）\n"
            "\n## 已取代\n"
            "- superseded-manual-only fact（写入 2026-01-01｜来源：Agent提交区/test.md｜被替代：replacement-current fact）\n",
        )

        auto = search.hybrid_search(self.vault, "superseded-manual-only", limit=5)
        self.assertFalse(
            any("superseded-manual-only" in row["line"] for row in auto["results"]),
            "a superseded fact must be absent from automatic recall",
        )
        manual = fts_search(self.vault, "superseded-manual-only", 8)
        self.assertTrue(
            any("superseded-manual-only" in row["snippet"] for row in manual["results"]),
            "manual search must still show a superseded fact",
        )
        body = canonical_path(self.vault, "env").read_text(encoding="utf-8")
        self.assertIn("superseded-manual-only fact", body, "superseded history must not be deleted")

    def test_shared_injection_skips_due_and_superseded_facts(self):
        today = date.today().isoformat()
        facts = _fact_lines(
            "# prefs\n"
            f"- injection-due fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 {today}）\n"
            "- injection-live fact\n"
            "\n## 已取代\n"
            "- injection-old fact（写入 2026-01-01｜来源：Agent提交区/test.md）\n"
        )
        self.assertEqual(facts, ["injection-live fact"])

    def test_unchanged_file_recomputes_expiry_for_all_streams(self):
        note = canonical_path(self.vault, "prefs")
        note.write_text(
            note.read_text(encoding="utf-8")
            + "\n- expirable fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 2026-12-28）\n",
            encoding="utf-8",
        )
        with patch.object(index_store.time, "strftime", return_value="2026-12-27"):
            update_index(self.vault)
            row = next(row for row in active_memories(self.vault) if row["line"] == "expirable fact")
            with get_conn(self.vault) as conn:
                conn.execute(
                    "INSERT INTO embeddings (memory_id, dim, vector) VALUES (?, ?, ?)",
                    (row["id"], 1, struct.pack("<f", 1.0)),
                )
                conn.commit()
            self.assertTrue(lexical_search(self.vault, "expirable"))
            self.assertTrue(search.embed.vector_search(self.vault, [1.0], limit=5))
            self.assertTrue(search.graph_mod.expand_search(self.vault, "expirable", limit=5))
        original = note.read_bytes()
        with patch.object(index_store.time, "strftime", return_value="2026-12-28"):
            update_index(self.vault)
            self.assertEqual(note.read_bytes(), original)
            self.assertFalse(lexical_search(self.vault, "expirable"))
            self.assertFalse(search.embed.vector_search(self.vault, [1.0], limit=5))
            self.assertFalse(search.graph_mod.expand_search(self.vault, "expirable", limit=5))

    def test_force_refresh_recomputes_expiry_for_unchanged_file(self):
        self._append(
            "prefs",
            "\n- force-expirable fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 2026-12-28）\n",
        )
        with patch.object(index_store.time, "strftime", return_value="2026-12-27"):
            update_index(self.vault)
        with patch.object(index_store.time, "strftime", return_value="2026-12-28"):
            result = update_index(self.vault, force=True)
            self.assertGreaterEqual(result["changed_docs"], 1)
            self.assertFalse(lexical_search(self.vault, "force-expirable"))

    def test_invalid_valid_until_remains_active(self):
        self._append(
            "prefs",
            "\n"
            "- invalid-february fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 2026-02-30）\n"
            "- invalid-month fact（写入 2026-01-01｜来源：Agent提交区/test.md｜有效至 2026-13-01）\n",
        )
        with patch.object(index_store.time, "strftime", return_value="2026-12-27"):
            update_index(self.vault)
        active = {row["line"] for row in active_memories(self.vault)}
        self.assertIn("invalid-february fact", active)
        self.assertIn("invalid-month fact", active)

class QueryCacheTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_repeated_query_reuses_the_cached_vector(self):
        from unittest.mock import patch

        import unified_memory.infra.providers.embed as emb

        calls = []
        vector = [0.1] * emb.EMBED_DIMS

        def fake_embed(texts, timeout_s=None):
            calls.append(list(texts))
            return [vector for _ in texts]

        with patch.object(emb, "embed_texts", side_effect=fake_embed):
            first = emb.embed_query_cached(self.vault, "same topic")
            second = emb.embed_query_cached(self.vault, "same topic")
        self.assertEqual(len(calls), 1, "the second call must hit the local cache")
        self.assertEqual(len(first), len(second))
        self.assertAlmostEqual(first[0], second[0], places=5)  # Float32 round-trip

if __name__ == "__main__":
    unittest.main()
