"""Local regression for complete source text through registered tools, stores and the model boundary."""
import hashlib
import json
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_core.context import TurnContext, bind_turn
from agent_core.tools import build_tools
from companion_harness.documents import export_document, extract_document
from companion_harness.tools import build_extra_tools
from learning_eval.ablation import workspace_at


class LongSourceTools(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.ws = workspace_at(self.root)
        groups = [build_tools(self.ws)['research'], *build_extra_tools(self.ws).values()]
        self.tools = {tool.name: tool for group in groups for tool in group}

    def turn(self, message, identifier='source-message'):
        return TurnContext(self.ws.user_id, self.ws.thread_id, identifier, message)

    def test_long_export_and_uploaded_snapshot_round_trip_through_both_readers(self):
        text = '零件编号与说明\n' * 26000 + 'END-export-17 🐟'
        self.assertGreater(len(text), 200000)
        with bind_turn(self.turn('请导出完整文本。')):
            receipt = self.tools['document_write'].invoke({
                'filename': '说明.md', 'content': text, 'operation_key': 'long-report'})
        raw = (self.ws.outputs / receipt['filename']).read_bytes()
        self.assertEqual(raw, text.encode())
        imported = self.ws.import_attachment('复查.md', raw)
        for name in ('read_attachment', 'document_read'):
            result = self.tools[name].invoke({'filename': imported['filename']})
            self.assertEqual(result['content'], text)
            self.assertFalse(result['truncated'])
            self.assertEqual(result['source_version'], hashlib.sha256(raw).hexdigest())
        partial = self.tools['document_read'].invoke({'filename': imported['filename'], 'start': text.index('END-')})
        self.assertEqual(partial['content'], 'END-export-17 🐟')
        with self.assertRaises(ValueError):
            self.ws.import_attachment('无效.txt', b'\x00garbage')

    def test_excel_long_overall_content_round_trips_without_silent_per_cell_loss(self):
        values = ['row' + str(n) + 'q' * 22000 for n in range(10)]
        text = '\n'.join(values + ['END-sheet-28'])
        parsed = extract_document('rows.xlsx', export_document('rows.xlsx', text))['text']
        self.assertIn('A11: END-sheet-28', parsed)
        self.assertTrue(all(value in parsed for value in values))
        with self.assertRaisesRegex(ValueError, '32767'):
            export_document('rows.xlsx', 'a' * 32768)

    def test_office_export_preserves_long_document_and_final_slide(self):
        sections = ['Slide ' + str(index) + '\n' + 'v' * 2100 for index in range(1, 102)]
        sections[-1] += ' END-slide-101'
        text = '\n\n'.join(sections)
        for filename in ('long.docx', 'long.pptx'):
            with self.subTest(filename=filename):
                result = extract_document(filename, export_document(filename, text))
                self.assertIn('END-slide-101', result['text'])
                self.assertEqual(result['text'].count('v' * 2100), 101)
                self.assertFalse(result['truncated'])

    def test_knowledge_import_update_reopen_search_and_exact_document_read(self):
        text = ('alpha ' * 83400) + ' INDEX_TAIL_GINGER'
        imported = self.ws.import_attachment('guide.txt', text.encode())
        with bind_turn(self.turn('请将这个附件加入知识库。')):
            saved = self.tools['knowledge_manage'].invoke({'action': 'import', 'filename': imported['filename']})
        first = self.tools['knowledge_read'].invoke({'document_id': saved['id']})
        self.assertEqual(first['content'], text)
        self.assertTrue(first['complete'])
        new = text.replace('INDEX_TAIL_GINGER', 'INDEX_TAIL_SAFFRON')
        update = self.ws.knowledge.add(imported['filename'], new, 'asset:' + imported['filename'])
        self.assertEqual(saved['id'], update['id'])
        from companion_harness.knowledge import KnowledgeStore
        reopened = KnowledgeStore(self.ws.paths.knowledge)
        self.assertEqual(reopened.read(saved['id'])['content'], new)
        query = 'unmatched ' * 112 + 'INDEX_TAIL_SAFFRON'
        with patch('companion_harness.knowledge_reranking.enabled', return_value=False):
            match = self.tools['knowledge_search'].invoke({'query': query, 'source': 'project', 'context': 'none'})
        self.assertIn('INDEX_TAIL_SAFFRON', match['matches'][0]['excerpt'])
        self.assertEqual(reopened.read(saved['id'], start=new.index('INDEX_TAIL_'))['content'], 'INDEX_TAIL_SAFFRON')
        self.assertEqual(reopened.read(saved['id'], start=new.index('INDEX_TAIL_'), length=5)['content'], 'INDEX')
        self.assertEqual(reopened.search('INDEX_TAIL_GINGER')['count'], 0)

    def test_one_pdf_page_can_exceed_half_a_million_characters_and_still_replace_atomically(self):
        docid = 'doc-' + '9' * 24
        long = 'L' * 500020 + '\nEND-page-35'
        store = self.ws.knowledge
        store.replace_pdf(docid, '讲义', 'v1', [{'page': 1, 'markdown': '旧正文'}])
        store.replace_pdf(docid, '讲义', 'v2', [{'page': 1, 'markdown': long}])
        current = self.tools['knowledge_read'].invoke({'document_id': docid + ':p0001'})
        self.assertTrue(current['content'].endswith(long))
        self.assertTrue(current['complete'])
        with self.assertRaises(ValueError):
            store.replace_pdf(docid, '讲义', 'v3', [{'page': 2, 'markdown': '跳过第一页'}])
        self.assertEqual(current['source_version'], store.read(docid + ':p0001')['source_version'])

    def test_memory_remember_correct_read_and_revisions_keep_long_tail(self):
        text = '请保留我逐步讲解的偏好。' * 180 + 'END-memory-43'
        corrected = text.replace('43', '44')
        for value in (text, corrected):
            with bind_turn(self.turn('请记住我的原话：' + value, 'message-' + value[-2:])):
                receipt = self.tools['memory_profile'].invoke({
                    'action': 'remember', 'key': '讲解', 'content': value, 'quote': value})
                self.assertEqual(receipt['memory']['content'], value)
            fresh = self.tools['memory_profile'].invoke({'action': 'read'})
            self.assertEqual(fresh['project'][0]['content'], value)
            self.assertEqual(fresh['project'][0]['quote'], value)
        with closing(self.ws.memory.connect()) as db:
            before, after = db.execute('SELECT before_content,after_content FROM memory_revisions WHERE version=2').fetchone()
            self.assertEqual((before, after), (text, corrected))
        with bind_turn(self.turn('只授权源消息内的原话')):
            with self.assertRaisesRegex(ValueError, '逐字'):
                self.tools['memory_profile'].invoke({'action': 'remember', 'key': '未授权', 'content': text, 'quote': text})
        html = (Path(__file__).resolve().parents[2] / 'web/harness.html').read_text(encoding='utf-8')
        control = re.search(r'<textarea\b[^>]*\bid="memory-content"[^>]*>', html)
        self.assertIsNotNone(control)
        self.assertNotIn('maxlength', control[0].lower())

    def test_pdf_default_returns_remainder_and_explicit_sections_only_credit_rows_returned(self):
        from learning_eval.tests.test_long_pdf import make_pdf
        from companion_harness.document_store import save_json
        store = self.ws.documents
        docid = store.register('section-test.pdf', make_pdf(3))['document_id']
        sections = [{'section_id': f's{p}', 'page': p, 'markdown': ('chapter ' * 2600) + f'END-{p}'} for p in (1, 2, 3)]
        # Synthetic prepared manifest isolates the reader from optional OCR/vision services.
        folder = store._folder(docid)
        save_json(folder / 'document.json', {'version': 'version-test', 'sections': sections, 'warnings': []})
        for message, args, expected in [('all', {}, sections), ('later', {'start': 1}, sections[1:]),
                                        ('one', {'start': 1, 'limit': 1}, sections[1:2])]:
            turn = self.turn('阅读相应资料', message)
            with self.subTest(message=message), bind_turn(turn):
                result = self.tools['document_read_sections'].invoke({'document_id': docid, **args})
                self.assertEqual(result['sections'], expected)
                self.assertEqual(result['next_start'], 2 if message == 'one' else None)
                reads = json.loads((folder / 'reads.json').read_text(encoding='utf-8'))
                from agent_core.tool_catalog import CURRENT_ACTOR
                self.assertEqual(reads[store._read_key(turn, 'version-test', CURRENT_ACTOR.get())],
                                 [row['section_id'] for row in expected])
        with self.assertRaises(ValueError):
            self.tools['document_read_sections'].invoke({'document_id': docid, 'start': 3})


class LongToolMessage(unittest.IsolatedAsyncioTestCase):
    async def test_production_single_graph_passes_the_long_source_to_the_second_model_call(self):
        from langchain_core.messages import AIMessage, ToolMessage
        from companion_harness.request_pipeline import run_turn
        from learning_eval.tests.test_core_ablation import ScriptModel
        with tempfile.TemporaryDirectory() as root:
            ws = workspace_at(Path(root))
            text = 'a' * 100010 + '\nEND-source-tool-51'
            asset = ws.import_attachment('source.txt', text.encode())
            model = ScriptModel(responses=[
                AIMessage(content='', tool_calls=[dict(name='read_attachment', args={'filename': asset['filename']}, id='original')]),
                AIMessage(content='已读原文。')])
            run = await run_turn(ws, '只读 source.txt。', model, {'name': '测试'}, {'id': 'long-source'},
                                 web=False, vision=False, executor='single',
                                 learn_memory=False, skills_enabled=False)
            self.assertEqual(run['status'], 'completed')
            full = [json.loads(m.content)['content_blocks'][0]['text'] for m in model.seen[-1] if isinstance(m, ToolMessage)]
            self.assertEqual(full, [text])
