"""生产知识检索重排：真实SQLite与工具，HTTP固定响应，不使用远程密钥。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from agent_core.usage import CURRENT_USAGE, UsageLedger
from companion_harness.knowledge import KnowledgeStore
from companion_harness.workspace import ProjectWorkspace


class KnowledgeRerankingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / 'reports')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.environment = patch.dict(os.environ, {'PET_KNOWLEDGE_RERANK_ENABLED': 'true',
            'RERANK_API_KEY': 'fixture-secret', 'RERANK_BASE_URL': 'https://api.siliconflow.cn/v1',
            'RERANK_MODEL': 'Qwen/Qwen3-Reranker-8B', 'RERANK_TIMEOUT_SECONDS': '8'})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.client_type = httpx.Client
        self.requests = []

    def store(self):
        store = KnowledgeStore(self.root / 'kb')
        for i in range(8):
            store.add('共同教学' + str(i), '共同教学 原文标记' + str(i) + '。这是独立教材内容。', 'fixture')
        return store

    def transport(self, action=None):
        def handle(request):
            payload = json.loads(request.content)
            self.requests.append(payload)
            if action:
                return action(request, payload)
            size = len(payload['documents'])
            return httpx.Response(200, json={'id': 'fixture-response', 'results': [
                {'index': index, 'relevance_score': 1 - rank / size}
                for rank, index in enumerate(reversed(range(size)))],
                'meta': {'tokens': {'input_tokens': 100, 'output_tokens': 0}}})
        return patch('companion_harness.knowledge_reranking.httpx.Client',
            side_effect=lambda **kw: self.client_type(transport=httpx.MockTransport(handle), **kw))

    def test_disabled_and_explicit_opt_out_preserve_original(self):
        store = self.store()
        original = store.search('共同教学', limit=2)
        with self.transport():
            self.assertEqual(store.search('共同教学', limit=2), original)
            with patch.dict(os.environ, {'PET_KNOWLEDGE_RERANK_ENABLED': 'false'}):
                found = store.search('共同教学', limit=2, rerank=True)
                self.assertEqual(found['matches'], original['matches'])
                self.assertEqual(found['rerank']['status'], 'disabled')
        self.assertEqual(self.requests, [])

    def test_long_authorized_candidate_reaches_reranker(self):
        from companion_harness.knowledge_reranking import rerank
        material = '定义与限定条件。' * 11000 + 'FINAL-CONDITION'
        with self.transport():
            result = rerank('定义', [{'title':'资料','text':material}, {'title':'参照','text':'其它'}])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.requests[0]['documents'][0], '资料\n' + material)

    def test_reranks_before_limit_and_context_expansion(self):
        store = self.store()
        original = store.search('共同教学', limit=12)
        with self.transport():
            found = store.search('共同教学', limit=1, context_budget=1000, rerank=True)
        self.assertEqual(len(self.requests[0]['documents']), 8)
        self.assertEqual(len(found['matches']), 1)
        best = found['matches'][0]
        self.assertEqual(best['citation'], original['matches'][-1]['citation'])
        self.assertIn('原文标记7', best['context']['content'])
        self.assertEqual(best['score'], original['matches'][-1]['score'])
        self.assertEqual(best['rerank_score'], 1)
        self.assertEqual(found['rerank']['status'], 'completed')

    def test_timeout_preserves_original_order_and_marks_failed_usage(self):
        store = self.store()
        original = store.search('共同教学', limit=2)
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        def timeout(request, payload):
            raise httpx.ReadTimeout('private endpoint details', request=request)
        try:
            with self.transport(timeout):
                found = store.search('共同教学', limit=2, rerank=True)
        finally:
            CURRENT_USAGE.reset(token)
        self.assertEqual(found['matches'], original['matches'])
        self.assertEqual(found['rerank']['status'], 'fallback')
        self.assertNotIn('private endpoint', json.dumps(found))
        self.assertEqual(ledger.snapshot()['details'][0]['status'], 'failed')
        self.assertEqual(ledger.snapshot()['missing_calls'], 1)

    def test_malformed_order_falls_back_but_keeps_real_usage(self):
        store = self.store()
        original = store.search('共同教学', limit=2)
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        def invalid(request, payload):
            return httpx.Response(200, json={'results': [{'index': 0, 'relevance_score': .8}] * len(payload['documents']),
                'meta': {'tokens': {'input_tokens': 42, 'output_tokens': 0}}})
        try:
            with self.transport(invalid):
                found = store.search('共同教学', limit=2, rerank=True)
        finally:
            CURRENT_USAGE.reset(token)
        self.assertEqual(found['matches'], original['matches'])
        self.assertEqual(found['rerank']['status'], 'fallback')
        self.assertEqual(ledger.snapshot()['total_tokens'], 42)

    def test_success_usage_enters_existing_turn_ledger(self):
        store = self.store()
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        try:
            with self.transport():
                store.search('共同教学', rerank=True)
        finally:
            CURRENT_USAGE.reset(token)
        usage = ledger.snapshot()
        self.assertEqual(usage['total_tokens'], 100)
        self.assertEqual(usage['calls'], 1)
        self.assertTrue(usage['complete'])
        self.assertEqual(usage['details'][0]['phase'], 'knowledge_rerank')

    def test_shared_scope_filtered_before_request_and_rechecked_after(self):
        ws = ProjectWorkspace(self.root / 'workspace', 'u', 'p', 't')
        a = ws.library.upload('选中甲.md', '共同教学 甲的内容。'.encode())['material_id']
        b = ws.library.upload('选中乙.md', '共同教学 乙的内容。'.encode())['material_id']
        ws.library.upload('未选.md', '共同教学 PRIVATE-UNSELECTED'.encode())
        for material in (a, b):
            ws.library.reference('p', material, True)
        def revoke(request, payload):
            self.assertNotIn('PRIVATE-UNSELECTED', json.dumps(payload))
            ws.library.reference('p', b, False)
            return httpx.Response(200, json={'results': [
                {'index': i, 'relevance_score': 1 - i / 2} for i in range(len(payload['documents']))]})
        with self.transport(revoke):
            found = ws.shared_knowledge.search('共同教学', rerank=True)
        self.assertTrue(found['matches'])
        self.assertTrue(all(hit['material_id'] == a for hit in found['matches']))

    def test_agent_tool_requests_rerank_and_reports_each_scope(self):
        from companion_harness.tools import build_extra_tools
        ws = ProjectWorkspace(self.root / 'workspace', 'u', 'p', 't')
        for i in range(2):
            ws.knowledge.add('共同教学'+str(i), '共同教学 正文'+str(i))
        tool = next(t for t in build_extra_tools(ws)['research'] if t.name == 'knowledge_search')
        with self.transport():
            found = tool.invoke({'query': '共同教学', 'source': 'project'})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(found['retrieval_rerank']['project']['status'], 'completed')

    def test_missing_credentials_skip_without_request(self):
        store = self.store()
        with patch.dict(os.environ, {'RERANK_API_KEY': ''}), self.transport():
            found = store.search('共同教学', rerank=True)
        self.assertEqual(found['rerank']['status'], 'not_configured')
        self.assertEqual(self.requests, [])

    def test_settings_masks_key_and_lists_switch(self):
        from settings_store import SettingsStore
        store = SettingsStore(self.root / 'settings')
        store.save({'values': {'PET_KNOWLEDGE_RERANK_ENABLED': True, 'RERANK_API_KEY': 'fixture-secret'}})
        fields = {f['key']: f for f in store.public()['fields']}
        self.assertTrue(fields['PET_KNOWLEDGE_RERANK_ENABLED']['value'])
        self.assertEqual(fields['RERANK_API_KEY']['value'], '')
        self.assertTrue(fields['RERANK_API_KEY']['configured'])


if __name__ == '__main__':
    unittest.main()
