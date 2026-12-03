"""Unified L1 contracts: real SQLite, deterministic models and embeddings, no network."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_harness.memory import MemoryStore
from companion_harness.memory_selection import MemorySelector, MemorySelectionPolicy, packet_tokens
from learning_eval.tests.test_memory_reconciliation import ScriptedModel
from learning_eval.tests.test_memory_selection import Vectors


class L1RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore(Path(self.tmp.name) / 'memory.sqlite')

    def test_all_scopes_are_ranked_not_dumped_and_roles_are_isolated(self):
        for scope in ('project:p','preferences','relationship:p:c'):
            self.store.save(scope,'电路方向','电子运动方向需要举例')
            self.store.save(scope,'天文','天文专用偏好 UNRELATED')
        self.store.save('project:foreign','电路','FOREIGN')
        self.store.save('relationship:p:other','电路','OTHER-ROLE')
        items, report = MemorySelector(self.store).retrieve('p','t','电子运动方向',character='c')
        self.assertEqual({r['kind'] for r in items},{'memory','preference','relationship'})
        self.assertNotIn('UNRELATED',str(items));self.assertNotIn('FOREIGN',str(items))
        self.assertNotIn('OTHER-ROLE',str(items))
        self.assertEqual(report['layer'],'L1')

    def test_total_count_and_token_budget_apply_across_scopes(self):
        for scope in ('project:p','preferences','relationship:p:c'):
            for i in range(8):self.store.save(scope,str(i),'电路方向 '+'正文'*30)
        policy = replace(MemorySelectionPolicy(),total_top_k=3,token_budget=1500)
        items, report = MemorySelector(self.store,policy).retrieve('p','t','电路方向',character='c')
        self.assertLessEqual(len(items),3);self.assertLessEqual(packet_tokens(items),1500)
        self.assertGreater(report['omitted_count'],0)

    def test_semantic_only_global_preference_and_backend_failure(self):
        row=self.store.save('preferences','方向','电子运动方向')['memory']
        selector=MemorySelector(self.store)
        items,_=selector.retrieve('p','t','电荷漂移',character='c',embeddings=Vectors(),signature='fixture')
        self.assertEqual(items[0]['source_id'],row['id'])
        class Broken(Vectors):
            def embed_query(self,text):raise TimeoutError('fixture')
        items,report=selector.retrieve('p','t','电子运动方向',character='c',embeddings=Broken(),signature='fixture')
        self.assertTrue(items);self.assertTrue(any(w['reason']=='embedding_failed' for w in report['warnings']))

    def test_rrf_compares_scores_across_scopes_before_total_cap(self):
        self.store.save('project:p','方向','电子运动方向')
        both=self.store.save('preferences','方向','电荷漂移')['memory']
        selector=MemorySelector(self.store,replace(MemorySelectionPolicy(),total_top_k=1))
        items,_=selector.retrieve('p','t','电荷漂移',character='c',embeddings=Vectors())
        self.assertEqual(items[0]['source_id'],both['id'])

    def test_explanation_query_can_recall_general_style_without_embedding(self):
        row=self.store.save('preferences','explanation_order','讲解时先给生活例子再说明定义')['memory']
        self.store.save('preferences','旅行','旅行时喜欢海边 UNRELATED')
        items,report=MemorySelector(self.store).retrieve('p','t','什么是条件概率',character='c')
        self.assertTrue(any(x['source_id']==row['id'] for x in items))
        self.assertNotIn('UNRELATED',str(items))
        self.assertIn('explanation_style',report['query_hints'])


class L1UpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_message_concurrent_updates_commit_one_revision(self):
        with TemporaryDirectory() as folder:
            store=MemoryStore(Path(folder)/'memory.sqlite')
            row=store.save('project:p','时间','每天三十分钟')['memory']
            model=ScriptedModel(lambda _:[{'op':'update','scope':'project','memory_id':row['id'],
                'expected_version':1,'content':'每天四十分钟','quote':'以后每天四十分钟'}])
            results=await asyncio.gather(*[store.learn(model,'p','c','same','以后每天四十分钟') for _ in range(2)])
            self.assertEqual(store.list('project:p')[0]['version'],2)
            self.assertEqual(sum(bool(r.get('replayed')) for r in results),1)
            with closing(store.connect()) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM memory_update_runs').fetchone()[0],1)

    async def test_child_tool_can_search_and_explicitly_manage_shared_preferences(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.tools import build_extra_tools
        from agent_core.context import TurnContext, bind_turn
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t','c')
            tool=next(t for t in build_extra_tools(ws)['learning'] if t.name=='memory_profile')
            with bind_turn(TurnContext('u','t','remember','请记住所有项目的电路讲解都先举例')):
                saved=tool.invoke({'action':'remember','scope':'preferences','key':'电路讲解',
                    'content':'电路讲解先举例','quote':'所有项目的电路讲解都先举例'})
            found=tool.invoke({'action':'read','query':'电路讲解'})
            self.assertEqual(found['layer'],'L1')
            self.assertEqual(found['memories'][0]['source_id'],saved['memory']['id'])
            with bind_turn(TurnContext('u','t','forget','请忘掉这个跨项目电路偏好')):
                tool.invoke({'action':'forget','scope':'preferences','memory_id':saved['memory']['id']})
            self.assertEqual(ws.memory.list('preferences'),[])

    async def test_global_preference_uses_same_update_chain_and_real_id_version(self):
        with TemporaryDirectory() as folder:
            store=MemoryStore(Path(folder)/'memory.sqlite')
            row=store.save('preferences','讲解方式','以后先定义再举例')['memory']
            def response(messages):
                self.assertIn(row['id'],str(messages));self.assertIn('先定义再举例',str(messages))
                return [{'op':'update','scope':'preferences','memory_id':row['id'],'expected_version':1,
                         'content':'所有项目都先举例','quote':'所有项目都先举例'}]
            model=ScriptedModel(response)
            r=await store.learn(model,'p','c','m1','以后所有项目都先举例')
            self.assertTrue(r['saved'],r)
            reopened=MemoryStore(Path(folder)/'memory.sqlite')
            again=await reopened.learn(model,'p','c','m1','以后所有项目都先举例')
            self.assertTrue(again['replayed']);self.assertEqual(len(model.calls),1)
            self.assertEqual(reopened.list('preferences')[0]['version'],2)

    async def test_candidates_are_bounded_but_older_relevant_fact_is_found(self):
        with TemporaryDirectory() as folder:
            store=MemoryStore(Path(folder)/'memory.sqlite')
            row=store.save('project:p','电路方向','电子运动方向需要复习')['memory']
            for i in range(90):store.save('project:p',str(i),'天文噪声 '*20)
            def response(messages):
                text=str(messages[0].content)
                self.assertIn(row['id'],text)
                self.assertLess(text.count('天文噪声'),200)
                return []
            r=await store.learn(ScriptedModel(response),'p','c','m2','以后电路方向先画图')
            self.assertEqual(r['selection']['layer'],'L1')
            self.assertLessEqual(r['selection']['snapshot_count'],24)

    async def test_card_changes_rollback_when_receipt_commit_fails(self):
        with TemporaryDirectory() as folder:
            store=MemoryStore(Path(folder)/'memory.sqlite')
            model=ScriptedModel(lambda _:[{'op':'create','scope':'project','key':'时间',
                'content':'每天学习三十分钟','quote':'每天学习三十分钟'}])
            with patch.object(store,'_save_run',side_effect=OSError('receipt fixture')):
                result=await store.learn(model,'p','c','m3','以后每天学习三十分钟')
            self.assertFalse(result['saved']);self.assertEqual(store.list('project:p'),[])

    async def test_snapshot_version_cannot_be_bypassed_by_guessing_newer_version(self):
        with TemporaryDirectory() as folder:
            store=MemoryStore(Path(folder)/'memory.sqlite')
            row=store.save('project:p','解释','详细讲解')['memory']
            def response(_):
                store.save('project:p','解释','用户另一轮已纠正')
                return [{'op':'update','scope':'project','memory_id':row['id'],'expected_version':2,
                         'content':'尽量简洁','quote':'以后尽量简洁'}]
            r=await store.learn(ScriptedModel(response),'p','c','m4','以后尽量简洁')
            self.assertFalse(r['saved']);self.assertEqual(store.list('project:p')[0]['content'],'用户另一轮已纠正')


class L1AssemblyTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_preference_or_relation_full_dump_at_model_boundary(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.context_assembly import RequestContext
        from langchain_core.messages import HumanMessage
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t','c')
            good=ws.memory.save('preferences','方向','电子运动方向')['memory']
            ws.memory.save('preferences','天文','天文 UNRELATED-GLOBAL')
            ws.memory.save('relationship:p:c','称呼','星空 UNRELATED-ROLE')
            ctx=RequestContext(ws,'电子运动方向',{'memory':ws.memory.context('p','c')},SimpleNamespace(log=lambda *a,**k:None))
            ctx.load_history(exclude_message_id='current');await ctx.prepare_memory(None)
            data=ctx.assemble([HumanMessage('电子运动方向')],actor='supervisor',step=1)
            self.assertIn(good['id'],str(data));self.assertNotIn('UNRELATED',str(data))
            self.assertEqual(ctx.manifests[-1]['memory_selection']['layer'],'L1')


if __name__=='__main__':unittest.main()
