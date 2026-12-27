# -*- coding: utf-8 -*-
"""Tests for hybrid retrieval (unified_memory.search)."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.retrieve import pipeline as search
from unified_memory.infra.vault import canonical_path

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
            result = search.hybrid_search(self.vault, "indigo password=FICTIONAL_SEC03_SENTINEL", limit=5)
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
