from contextlib import closing
import importlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import nullcontext
from companion_harness.knowledge import KnowledgeStore
from companion_harness.ai_chunking import plan_chunks

BOOK='doc-'+'f'*24


class AIIndexTests(unittest.TestCase):
    def test_embedding_failure_can_resume_without_rechunking(self):
        from companion_harness.knowledge_ingestion import index_prepared
        from learning_eval.tests.test_ai_chunking import Planner
        class Embeddings:
            def __init__(self,fail):self.fail=fail
            def embed_documents(self,texts):
                if self.fail:raise RuntimeError('fixture unavailable')
                return [[1.,2.] for t in texts]
        with TemporaryDirectory() as tmp:
            root=Path(tmp);store=KnowledgeStore(root/'kb')
            class Documents:
                def _lock(self,identifier):return nullcontext()
                def _folder(self,identifier):return root
                def manifest(self,identifier):return {'document_id':BOOK,'name':'合成资料','version':'v1',
                    'pages':[{'page':1,'markdown':'第一段说明。\n\n第二段结论。'}]}
            p=Planner()
            first=index_prepared(Documents(),store,BOOK,planner=p,backend=Embeddings(True),signature='fake')
            self.assertEqual(first['vector_status'],'partial')
            p.calls.clear()
            second=index_prepared(Documents(),store,BOOK,planner=p,backend=Embeddings(False),signature='fake')
            self.assertEqual(second['vector_status'],'ready');self.assertEqual(p.calls,[])
            self.assertTrue(second['duplicate'])
    def test_cross_page_index_is_exact_searchable_idempotent_and_deletable(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.knowledge_ai_index'),'AI索引发布尚未实现')
        publish=importlib.import_module('companion_harness.knowledge_ai_index').publish_ai_index
        pages=[{'page':1,'markdown':'# 背景\n\n独立条件。'},{'page':2,'markdown':'重要结论：$$x=2$$'}]
        def planner(p):
            return {'headings':[], 'chunks':[{'start_id':p['fragments'][0]['id'],'end_id':p['fragments'][-1]['id'],
                    'title':'跨页条件与结论','heading_ids':[]}],'carry_last':False}
        with TemporaryDirectory() as tmp:
            root=Path(tmp);store=KnowledgeStore(root/'kb')
            plan=plan_chunks(pages,root/'cache',planner=planner)
            manifest={'document_id':BOOK,'name':'合成论文','version':'v1','pages':pages}
            first=publish(store,manifest,plan);again=publish(store,manifest,plan)
            self.assertFalse(first['duplicate']);self.assertTrue(again['duplicate'])
            hit=store.search('重要结论')['matches'][0]
            self.assertEqual((hit['page_start'],hit['page_end']),(1,2))
            self.assertEqual(len(hit['source_spans']),2)
            self.assertIn('独立条件',hit['excerpt'])
            # 更新被拒绝时旧索引仍然能查询。
            plan['chunks'][0]['text']='模型篡改正文'
            with self.assertRaises(ValueError):publish(store,manifest,plan)
            self.assertIn('重要结论',store.search('重要结论')['matches'][0]['excerpt'])
            store.delete(BOOK+':p0002')
            self.assertEqual(store.search('重要结论')['matches'],[])


if __name__=='__main__':unittest.main()
