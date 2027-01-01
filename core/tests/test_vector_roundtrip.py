import unittest
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app import system
from unified_memory.app.retrieve import pipeline
from unified_memory.infra.providers import embed
from unified_memory.infra.store import index_counts, update_index
from unified_memory.infra.vault import canonical_path, indexed_files


class VectorRoundtripTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        for path in indexed_files(self.vault):
            path.write_text('', encoding='utf-8')
        self.note = canonical_path(self.vault, 'env')
        self.note.write_text('- violet meadow deployment\n', encoding='utf-8')
        self.enterContext(patch.object(embed, 'configured', return_value=True))
        self.enterContext(patch.object(embed, 'circuit_open', return_value=False))
        self.addCleanup(embed.reset_circuit)
        self.vector = [1.0] + [0.0] * (embed.EMBED_DIMS - 1)
        update_index(self.vault)

    def counts(self):
        counts = index_counts(self.vault)
        return counts['vectors'], counts['missingVectors']

    def test_bad_model_output_and_timeout_leave_gap_for_next_pass(self):
        responses = {
            'timeout': TimeoutError(), 'empty': {'data': []}, 'invalid row': {'data': [None]},
            'wrong position': {'data': [{'index': 1, 'embedding': self.vector}]},
            'wrong dimension': {'data': [{'embedding': [1.0]}]},
        }
        for value in (float('nan'), float('inf'), 0.0, 1e-90, 1e90, None, True):
            responses[str(value)] = {'data': [{'embedding': [value] * embed.EMBED_DIMS}]}
        for kind, response in responses.items():
            with self.subTest(kind=kind), patch.object(embed, '_request_embeddings', side_effect=[response]) as provider:
                result = system._embed_projection(self.vault, None, update=False)
                self.assertEqual((result['ok'], result['status'], result['fallback']), (False, 'degraded', 'lexical'))
                self.assertEqual((result['embedded'], result['remaining']), (0, 1))
                self.assertEqual(self.counts(), (0, 1))
                provider.assert_called_once()
        with patch.object(embed, '_request_embeddings', return_value={'data': [{'embedding': self.vector}]}):
            self.assertEqual(system._embed_projection(self.vault, None, update=False)['status'], 'ready')
            self.assertEqual(self.counts(), (1, 0))

    def test_semantic_hit_then_external_edit_and_delete(self):
        self.assertEqual(self.counts(), (0, 1))
        response = {'data': [{'index': 0, 'embedding': self.vector}]}
        with patch.object(embed, '_request_embeddings', return_value=response) as provider:
            result = system._embed_projection(self.vault, None, update=False)
            self.assertEqual((result['status'], result['embedded'], self.counts()), ('ready', 1, (1, 0)))
            self.assertEqual(system._embed_projection(self.vault, None, update=False)['embedded'], 0)
            provider.assert_called_once()
        with patch.object(embed, '_request_embeddings', return_value=response):
            result = pipeline.hybrid_search(self.vault, 'orchard')
            self.assertEqual(result['streams']['lexical'], 0)
            self.assertEqual(result['streams']['vector'], 1)
            self.assertIn('violet meadow', result['results'][0]['line'])
        with patch.object(embed, 'embed_query_cached', side_effect=TimeoutError()):
            self.note.write_text('- golden garden deployment\n', encoding='utf-8')
            self.assertEqual(update_index(self.vault)['changed_docs'], 1)
            self.assertEqual(self.counts(), (0, 1))
            self.assertFalse(pipeline.hybrid_search(self.vault, 'violet')['results'])
            fallback = pipeline.hybrid_search(self.vault, 'golden')
            self.assertEqual(fallback['fallback'], 'lexical')
            self.assertIn('golden garden', fallback['results'][0]['line'])
            self.note.unlink()
            update_index(self.vault)
            self.assertEqual(self.counts(), (0, 0))
            self.assertFalse(pipeline.hybrid_search(self.vault, 'golden')['results'])
