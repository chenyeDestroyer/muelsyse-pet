"""个人共用资料库：临时合成资料、真实SQLite/工具/HTTP；不读取或上传用户教材。"""
import base64
from contextlib import closing
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from companion_harness.workspace import ProjectWorkspace


class Embeddings:
    def __init__(self):
        self.indexed = []
        self.queries = []

    def embed_documents(self, texts):
        self.indexed.extend(texts)
        return [[1., 0.] for _ in texts]

    def embed_query(self, text):
        self.queries.append(text)
        return [1., 0.]


class SharedLibraryTests(unittest.TestCase):
    def setUp(self):
        # 本机正式功能可开启；离线合成回归不能因此发出付费重排请求。
        rerank_environment = patch.dict(os.environ, {'PET_KNOWLEDGE_RERANK_ENABLED': 'false'})
        rerank_environment.start()
        self.addCleanup(rerank_environment.stop)
        self.tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / 'reports')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.workspace()
        self.assertTrue(hasattr(self.ws, 'library'), '尚未绑定个人共用资料库')

    def workspace(self, project='p1', user='u', role='muelsyse'):
        return ProjectWorkspace(self.root, user, project, 't-' + project, role)

    def upload(self, name='概率论.md', text='# 概率论\n\n条件方差公式为 $V=E[X^2]-E[X]^2$。'):
        return self.ws.library.upload(name, text.encode('utf-8'))

    def test_shared_store_is_bound_to_user_not_project_or_character(self):
        other = self.workspace('p2', role='other-role')
        foreign = self.workspace('p1', user='other-user')
        self.assertEqual(self.ws.library.knowledge.path, other.library.knowledge.path)
        self.assertNotEqual(self.ws.library.knowledge.path, foreign.library.knowledge.path)
        self.assertNotEqual(self.ws.knowledge.path, self.ws.library.knowledge.path)

    def test_unselected_material_never_searches_or_reads(self):
        book = self.upload()
        self.assertEqual(self.ws.shared_knowledge.search('条件方差')['matches'], [])
        with self.assertRaises(ValueError):
            self.ws.shared_knowledge.read(book['material_id'])
        self.ws.library.reference('p1', book['material_id'], True)
        hit = self.ws.shared_knowledge.search('条件方差')['matches'][0]
        self.assertIn('条件方差', self.ws.shared_knowledge.read(hit['parent_id'])['content'])
        self.ws.library.reference('p1', book['material_id'], False)
        with self.assertRaises(ValueError):
            self.ws.shared_knowledge.read(hit['parent_id'])

    def test_references_persist_per_project_and_do_not_copy_text(self):
        book = self.upload()
        self.ws.library.reference('p1', book['material_id'], True)
        self.assertTrue(self.workspace().shared_knowledge.search('条件方差')['matches'])
        other = self.workspace('p2')
        self.assertEqual(other.shared_knowledge.search('条件方差')['matches'], [])
        other.library.reference('p2', book['material_id'], True)
        self.assertTrue(other.shared_knowledge.search('条件方差')['matches'])
        with closing(other.knowledge.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM documents').fetchone()[0], 0)
        self.assertTrue(self.ws.library.catalog('p1')[0]['selected'])
        self.assertTrue(other.library.catalog('p2')[0]['selected'])

    def test_duplicate_upload_and_restart_preserve_cached_vectors(self):
        book = self.upload()
        self.assertEqual(self.upload()['material_id'], book['material_id'])
        self.assertEqual(len(self.ws.library.catalog('p1')), 1)
        self.ws.library.reference('p1', book['material_id'], True)
        embedding = Embeddings()
        self.ws.shared_knowledge.search('条件方差', embeddings=embedding, signature='fixture:v1')
        self.assertTrue(embedding.indexed)
        indexed = len(embedding.indexed)
        restarted = self.workspace()
        restarted.shared_knowledge.search('条件方差', embeddings=embedding, signature='fixture:v1')
        self.assertEqual(len(embedding.indexed), indexed)
        self.assertEqual(len(embedding.queries), 2)
        restarted.library.reference('p2', book['material_id'], True)
        self.workspace('p2').shared_knowledge.search('条件方差', embeddings=embedding, signature='fixture:v1')
        self.assertEqual(len(embedding.indexed), indexed)

    def test_new_process_reads_saved_references_and_vectors(self):
        book = self.upload()
        self.ws.library.reference('p1', book['material_id'], True)
        self.ws.shared_knowledge.search('条件方差', embeddings=Embeddings(), signature='fixture:v1')
        script = '''import json,sys
from contextlib import closing
from companion_harness.workspace import ProjectWorkspace
ws=ProjectWorkspace(sys.argv[1],'u','p1','new-process')
with closing(ws.library.knowledge.connect()) as db:
    n=db.execute('SELECT count(*) FROM chunks WHERE vector IS NOT NULL').fetchone()[0]
print(json.dumps({'selected':ws.library.catalog('p1')[0]['selected'],'vectors':n}))
'''
        result = subprocess.run([sys.executable, '-B', '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        recovered = json.loads(result.stdout)
        self.assertTrue(recovered['selected'])
        self.assertGreater(recovered['vectors'], 0)

    def test_filter_runs_before_embedding_and_hidden_book_does_not_occupy_top_k(self):
        selected = self.upload('已选.md', '共同关键词 条件方差 $V=1$。')
        self.upload('未选.md', '共同关键词 ' * 300 + 'PRIVATE-UNSELECTED')
        self.ws.library.reference('p1', selected['material_id'], True)
        embedding = Embeddings()
        result = self.ws.shared_knowledge.search('共同关键词', limit=1, embeddings=embedding, signature='fixture:v1')
        self.assertTrue(result['matches'])
        self.assertNotIn('PRIVATE-UNSELECTED', json.dumps(result))
        self.assertNotIn('PRIVATE-UNSELECTED', ''.join(embedding.indexed))

    def test_archive_revokes_all_references_but_keeps_source_and_cache(self):
        book = self.upload()
        for project in ('p1', 'p2'):
            self.ws.library.reference(project, book['material_id'], True)
        original = self.ws.library.asset(book['material_id'])
        self.ws.library.archive(book['material_id'])
        self.assertEqual(self.ws.library.catalog('p1'), [])
        self.assertEqual(self.workspace('p2').shared_knowledge.search('条件方差')['matches'], [])
        self.assertTrue(original.is_file())
        restored = self.upload()
        self.assertEqual(restored['material_id'], book['material_id'])
        self.assertFalse(self.ws.library.catalog('p1')[0]['selected'])

    def test_invalid_reference_cannot_expand_scope(self):
        book = self.upload()
        for identifier in ('../elsewhere', 'missing', book['material_id'] + ':p0001'):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.ws.library.reference('p1', identifier, True)
        with self.assertRaises(ValueError):
            self.ws.library.reference('p1', book['material_id'], 'false')

    def test_default_agent_search_includes_selected_shared_and_marks_source(self):
        from companion_harness.tools import build_extra_tools
        book = self.upload()
        self.ws.library.reference('p1', book['material_id'], True)
        groups = build_extra_tools(self.ws)
        tools = {t.name: t for t in groups['research']}
        for role in ('research', 'practice', 'learning'):
            self.assertIn('knowledge_search', {t.name for t in groups[role]})
        result = tools['knowledge_search'].invoke({'query': '条件方差'})
        hit = next(m for m in result['matches'] if m['knowledge_scope'] == 'shared')
        result = tools['knowledge_read'].invoke({'document_id': hit['parent_id'], 'source': 'shared'})
        self.assertIn('条件方差', result['content'])
        self.assertEqual(tools['knowledge_search'].invoke({'query': '条件方差', 'source': 'project'})['matches'], [])

    def test_pdf_reference_checks_cover_pages_context_and_original_source(self):
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        raw = io.BytesIO()
        writer.write(raw)
        book = self.ws.library.upload('合成.pdf', raw.getvalue())
        identifier = book['material_id']
        self.assertEqual(book['status'], 'registered')

        def index(documents, knowledge, document_id, **kwargs):
            return knowledge.replace_pdf(document_id, '合成.pdf', 'fixture-v1',
                [{'page': 1, 'markdown': '1、条件方差：设 $X$ 独立。\n\n结论 $V=1$。'}])

        with patch.object(self.ws.library.documents, 'prepare', return_value={'status': 'ready'}), \
                patch('companion_harness.knowledge_ingestion.index_prepared', side_effect=index):
            receipt = self.ws.library.prepare(identifier)
        self.assertEqual(receipt['status'], 'ready')
        self.ws.library.reference('p1', identifier, True)
        hit = self.ws.shared_knowledge.search('条件方差')['matches'][0]
        self.assertEqual(hit['page_start'], 1)
        self.assertIn('独立', self.ws.shared_knowledge.read(hit['parent_id'])['content'])
        self.assertTrue(self.ws.shared_document_store(identifier).artifact(identifier, 'source.pdf').is_file())
        other = self.workspace('p2')
        with self.assertRaises(ValueError):
            other.shared_document_store(identifier)

    def test_pdf_failure_is_persisted_and_does_not_claim_indexed(self):
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        raw = io.BytesIO()
        writer.write(raw)
        book = self.ws.library.upload('故障.pdf', raw.getvalue())
        with patch.object(self.ws.library.documents, 'prepare', side_effect=ValueError('fixture-parse-failure')):
            with self.assertRaises(ValueError):
                self.ws.library.prepare(book['material_id'])
        row = self.workspace().library.catalog('p1')[0]
        self.assertEqual(row['status'], 'failed')
        self.assertIn('ValueError', row['error'])
        self.assertTrue(self.ws.library.asset(book['material_id']).is_file())

    def test_prior_process_processing_state_is_reported_as_interrupted(self):
        book = self.upload()
        self.ws.library._update(book['material_id'], status='processing', run_owner='previous-process')
        self.assertEqual(self.workspace().library.catalog('p1')[0]['status'], 'interrupted')

    def test_usage_journal_failure_still_persists_failed_import(self):
        from agent_core.usage_journal import UsagePersistenceError
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        raw = io.BytesIO()
        writer.write(raw)
        book = self.ws.library.upload('账本故障.pdf', raw.getvalue())
        with patch.object(self.ws.library.documents, 'prepare', side_effect=ValueError('fixture')), \
                patch('agent_core.usage.UsageLedger.close', side_effect=UsagePersistenceError('fixture-journal')):
            with self.assertRaises((ValueError, UsagePersistenceError)):
                self.ws.library.prepare(book['material_id'])
        self.assertEqual(self.ws.library.catalog('p1')[0]['status'], 'failed')

    def test_real_local_pdf_pipeline_and_ai_boundaries_publish_to_shared_store(self):
        import pymupdf
        from learning_eval.tests.test_ai_chunking import Planner
        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((72, 80), 'Conditional variance measures uncertainty. The variance is one.')
        raw = document.tobytes()
        document.close()
        book = self.ws.library.upload('本地合成.pdf', raw)
        planner, embeddings = Planner(), Embeddings()
        with patch('companion_harness.ai_chunking.model_planner', return_value=(planner, {'model': 'fixture'})), \
                patch('companion_harness.knowledge_ingestion.embedding_backend', return_value=(embeddings, 'fixture:v1')), \
                patch('agent_core.agents.load_model', side_effect=AssertionError('禁止真实模型请求')):
            first = self.ws.library.prepare(book['material_id'])
            indexed = len(embeddings.indexed)
            second = self.ws.library.prepare(book['material_id'])
        self.assertEqual(first['status'], 'ready')
        self.assertEqual(first['chunker_version'], 'ai-boundaries-v1')
        self.assertEqual(first['vector_status'], 'ready')
        self.assertTrue(indexed)
        self.assertEqual(len(embeddings.indexed), indexed)
        self.assertEqual(second['status'], 'ready')
        self.ws.library.reference('p1', book['material_id'], True)
        hit = self.ws.shared_knowledge.search('variance')['matches'][0]
        self.assertEqual(hit['page_start'], 1)
        self.assertIn('variance', self.ws.shared_knowledge.read(hit['parent_id'])['content'])
        manifest = self.ws.library.documents.manifest(book['material_id'])
        self.assertTrue(self.ws.library.documents.artifact(book['material_id'], manifest['pages'][0]['image_file']).is_file())


class SharedLibraryHTTPTests(unittest.TestCase):
    def test_real_http_upload_reference_read_and_scope_rejection(self):
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fixture = FastAPIWebTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        session = fixture.session
        def action(**data):
            return fixture.json_request('/api/harness/action', {'session_id': session, **data})
        status, book = action(action='library_upload', name='共享.md',
                              content_base64=base64.b64encode('条件方差 $V=1$'.encode()).decode())
        self.assertEqual(status, 200, book)
        self.assertEqual(book['status'], 'ready')
        status, result = action(action='library_reference', id=book['material_id'], selected=True)
        self.assertEqual(status, 200, result)
        status, state = fixture.json_request('/api/harness/state?session=' + session)
        self.assertEqual(status, 200)
        self.assertTrue(state['shared_library'][0]['selected'])
        status, read = action(action='library_read', id=book['material_id'])
        self.assertIn('条件方差', read['content'])
        status, _ = action(action='library_reference', id='../../foreign', selected=True)
        self.assertEqual(status, 400)
        status, _ = fixture.json_request('/api/harness/action', {'session_id': session, 'action': 'library_reference',
            'id': book['material_id'], 'selected': True}, authenticated=False)
        self.assertEqual(status, 403)


class SharedLibraryModelInputTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_shared_evidence_reaches_actual_model_messages_only_in_read_session(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.knowledge_snapshots import KnowledgeSnapshots
        from learning_eval.tests.test_knowledge_snapshots import read
        from learning_eval.context_probe import ProbeModel
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'u', 'p1', 't1')
            book = ws.library.upload('合成知识.md', '条件方差：SHARED-EVIDENCE-V1，$V=1$。'.encode())
            ws.library.reference('p1', book['material_id'], True)
            for project in ('p1', 'p2'):
                current = ProjectWorkspace(Path(folder), 'u', project, 't-' + project)
                if project == 'p1':
                    call, payload = read(current, book['material_id'], 'shared')
                    KnowledgeSnapshots(current).remember(call, payload)
                model = ProbeModel()
                result = await run_turn(current, '请只读解释条件方差，参考已选资料。', model,
                    {'name': '测试'}, {'id': 'fixture'}, executor='single',
                    web=False, vision=False, learn_memory=False)
                self.assertEqual(result['status'], 'completed', result)
                text = '\n'.join(call['text'] for call in model.calls)
                self.assertEqual('SHARED-EVIDENCE-V1' in text, project == 'p1')


class SharedLibraryBrowserTests(unittest.TestCase):
    def test_browser_upload_toggle_preview_and_project_isolation(self):
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fixture = FastAPIWebTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir = Path(__file__).resolve().parents[2] / 'web'
        project = fixture.runtime.repository.create_project('合成共享测试项目B')
        second = fixture.runtime.repository.create('第二个项目会话', project_id=project['project_id'])
        fixture.start()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={'width': 1250, 'height': 950})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(fixture.service.url + 'harness.html?tab=shared&session=' + fixture.session)
            expect(page.get_by_role('heading', name='个人共用资料库', exact=True)).to_be_visible()
            # The initial state is delivered over RPC. The static heading can appear before upload is bound.
            expect(page.locator('#library-summary')).to_contain_text('个人书架共 0 份资料', timeout=15000)
            page.locator('#library-upload').set_input_files({'name': '跨学科合成教材.md',
                'mimeType': 'text/markdown', 'buffer': '# 概率论\n\n条件方差公式 $V=1$。'.encode()})
            card = page.locator('#library-books .card').filter(has_text='跨学科合成教材.md')
            expect(card).to_be_visible(timeout=15000)
            checkbox = card.get_by_role('checkbox')
            expect(checkbox).not_to_be_checked()
            checkbox.check()
            expect(checkbox).to_be_checked()
            expect(page.locator('#library-summary')).to_contain_text('已引用 1 份')
            card.get_by_role('button', name='查看正文').click()
            expect(page.locator('#editor-content')).to_have_value('# 概率论\n\n条件方差公式 $V=1$。')
            page.locator('#editor .close').click()
            page.reload()
            expect(page.locator('#library-books input[type=checkbox]')).to_be_checked()
            page.locator('#session-picker').select_option(second['session_id'])
            expect(page.locator('#library-books input[type=checkbox]')).not_to_be_checked()
            page.locator('#library-books input[type=checkbox]').check()
            expect(page.locator('#library-summary')).to_contain_text('已引用 1 份')
            page.screenshot(path=str(Path(__file__).resolve().parents[1] / 'reports' / 'shared-library-browser.png'), full_page=True)
            self.assertEqual(errors, [])
            browser.close()


if __name__ == '__main__':
    unittest.main()
