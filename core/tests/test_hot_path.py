# -*- coding: utf-8 -*-
"""Hot-path budget + concept-level query cache (batch A).

A cold query embed used to cost 477 ms — 85% of a 560 ms median recall — on
the synchronous retrieval path, and the 7-day exact-string cache almost never
hit (23 entries after weeks of use). The wait is now capped at 1.0 s and the
cache keys on the query's concept set, so paraphrases share one vector.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from unified_memory.infra.store import fts_search, get_conn, update_index
from unified_memory.infra.vault import indexed_files
from test_common import destroy_scratch, make_scratch_vault
from unified_memory.infra.providers import embed


class HotPathBudgetTests(unittest.TestCase):
    def test_query_timeout_is_capped_for_the_hot_path(self) -> None:
        # Real SiliconFlow query RTT measured 0.27–0.32 s. A 0.12 s cap made
        # every uncached recall drop the vector stream as query_unavailable;
        # keep enough headroom for the provider while staying far below the
        # 8 s recall budget and 15 s batch timeout.
        self.assertGreaterEqual(embed.QUERY_TIMEOUT_S, 0.5)
        self.assertLessEqual(embed.QUERY_TIMEOUT_S, 2.0)
        self.assertLess(embed.QUERY_TIMEOUT_S, embed.TIMEOUT_S)


class ConceptCacheKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name) / "vault"
        self.vault.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_same_concept_set_shares_one_key(self) -> None:
        self.assertEqual(
            embed._cache_key("备份目录"),
            embed._cache_key("目录 备份"),
        )

    def test_different_concepts_get_different_keys(self) -> None:
        self.assertNotEqual(
            embed._cache_key("备份目录"),
            embed._cache_key("校园网代理"),
        )

    def test_model_id_is_part_of_the_key(self) -> None:
        before = embed._cache_key("备份目录")
        original = embed.EMBED_MODEL
        try:
            embed.EMBED_MODEL = "other/model"
            self.assertNotEqual(before, embed._cache_key("备份目录"))
        finally:
            embed.EMBED_MODEL = original

    def test_paraphrases_reuse_one_provider_call(self) -> None:
        vault = make_scratch_vault()
        try:
            calls = []

            def fake_embed_texts(texts, timeout_s=embed.TIMEOUT_S):
                calls.append(list(texts))
                return [[0.1] * embed.EMBED_DIMS for _ in texts]

            with patch.object(embed, "embed_texts", fake_embed_texts), patch.object(
                embed, "get_api_key", lambda: "stub-key"
            ):
                first = embed.embed_query_cached(vault, "备份目录")
                second = embed.embed_query_cached(vault, "目录 备份")
                third = embed.embed_query_cached(vault, "校园网代理")
            self.assertEqual(len(calls), 2)  # one per distinct concept set
            # The second call read the CACHE: same vector up to the Float32
            # roundtrip the BLOB storage performs.
            self.assertEqual(len(first), len(second))
            self.assertTrue(
                all(abs(a - b) < 1e-5 for a, b in zip(first, second)),
                "paraphrase must reuse the cached vector",
            )
            conn = get_conn(vault)
            try:
                rows = conn.execute(
                    "SELECT model_id FROM query_cache"
                ).fetchall()
            finally:
                conn.close()
            self.assertEqual({r["model_id"] for r in rows}, {embed.EMBED_MODEL})
        finally:
            destroy_scratch(vault)


class SearchRefreshReadBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.vault = make_scratch_vault()
        for path in indexed_files(self.vault):
            path.unlink()
        self.notes_dir = self.vault / "20-Knowledge" / "perf-01"
        self.notes_dir.mkdir(parents=True)
        self.notes = []
        for number in range(100):
            path = self.notes_dir / f"note-{number:03d}.md"
            path.write_text(f"# note {number}\n\n- stable-{number:03d}\n", encoding="utf-8")
            self.notes.append(path)
        update_index(self.vault)

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def test_no_hit_search_reports_refresh_and_fallback_reads_separately(self) -> None:
        real_read_bytes = Path.read_bytes
        real_read_text = Path.read_text
        refresh_reads = []
        fallback_reads = []
        vault = self.vault.resolve()

        def read_bytes(path):
            raw = real_read_bytes(path)
            if path.resolve().is_relative_to(vault):
                refresh_reads.append(len(raw))
            return raw

        def read_text(path, *args, **kwargs):
            text = real_read_text(path, *args, **kwargs)
            if path.resolve().is_relative_to(vault):
                fallback_reads.append(path.stat().st_size)
            return text

        with patch.object(Path, "read_bytes", read_bytes), patch.object(Path, "read_text", read_text):
            result = fts_search(self.vault, "query-not-present", 5)

        self.assertEqual(result["results"], [])
        expected = [] if os.name == "posix" else [path.stat().st_size for path in self.notes]
        self.assertEqual(refresh_reads, expected, f"fallback: {len(fallback_reads)} reads, {sum(fallback_reads)} bytes")
        self.assertTrue(fallback_reads)


if __name__ == "__main__":
    unittest.main()
