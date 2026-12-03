"""真实临时SQLite检索；向量与重排使用固定响应，不调用远程服务。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from companion_harness.knowledge import KnowledgeStore
from companion_harness.knowledge_scoring import bm25_scores


class KnowledgeScoringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / 'reports')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = KnowledgeStore(self.root / 'kb')
        self.store.add('A', 'common common common common', document_id='a')
        self.store.add('B', 'rare', document_id='b')
        for i in range(6):
            self.store.add('F', 'common', document_id=f'f{i}')

    def search(self, scorer, **kwargs):
        with patch.dict(os.environ, {'PET_KNOWLEDGE_LEXICAL_SCORER': scorer}):
            return self.store.search('common rare', context='none', **kwargs)

    def test_switch_changes_ranking_and_invalid_env_preserves_basic(self):
        basic = self.search('basic')
        bm25 = self.search('bm25')
        self.assertEqual(basic['matches'][0]['document_id'], 'a')
        self.assertEqual(bm25['matches'][0]['document_id'], 'b')
        self.assertEqual(bm25['lexical_scorer'], 'bm25')
        self.assertEqual(self.search('invalid')['matches'], basic['matches'])
        with patch.dict(os.environ):
            os.environ.pop('PET_KNOWLEDGE_LEXICAL_SCORER', None)
            self.assertEqual(self.store.search('common rare', context='none')['matches'], basic['matches'])

    def test_bm25_formula_empty_and_no_match(self):
        import math
        self.assertEqual(bm25_scores([], ['x']), [])
        self.assertEqual(bm25_scores([[]], ['x']), [0])
        self.assertAlmostEqual(bm25_scores([['x'], ['y']], ['x'])[0], math.log(2))
        self.assertEqual(self.search('bm25', document_ids=[])['matches'], [])

    def test_statistics_only_receive_authorized_documents(self):
        with patch('companion_harness.knowledge.bm25_scores', wraps=bm25_scores) as scoring:
            result = self.search('bm25', document_ids=['b'])
        self.assertEqual(scoring.call_args.args[0], [['b', 'rare']])
        self.assertEqual([h['document_id'] for h in result['matches']], ['b'])

    def test_bm25_still_fuses_vector_ranks(self):
        def embed(client, texts, **kwargs):
            return [[1.0, 0.0] for _ in texts]
        with patch('record_embeddings.embed', side_effect=embed):
            result = self.search('bm25', embeddings=object(), signature='fixture')
        self.assertEqual(result['mode'], 'hybrid_rrf')
        self.assertTrue(all(h['score'] > 1 / 61 for h in result['matches']))

    def test_tool_reports_scorer_and_preserves_rerank(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.tools import build_extra_tools
        ws = ProjectWorkspace(self.root / 'workspace', 'u', 'p', 't')
        ws.knowledge.add('A', 'common common')
        ws.knowledge.add('B', 'common')
        tool = next(t for t in build_extra_tools(ws)['research'] if t.name == 'knowledge_search')
        def reverse(query, candidates):
            return {'status': 'completed', 'order': [1, 0], 'scores': {1: 1.0, 0: 0.5}}
        with patch.dict(os.environ, {'PET_KNOWLEDGE_LEXICAL_SCORER': 'bm25', 'PET_KNOWLEDGE_RERANK_ENABLED': 'true'}), patch('companion_harness.knowledge_reranking.rerank', side_effect=reverse):
            result = tool.invoke({'query': 'common', 'source': 'project', 'context': 'none'})
        self.assertEqual(result['retrieval_lexical_scorers']['project'], 'bm25')
        self.assertEqual(result['retrieval_rerank']['project']['status'], 'completed')
        self.assertEqual(result['matches'][0]['rerank_score'], 1)

    def test_settings_save_load_and_reject_unknown(self):
        from settings_store import SettingsStore, load_settings_environment
        settings = SettingsStore(self.root / 'settings')
        settings.save({'values': {'PET_KNOWLEDGE_LEXICAL_SCORER': 'bm25'}})
        field = next(f for f in settings.public()['fields'] if f['key'] == 'PET_KNOWLEDGE_LEXICAL_SCORER')
        self.assertEqual(field['value'], 'bm25')
        self.assertEqual(field['type'], 'select')
        with patch.dict(os.environ):
            load_settings_environment(self.root / 'settings')
            self.assertEqual(self.store.search('common rare')['lexical_scorer'], 'bm25')
        with self.assertRaises(ValueError):
            settings.save({'values': {'PET_KNOWLEDGE_LEXICAL_SCORER': 'invalid'}})
