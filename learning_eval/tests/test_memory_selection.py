"""Real SQLite, deterministic vectors/model output, and actual model-input boundaries."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from companion_harness.memory import MemoryStore
from companion_harness.memory_selection import MemorySelector, MemorySelectionPolicy, packet_tokens


class Vectors:
    model = 'fixture'
    def __init__(self): self.documents = []; self.queries = []
    def vector(self, text):
        return [1., 0.] if any(t in text for t in ('运动方向', '电子流', '电荷漂移')) else [0., 1.]
    def embed_documents(self, texts):
        self.documents.extend(texts)
        return [self.vector(t) for t in texts]
    def embed_query(self, text):
        self.queries.append(text)
        return self.vector(text)


class MemorySelectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore(Path(self.tmp.name) / 'memory.sqlite')
        self.policy = MemorySelectionPolicy(token_budget=5000)
        self.selector = MemorySelector(self.store, self.policy)

    def save(self, scope, key, content):
        return self.store.save(scope, key, content, quote=content, source_id='msg-' + key)['memory']

    def test_old_fact_beyond_recent_200_is_recalled_and_foreign_revoked_excluded(self):
        target = self.save('project:p', '电路', '电子运动方向需要复习')
        for n in range(205): self.save('project:p', '历史' + str(n), '文艺复兴人物研究')
        self.save('project:other', '电路', '电子运动方向 FOREIGN')
        revoked = self.save('project:p', '失效电路', '电子运动方向 REVOKED')
        self.store.revoke('project:p', revoked['id'])
        selected, report = self.selector.retrieve('p', 't', '电子运动方向')
        self.assertIn(target['id'], [r['source_id'] for r in selected])
        self.assertNotIn('FOREIGN', str(selected)); self.assertNotIn('REVOKED', str(selected))
        self.assertEqual(report['scopes']['memory']['active_count'], 206)

    def test_semantic_only_match_survives_and_cache_tracks_version_and_model(self):
        row = self.save('project:p', '方向误区', '电子运动方向需要复习')
        vectors = Vectors()
        selected, report = self.selector.retrieve('p', 't', '电荷漂移', embeddings=vectors, signature='v1')
        self.assertEqual(selected[0]['source_id'], row['id'])
        self.assertEqual(selected[0]['origin']['selection']['matched_terms'], [])
        self.assertIn('semantic_match', selected[0]['origin']['selection']['reasons'])
        self.selector.retrieve('p', 't', '电荷漂移', embeddings=vectors, signature='v1')
        self.assertEqual(len(vectors.documents), 1)
        changed = self.save('project:p', '方向误区', '电子运动方向已经明确')
        selected, _ = self.selector.retrieve('p', 't', '电荷漂移', embeddings=vectors, signature='v1')
        self.assertEqual(selected[0]['version'], str(changed['version']))
        self.assertEqual(len(vectors.documents), 2)
        self.selector.retrieve('p', 't', '电荷漂移', embeddings=vectors, signature='v2')
        self.assertEqual(len(vectors.documents), 3)

    def test_count_and_token_caps_and_session_scope(self):
        for n in range(5):
            self.save('project:p', '电路' + str(n), '电路复习 ' + '内容' * 25)
            self.save('session:t', '电路' + str(n), '电路当前安排')
        self.save('session:foreign', '电路', 'FOREIGN')
        selector = MemorySelector(self.store, replace(self.policy, project_top_k=2, session_top_k=1))
        selected, report = selector.retrieve('p', 't', '电路')
        self.assertEqual(sum(r['kind'] == 'memory' for r in selected), 2)
        self.assertEqual(sum(r['kind'] == 'session_memory' for r in selected), 1)
        selector = MemorySelector(self.store, replace(self.policy, token_budget=800))
        selected, report = selector.retrieve('p', 't', '电路')
        self.assertLessEqual(packet_tokens(selected), 800)
        self.assertGreater(report['omitted_count'], 0)
        self.assertNotIn('FOREIGN', str(selected))

    def test_no_match_does_not_fill_and_only_reference_queries_expand(self):
        self.save('project:p', '电路', '电路方向需要练习')
        recent = [{'role': 'user', 'content': '电路方向'}]
        selected, report = self.selector.retrieve('p', 't', '莎士比亚', recent=recent)
        self.assertFalse(selected); self.assertFalse(report['history_expanded'])
        selected, report = self.selector.retrieve('p', 't', '继续', recent=recent)
        self.assertTrue(selected); self.assertTrue(report['history_expanded'])

    def test_embedding_failure_and_partial_index_are_visible(self):
        class Broken(Vectors):
            def embed_documents(self, texts): raise TimeoutError('fixture')
        for n in range(3): self.save('project:p', str(n), '电子运动方向')
        selected, report = self.selector.retrieve('p', 't', '电子运动方向', embeddings=Broken())
        self.assertTrue(selected); self.assertEqual(report['warnings'][0]['reason'], 'embedding_failed')
        selector = MemorySelector(self.store, replace(self.policy, index_batch_limit=1))
        selected, report = selector.retrieve('p', 't', '电子运动方向', embeddings=Vectors())
        self.assertEqual(report['scopes']['memory']['pending_index_count'], 2)

    def test_correction_during_embedding_excludes_stale_result(self):
        row = self.save('project:p', '方向', '电子运动方向')
        store = self.store
        class Mutating(Vectors):
            def embed_query(self, text):
                store.revoke('project:p', row['id'])
                return super().embed_query(text)
        selected, report = self.selector.retrieve('p', 't', '电子运动方向', embeddings=Mutating())
        self.assertFalse(selected)
        self.assertEqual(report['omitted'][0]['reason'], 'version_changed')

    def test_index_time_limit_defers_work_and_preserves_keyword_results(self):
        self.save('project:p', '电路', '电子运动方向')
        vectors = Vectors()
        with patch('companion_harness.memory_selection.time.monotonic', side_effect=[0, 9]):
            selected, report = self.selector.retrieve('p', 't', '电子运动方向', embeddings=vectors)
        self.assertTrue(selected)
        self.assertFalse(vectors.documents)
        self.assertEqual(report['warnings'][0]['reason'], 'index_time_limit')
        self.assertEqual(report['scopes']['memory']['pending_index_count'], 1)

    def test_configurable_limits(self):
        with patch.dict('os.environ', {'PET_MEMORY_PROJECT_TOP_K':'3','PET_MEMORY_SESSION_TOP_K':'0',
                                      'PET_MEMORY_RETRIEVAL_TOKENS':'1000'}):
            policy = MemorySelectionPolicy.from_env()
            self.assertEqual((policy.project_top_k,policy.session_top_k,policy.token_budget),(3,0,3000))

    def test_settings_persist_selection_limits_and_validate_range(self):
        from settings_store import SettingsStore
        settings=SettingsStore(Path(self.tmp.name))
        values={'PET_MEMORY_PROJECT_TOP_K':3,'PET_MEMORY_SESSION_TOP_K':0}
        settings.save({'values':values})
        restored={f['key']:f['value'] for f in SettingsStore(Path(self.tmp.name)).public()['fields']}
        for key,value in values.items(): self.assertEqual(int(restored[key]),value)
        with self.assertRaises(ValueError): settings.save({'values':{'PET_MEMORY_PROJECT_TOP_K':-1}})


class MemoryInputTests(unittest.IsolatedAsyncioTestCase):
    def test_assembler_keeps_retrieval_order_even_when_later_card_has_keyword_overlap(self):
        from agent_core.context_assembly import ContextAssembler, ContextSource
        from langchain_core.messages import HumanMessage
        scope={'user_id':'u','project_id':'p','thread_id':'t','character_id':'c'}
        assembler=ContextAssembler(scope,'电路方向')
        for identifier,text in [('semantic-first','负电荷的定向移动'),('lexical-second','电路方向')]:
            assembler.add(ContextSource('memory',identifier,text,scope,priority=650,origin={'selector':'memory_retrieval'}))
        _,manifest=assembler.assemble([HumanMessage('电路方向')],actor='supervisor',step=1)
        self.assertEqual([s['source_id'] for s in manifest['selected']],['semantic-first','lexical-second'])

    async def test_semantic_match_reaches_all_roles_and_relationship_is_role_limited(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.context_assembly import RequestContext
        from langchain_core.messages import HumanMessage
        from types import SimpleNamespace
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'u', 'p', 't')
            ws.embeddings = Vectors(); ws.embedding_signature = 'fixture'
            fact = ws.memory.save('project:p','方向','电子运动方向',source_id='original')['memory']
            ws.memory.save('relationship:p:' + ws.character_id,'称呼','电子运动方向 ROLE-PRIVATE')
            ws.conversation.add_user('t', '电荷漂移', message_id='current')
            context = RequestContext(ws,'电荷漂移',{},SimpleNamespace(log=lambda *a,**k:None))
            context.load_history(exclude_message_id='current')
            await context.prepare_memory(None)
            calls = len(ws.embeddings.queries)
            await context.prepare_memory(None)
            self.assertEqual(len(ws.embeddings.queries),calls)
            for actor in ('supervisor','single','research','practice','learning'):
                result = context.assemble([HumanMessage('电荷漂移')],actor=actor,step=1)
                self.assertIn(fact['id'], str(result))
                self.assertEqual('ROLE-PRIVATE' in str(result), actor in ('supervisor','single'))
                self.assertEqual(context.manifests[-1]['memory_selection']['selected_count'], 2)


class MemoryBrowserTests(unittest.TestCase):
    def test_real_selection_manifest_badges_versions_and_raw_relationship_sources(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from uuid import uuid4
        from langchain_core.messages import HumanMessage
        from playwright.sync_api import sync_playwright, expect
        from agent_core.context_assembly import RequestContext
        from agent_core.context_inspector import ContextInputCapture
        from learning_eval.tests.test_context_inspector_ui import setup, REPORTS
        fixture = setup(self)
        ws = fixture.runtime.harness.workspace(fixture.session)
        ws.embeddings = Vectors(); ws.embedding_signature = 'fixture'
        fact = ws.memory.save('project:' + ws.project_id, '方向', '电子运动方向', source_id='evidence-message')['memory']
        scope = 'relationship:' + ws.project_id + ':' + ws.character_id
        for i in range(3): ws.memory.save(scope, str(i), f'角色约定{i}', source_id='relation-message')
        manager = SimpleNamespace(root=ws.root/'requests'/'memory-reader', request_id='memory-reader', log=lambda *a, **kw:None)
        context = RequestContext(ws, '电荷漂移', {}, manager); manager.context = context
        capture = ContextInputCapture(manager, ws)
        context.load_history(exclude_message_id='current')
        asyncio.run(context.prepare_memory(None))
        messages = context.assemble([HumanMessage('电荷漂移')], actor='supervisor', step=1)
        capture.on_chat_model_start({}, [messages], run_id=uuid4(), metadata={'phase':'supervisor'})
        with sync_playwright() as p, ExitStack() as resources:
            browser = p.chromium.launch(); resources.callback(browser.close)
            page = browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie}, viewport={'width':1440,'height':1000})
            errors=[]; page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url); page.locator('#open-context-inspector').click()
            page.locator('.ci-status').wait_for()
            page.get_by_role('button', name='装配来源', exact=True).click()
            expect(page.locator('.ci-memory-selection')).to_contain_text('事实卡检索')
            expect(page.locator('.ci-memory-selection')).to_contain_text('陪伴关系记忆：有效 3 条')
            card = page.locator('.ci-source-card').filter(has=page.locator('.ci-source-id', has_text=fact['id']))
            expect(card).to_contain_text('语义命中')
            card.locator('summary').click()
            expect(card).to_contain_text('来源版本：1')
            expect(card).to_contain_text('MemorySelector.retrieve')
            expect(card).to_contain_text('memory.sqlite')
            expect(page.locator('.ci-memory-selection')).not_to_contain_text('摘要来源清单')
            page.screenshot(path=str(REPORTS/'memory-selection-ui.png'), full_page=True)
            self.assertFalse(errors)


if __name__ == '__main__': unittest.main()
