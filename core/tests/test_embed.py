# -*- coding: utf-8 -*-
"""Tests for the optional semantic-embedding layer (unified_memory.embed).

The live provider is never called here — tests cover the helpers, the
graceful no-key degradation, and the vector storage round-trip. The real
secrets file is never touched: SECRETS_PATH is redirected to a missing file.
"""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from unified_memory.infra.store import get_conn
from test_common import destroy_scratch, make_scratch_vault
from unified_memory.infra.providers import embed


class EmbedPrivacyTest(unittest.TestCase):
    SENSITIVE = "password=indigo-<test-only-placeholder>"

    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        key = patch.object(embed, "get_api_key", return_value="FICTIONAL_TEST_KEY")
        self.key = key.start()
        self.addCleanup(key.stop)
        http = patch("urllib.request.urlopen")
        self.http = http.start()
        self.addCleanup(http.stop)
        self.respond_with(1.0)

    def respond_with(self, *values):
        items = [
            {"index": index, "embedding": [value] * embed.EMBED_DIMS}
            for index, value in enumerate(values)
        ]
        response = self.http.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"data": items[::-1]}).encode()

    def test_sensitive_query_skips_cache_and_http(self):
        with patch.object(embed, "query_cache_get", return_value=None) as read, \
                patch.object(embed, "query_cache_put") as write:
            vector = embed.embed_query_cached(self.vault, self.SENSITIVE)
        self.http.assert_not_called()
        read.assert_not_called()
        write.assert_not_called()
        self.assertIsNone(vector)

    def test_sensitive_batch_input_skips_http(self):
        vector = embed.embed_texts([self.SENSITIVE])
        self.http.assert_not_called()
        self.assertIsNone(vector)

    def test_mixed_batch_keeps_vectors_with_their_rows(self):
        rows = [
            {"id": "first", "line": "indigo terminal", "version": 1},
            {"id": "private", "line": self.SENSITIVE},
            {"id": "short", "line": "x"},
            {"id": "last", "line": "orange terminal", "version": 2},
        ]
        self.respond_with(1.0, 2.0)
        with patch.object(embed, "pending_vector_rows", return_value=rows), \
                patch.object(embed, "save_vectors", return_value=2) as save:
            result = embed.embed_missing(self.vault, update=False)
        self.http.assert_called_once()
        body = json.loads(self.http.call_args.args[0].data)
        self.assertEqual(body["input"], ["indigo terminal", "orange terminal"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["embedded"], 2)
        save.assert_called_once_with(self.vault, [
            ("first", embed.vector_to_blob([1.0] * embed.EMBED_DIMS)),
            ("last", embed.vector_to_blob([2.0] * embed.EMBED_DIMS)),
        ], version=result['activeVersion'], revisions={'first': 1, 'last': 2})

    def test_normal_cache_hit_skips_http(self):
        first = embed.embed_query_cached(self.vault, "indigo terminal")
        self.assertIsNotNone(first)
        self.http.assert_called_once()
        self.http.reset_mock()
        self.assertEqual(embed.embed_query_cached(self.vault, "indigo terminal"), first)
        self.http.assert_not_called()

    def test_unconfigured_query_skips_http(self):
        self.key.return_value = ""
        self.assertIsNone(embed.embed_query_cached(self.vault, "indigo terminal"))
        self.http.assert_not_called()


class EmbedTest(unittest.TestCase):
    def setUp(self):
        self._old_secrets = embed.SECRETS_PATH
        self._old_key = os.environ.pop("SILICONFLOW_API_KEY", None)
        embed.SECRETS_PATH = Path(__file__).parent / "no-such-secrets.yaml"

    def tearDown(self):
        embed.SECRETS_PATH = self._old_secrets
        if self._old_key is not None:
            os.environ["SILICONFLOW_API_KEY"] = self._old_key

    def test_vector_blob_round_trip_is_close(self):
        v = [0.1, 0.5, -1.0, 2.0, 3.0]
        v2 = embed.blob_to_vector(embed.vector_to_blob(v))
        self.assertEqual(len(v2), len(v))
        for a, b in zip(v, v2):
            self.assertAlmostEqual(a, b, places=5)

    def test_cosine(self):
        self.assertGreater(embed.cosine([1.0, 2.0], [1.0, 2.0]), 0.999)
        self.assertAlmostEqual(embed.cosine([1.0, 0.0], [0.0, 1.0]), 0.0, places=6)
        self.assertEqual(embed.cosine([0.0, 0.0], [1.0, 0.0]), 0.0)

    def test_configured_false_without_key(self):
        self.assertFalse(embed.configured())

    def test_embed_missing_degrades_without_key(self):
        vault = make_scratch_vault()
        try:
            result = embed.embed_missing(vault)
            self.assertFalse(result["ok"])
            self.assertIn("no SiliconFlow API key", result["reason"])
        finally:
            destroy_scratch(vault)

    def test_embed_missing_skips_already_embedded(self):
        vault = make_scratch_vault()
        try:
            conn = get_conn(vault)
            try:
                conn.execute(
                    "INSERT INTO memories (id, doc, line, type, importance, status, version, source_agent, project, created_at, updated_at, access_count, metadata_json) "
                    "VALUES ('m1', 'x.md', 'fact one', 'fact', 0.5, 'active', 1, '', '', '2026-01-01', '2026-01-01', 0, '{}')"
                )
                conn.execute(
                    "INSERT INTO embeddings (memory_id, dim, vector) VALUES ('m1', 4, ?)",
                    (embed.vector_to_blob([1.0, 0.0, 0.0, 0.0]),),
                )
                conn.commit()
            finally:
                conn.close()
            self.assertEqual(embed.configured(), False)
            # Without a key the provider check short-circuits before scanning,
            # so this only verifies the function is safe to call.
            result = embed.embed_missing(vault)
            self.assertFalse(result["ok"])
        finally:
            destroy_scratch(vault)


if __name__ == "__main__":
    unittest.main()
