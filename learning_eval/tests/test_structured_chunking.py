"""结构分块的行为测试；全部为合成正文，不读取用户教材或访问服务。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from companion_harness.knowledge import KnowledgeStore
from companion_harness.pdf_transcription import math_spans


BOOK = 'doc-' + 'a' * 24


class StructuredChunkingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / 'reports')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = KnowledgeStore(self.root / 'kb')

    def chunks(self, page=1):
        with closing(self.store.connect()) as db:
            return [dict(r) for r in db.execute('SELECT * FROM chunks WHERE document_id=? ORDER BY part',
                                              (f'{BOOK}:p{page:04d}',))]

    def test_formula_and_question_conditions_are_not_cut(self):
        formula = '$$x=' + '+'.join('a_{' + str(i) + '}' for i in range(160)) + '$$'
        text = '1、解：设随机变量相互独立，且方差已知。\n\n' + '这是一段说明。' * 100 + '\n\n' + formula + '\n\n结论为零。\n\n2、解：另一道题。'
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page': 1, 'markdown': text}])
        chunks = self.chunks()
        for chunk in chunks:
            math_spans(chunk['text'])
        self.assertTrue(any(formula in c['text'] for c in chunks), '整条公式必须保留在某一块')
        hit = self.store.search('结论为零')['matches'][0]
        self.assertIn('设随机变量相互独立，且方差已知', hit['context']['content'])
        self.assertNotIn('另一道题', hit['context']['content'])
        self.assertTrue(hit['context']['complete'])

    def test_question_and_paragraph_chunks_keep_exact_source_offsets(self):
        text = '# 一、计算题\n\n1、解：设 $X=1$。\n\n所以 $Y=2$。\n\n2、解：设 $Z=3$。'
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page': 1, 'markdown': text}])
        rows = self.chunks()
        self.assertGreaterEqual(len(rows), 3)
        self.assertEqual(len({c['parent_id'] for c in rows if c['kind'] == 'question'}), 2)
        content = self.store.read(BOOK + ':p0001')['content']
        for row in rows:
            self.assertEqual(row['page_start'], 1)
            self.assertEqual(row['page_end'], 1)
            self.assertEqual(content[row['char_start']:row['char_end']], row['text'])
        self.assertEqual(''.join(c['text'] for c in rows), text)

    def test_cross_page_question_expansion_and_next_question_exclusion(self):
        pages = [
            {'page': 1, 'markdown': '二、计算题\n\n1、解：设白噪声方差为 $s^2$。\n\n先取期望。'},
            {'page': 2, 'markdown': '继续推导：自相关系数为 $2/3$。\n\n2、解：这是下一题，不能混入。'},
        ]
        self.store.replace_pdf(BOOK, '合成答案', 'v1', pages)
        hit = self.store.search('自相关系数')['matches'][0]
        ctx = hit['context']
        self.assertIn('白噪声方差', ctx['content'])
        self.assertIn('自相关系数', ctx['content'])
        self.assertNotIn('这是下一题', ctx['content'])
        self.assertEqual((ctx['page_start'], ctx['page_end']), (1, 2))
        self.assertEqual({s['page'] for s in ctx['source_spans']}, {1, 2})
        self.assertEqual(self.store.read(hit['parent_id'])['content'], ctx['content'])
        plain = self.store.search('自相关系数', context='none')['matches'][0]
        self.assertNotIn('context', plain)

    def test_long_formula_remains_atomic_and_budget_omission_is_explicit(self):
        formula = '$$' + '+'.join('x_{' + str(i) + '}' for i in range(1000)) + '$$'
        text = '1、解：超长公式。\n\n' + formula + '\n\n尾部关键词。'
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page': 1, 'markdown': text}])
        self.assertTrue(any(c['text'].strip() == formula and 'oversized_atom' in c['warnings'] for c in self.chunks()))
        result = self.store.search('尾部关键词', context_budget=400)
        ctx = result['matches'][0]['context']
        self.assertLessEqual(len(ctx['content']), 400)
        self.assertFalse(ctx['complete'])
        self.assertIsNotNone(ctx['next_start'])
        math_spans(ctx['content'])
        blocked = self.store.read(ctx['id'], start=ctx['next_start'], length=400)
        self.assertFalse(blocked['content'])
        self.assertGreater(blocked['required_chars'], 400)

    def test_context_budget_and_parent_deduplication(self):
        text = '1、解：共同关键词。\n\n' + '\n\n'.join('共同关键词第' + str(i) + '段。' + '甲' * 350 for i in range(20))
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page': 1, 'markdown': text}])
        result = self.store.search('共同关键词', limit=6, context_budget=2000)
        expanded = [m['context'] for m in result['matches'] if 'context' in m]
        self.assertEqual(len(expanded), 1)
        self.assertLessEqual(sum(len(c['content']) for c in expanded), 2000)
        self.assertTrue(result['context_truncated'])

    def test_unclosed_math_does_not_publish_partial_update(self):
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page': 1, 'markdown': '原正文 $x=1$。'}])
        with self.assertRaisesRegex(ValueError, '数学|公式'):
            self.store.replace_pdf(BOOK, '合成答案', 'v2', [{'page': 1, 'markdown': '损坏 $$x=1'}])
        self.assertIn('原正文', self.store.read(BOOK + ':p0001')['content'])

    def test_old_schema_migrates_and_same_digest_reindexes_once(self):
        root = self.root / 'old'; root.mkdir()
        with closing(sqlite3.connect(root / 'knowledge.sqlite')) as db, db:
            db.executescript('CREATE TABLE documents(id TEXT PRIMARY KEY,title TEXT,content TEXT,source TEXT,digest TEXT);'
                             'CREATE TABLE chunks(document_id TEXT,part INTEGER,text TEXT,vector TEXT,signature TEXT,PRIMARY KEY(document_id,part));')
            import hashlib
            db.execute('INSERT INTO documents VALUES(?,?,?,?,?)', ('old', '旧笔记', '完整 $x=1$。', 'old', hashlib.sha256('完整 $x=1$。'.encode()).hexdigest()))
            db.execute('INSERT INTO chunks VALUES(?,?,?,?,?)', ('old', 0, '完整 $x=1$。', '[1,0]', 'old'))
        store = KnowledgeStore(root)
        self.assertEqual(store.search('完整')['count'], 1)
        first = store.add('旧笔记', '完整 $x=1$。', 'old')
        self.assertFalse(first.get('duplicate', False))
        self.assertTrue(store.add('旧笔记', '完整 $x=1$。', 'old')['duplicate'])
        with closing(store.connect()) as db:
            row = dict(db.execute('SELECT * FROM chunks').fetchone())
            self.assertTrue(row['parent_id']); self.assertTrue(row['chunker_version'])
            self.assertIsNone(row['vector'])

    def test_read_pagination_never_slices_math_even_when_start_inside(self):
        formula = '$$' + 'x+' * 80 + '1$$'
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page': 1, 'markdown': '1、解：\n\n' + formula + '\n\n结尾。'}])
        parent = self.store.search('结尾')['matches'][0]['parent_id']
        full = self.store.read(parent)['content']
        page = self.store.read(parent, start=full.index('x+') + 5, length=500)
        self.assertEqual(page['start'], full.index('$$'))
        self.assertIn(formula, page['content'])
        math_spans(page['content'])

    def test_inline_math_fences_and_environments_keep_source_coverage(self):
        from companion_harness.knowledge_chunking import atoms, protected_spans
        text = ('普通段落。' * 120 + r'设 $x_{1}+y_{2}=3$，即 \(z=x+y\)。' +
                '\n\n$$a=1\n\nb=2$$\n\n' +
                r'\begin{align}x&=1\\y&=2\end{align}' +
                '\n\n```python\nprint("$unfinished")\n```\n\n最后一段。')
        ranges = protected_spans(text)
        pieces = atoms(text)
        self.assertEqual(''.join(a['text'] for a in pieces), text)
        for start, end in ranges:
            self.assertTrue(any(a['start'] <= start and a['end'] >= end for a in pieces))
        for a in pieces:
            protected_spans(a['text'])

    def test_decimal_and_substeps_do_not_start_new_questions(self):
        text = '1、解：条件。\n\n3.14 是近似值。\n\n（1）第一小问。\n\n①第一步。\n\n2、解：下题。'
        self.store.replace_pdf(BOOK, '合成答案', 'v1', [{'page':1, 'markdown':text}])
        hit = self.store.search('第一小问')['matches'][0]
        self.assertIn('条件', hit['context']['content'])
        self.assertNotIn('下题', hit['context']['content'])

    def test_rebuild_failure_keeps_parents_and_duplicate_preserves_vectors(self):
        pages=[{'page':1,'markdown':'1、解：条件与答案 $x=1$。'}]
        self.store.replace_pdf(BOOK,'合成答案','v1',pages)
        first=self.store.search('条件')['matches'][0]
        parent_id=first['parent_id']
        with closing(self.store.connect()) as db, db:
            db.execute('UPDATE chunks SET vector=?,signature=?',('[1,0]','fixture'))
        self.assertTrue(self.store.replace_pdf(BOOK,'合成答案','v1',pages)['duplicate'])
        with closing(self.store.connect()) as db, db:
            self.assertEqual(db.execute('SELECT vector FROM chunks LIMIT 1').fetchone()[0],'[1,0]')
            db.execute("CREATE TRIGGER reject_change BEFORE INSERT ON chunks WHEN NEW.text LIKE '%FAIL%' BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.replace_pdf(BOOK,'合成答案','v2',[{'page':1,'markdown':'1、解：FAIL。'}])
        self.assertEqual(self.store.search('条件')['matches'][0]['parent_id'],parent_id)
        self.assertIn('条件',self.store.read(parent_id)['content'])

    def test_tool_context_switch_and_role_assignment(self):
        from types import SimpleNamespace
        from companion_harness.tools import build_extra_tools
        self.store.replace_pdf(BOOK,'合成答案','v1',[{'page':1,'markdown':'1、解：条件 $x=1$，结论 $y=2$。'}])
        workspace=SimpleNamespace(knowledge=self.store,character_knowledge=KnowledgeStore(self.root/'character'),
                                  embeddings=None,embedding_signature='',documents=None)
        groups=build_extra_tools(workspace)
        for role in ('research','learning','practice'):
            self.assertIn('knowledge_search',{t.name for t in groups[role]})
        toolbox={t.name:t for t in groups['learning']}
        found=toolbox['knowledge_search'].invoke({'query':'结论','source':'project','context':'auto'})
        hit=found['matches'][0]
        self.assertTrue(hit['context']['complete'])
        self.assertIn('条件',toolbox['knowledge_read'].invoke({'document_id':hit['parent_id']})['content'])
        plain=toolbox['knowledge_search'].invoke({'query':'结论','source':'project','context':'none'})
        self.assertNotIn('context',plain['matches'][0])

    def test_deleted_page_cannot_survive_in_cross_page_context(self):
        self.store.replace_pdf(BOOK,'合成答案','v1',[
            {'page':1,'markdown':'1、解：必须删除的原条件。'},
            {'page':2,'markdown':'后续结论。'}])
        parent=self.store.search('后续结论')['matches'][0]['parent_id']
        self.store.delete(BOOK+':p0001')
        with self.assertRaises(ValueError):
            self.store.read(parent)
        self.assertNotIn('context',self.store.search('后续结论')['matches'][0])

    def test_search_excerpt_budget_does_not_slice_oversized_formula(self):
        text='1、解：\n\n$$超长关键词=' + 'x+' * 2500 + '1$$'
        self.store.replace_pdf(BOOK,'合成答案','v1',[{'page':1,'markdown':text}])
        result=self.store.search('超长关键词',context='none')
        hit=result['matches'][0]
        self.assertIn('$$超长关键词=' + 'x+' * 2500 + '1$$',hit['excerpt'])
        self.assertTrue(hit['excerpt_complete'])
        math_spans(hit['excerpt'])

    def test_embedding_receipts_use_provider_tokens_and_keep_failures(self):
        from types import SimpleNamespace
        from agent_core.usage import UsageLedger
        from .probe_embedding import ProbeEmbedding
        ledger=UsageLedger()
        response={'data':[{'index':0,'embedding':[1.,0.]}],
                  'usage':{'prompt_tokens':17,'total_tokens':17}}
        def create(**kwargs):
            if kwargs['input']==['FAIL']:raise RuntimeError('synthetic failure')
            return response
        backend=ProbeEmbedding(SimpleNamespace(embeddings=SimpleNamespace(create=create)),'fixture',ledger)
        self.assertEqual(backend.embed_query('synthetic'),[1.,0.])
        with self.assertRaises(RuntimeError):backend.embed_query('FAIL')
        ledger.close('failed')
        self.assertEqual(ledger.snapshot()['calls'],2)
        self.assertEqual(ledger.snapshot()['total_tokens'],17)
        self.assertFalse(ledger.snapshot()['complete'])
        self.assertEqual(ledger.snapshot()['details'][1]['status'],'failed')

    def test_long_chinese_paragraph_prefers_sentence_ends_without_spaces(self):
        from companion_harness.knowledge_chunking import atoms,read_window
        sentence='这是一句完整解释'+('甲'*70)+'。'
        text=sentence*50
        pieces=atoms(text)
        self.assertEqual(''.join(p['text'] for p in pieces),text)
        self.assertTrue(all(p['text'].endswith('。') for p in pieces))
        self.assertTrue(read_window(text,length=1000)['content'].endswith('。'))

    def test_reimport_during_embedding_cannot_attach_old_vector_to_new_text(self):
        self.store.replace_pdf(BOOK,'合成答案','v1',[{'page':1,'markdown':'1、解：旧条件。'}])
        owner=self
        class ChangedEmbedding:
            def embed_documents(self,texts):
                owner.store.replace_pdf(BOOK,'合成答案','v2',[{'page':1,'markdown':'1、解：新条件。'}])
                return [[1.,0.] for _ in texts]
            def embed_query(self,query):return [1.,0.]
        found=self.store.search('条件',embeddings=ChangedEmbedding(),signature='fixture')
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM chunks WHERE vector IS NOT NULL').fetchone()[0],0)
        self.assertIn('更新',found['warning'])
        self.assertFalse(found['matches'])


if __name__ == '__main__':
    unittest.main()
