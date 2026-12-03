"""Actually-read knowledge reuse, isolated stores, deterministic vectors/models and browser."""
import asyncio
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from langchain_core.messages import AIMessage,HumanMessage,SystemMessage,ToolMessage
from langchain_core.outputs import ChatGeneration,ChatResult
from companion_harness.workspace import ProjectWorkspace
from companion_harness.tools import build_extra_tools
from companion_harness.knowledge_snapshots import KnowledgeSnapshots
from agent_core.context_assembly import RequestContext
from agent_core.tool_catalog import union_tools
from learning_eval.context_probe import ProbeModel


class Vectors:
    def __init__(self):self.docs=0;self.queries=0
    def embed_documents(self,texts):
        self.docs+=len(texts)
        return [[1.,0.] if '迭代' in t else [0.,1.] for t in texts]
    def embed_query(self,text):self.queries+=1;return [1.,0.]


def read(ws, identifier, source='project', start=0):
    tool=next(t for t in union_tools(build_extra_tools(ws)) if t.name=='knowledge_read')
    args={'document_id':identifier,'source':source,'start':start}
    payload=tool.invoke(args)
    return {'name':'knowledge_read','args':args,'id':'read-'+identifier+'-'+str(start)},payload


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.ws=ProjectWorkspace(self.base,'u','p','t')
        self.store=KnowledgeSnapshots(self.ws)

    def test_only_actual_body_and_idempotent_restart_reuse(self):
        identifier=self.ws.knowledge.add('电流方向','正电荷移动方向。BODY-ELECTRIC')['id']
        self.assertEqual(self.store.select('电流方向')[0],[])
        call,payload=read(self.ws,identifier)
        self.assertEqual(self.store.remember(call,payload,message_id='u1'),1)
        self.store.remember(call,payload,message_id='u1')
        reopened=KnowledgeSnapshots(ProjectWorkspace(self.base,'u','p','t'))
        rows,stats=reopened.select('电流方向')
        self.assertEqual(stats['available_count'],1)
        self.assertEqual(rows[0]['content'],payload['content'])
        self.assertEqual(rows[0]['read_kind'],'document')
        self.assertTrue(rows[0]['complete'])
        self.assertEqual(rows[0]['message_id'],'u1')
        self.assertEqual(self.store.select('语言发音')[0],[])

    def test_empty_failed_and_unversioned_not_saved(self):
        call={'name':'knowledge_read','id':'x','args':{}}
        for payload in ({'query_status':'failed','content':'fake'}, {'query_status':'empty'},
                        {'query_status':'found','id':'fake','content':'unversioned'}):
            self.assertEqual(self.store.remember(call,payload),0)
        self.assertEqual(self.store.valid_rows()[0],[])

    def test_update_delete_and_no_stale_cached_selection(self):
        identifier=self.ws.knowledge.add('电学','旧正文电流方向')['id']
        call,payload=read(self.ws,identifier);self.store.remember(call,payload)
        cache={};self.assertEqual(len(self.store.select('电流',cache=cache)[0]),1)
        self.ws.knowledge.add('电学','新正文磁场方向',document_id=identifier)
        rows,stats=self.store.select('电流',cache=cache)
        self.assertEqual(rows,[]);self.assertEqual(stats['invalid'][0]['reason'],'source_changed')
        self.ws.knowledge.delete(identifier)
        self.assertEqual(self.store.select('电流')[1]['invalid'][0]['reason'],'source_missing')

    def test_user_project_session_character_isolation(self):
        for source,repo in [('project',self.ws.knowledge),('character',self.ws.character_knowledge)]:
            identifier=repo.add('电流方向',source+'正文')['id']
            call,payload=read(self.ws,identifier,source);self.store.remember(call,payload)
        for user,project,thread in [('other','p','t'),('u','other','t'),('u','p','other')]:
            self.assertEqual(KnowledgeSnapshots(ProjectWorkspace(self.base,user,project,thread)).select('电流方向')[0],[])
        other=KnowledgeSnapshots(ProjectWorkspace(self.base,'u','p','t','another-role'))
        rows,_=other.select('电流方向')
        self.assertEqual([r['knowledge_scope'] for r in rows],['project'])

    def test_shared_unselection_removes_candidate(self):
        item=self.ws.library.upload('声学.md','声学反射。'.encode())
        identifier=item['material_id'];self.ws.library.reference('p',identifier,True)
        call,payload=read(self.ws,identifier,'shared');self.store.remember(call,payload)
        self.assertEqual(len(self.store.select('声学')[0]),1)
        self.ws.library.reference('p',identifier,False)
        rows,stats=self.store.select('声学')
        self.assertEqual(rows,[]);self.assertEqual(stats['invalid'][0]['reason'],'source_not_authorized')

    def test_search_context_and_excerpt_ranges(self):
        identifier=self.ws.knowledge.add('电流方向','# 电流方向\n\n正电荷移动方向。')['id']
        tool=next(t for t in union_tools(build_extra_tools(self.ws)) if t.name=='knowledge_search')
        with patch.dict(os.environ,{'PET_KNOWLEDGE_RERANK_ENABLED':'false'}):
            args={'query':'电流方向','source':'project'};payload=tool.invoke(args)
        self.store.remember({'name':'knowledge_search','args':args,'id':'search1'},payload)
        rows,_=self.store.select('电流方向')
        self.assertTrue(rows)
        self.assertEqual(rows[0]['read_kind'],'context')
        self.assertEqual(rows[0]['document_id'],identifier)
        self.assertEqual(len(rows),1)  # Excerpt already covered by the returned parent text.
        call,payload=read(self.ws,rows[0]['read_id']);self.store.remember(call,payload)
        self.assertEqual(len(self.store.valid_rows()[0]),1)
        self.ws.knowledge.delete(identifier)
        self.assertEqual(self.store.select('电流方向')[0],[])

    def test_partial_read_preserves_start_and_completeness(self):
        identifier=self.ws.knowledge.add('声学','声学反射。'*5000)['id']
        call,payload=read(self.ws,identifier,start=12000);self.store.remember(call,payload)
        row=self.store.select('声学')[0][0]
        self.assertEqual(row['start'],12000)
        self.assertFalse(row['complete']);self.assertFalse(row['truncated'])

    def test_semantic_reuse_cache_failure_and_usage(self):
        from agent_core.usage import CURRENT_USAGE,UsageLedger
        identifier=self.ws.knowledge.add('迭代','迭代处理')['id']
        call,payload=read(self.ws,identifier);self.store.remember(call,payload)
        self.assertEqual(self.store.select('反复执行')[0],[])
        vectors=Vectors();self.ws.embeddings=vectors;self.ws.embedding_signature='fixture-v1'
        ledger=UsageLedger();token=CURRENT_USAGE.set(ledger)
        try:
            cache={};rows,stats=self.store.select('反复执行',cache=cache)
            self.assertEqual(rows[0]['selection']['reasons'],['semantic_match'])
            self.assertEqual(stats['method'],'hybrid_rrf')
            self.assertTrue(self.store.select('反复执行',cache=cache)[1]['selection_cached'])
            self.assertEqual((vectors.docs,vectors.queries),(1,1))
        finally:CURRENT_USAGE.reset(token)
        self.assertEqual({r['label'] for r in ledger.snapshot()['details']},{'knowledge_reuse_embedding'})
        self.assertFalse(ledger.snapshot()['complete'])
        with patch.object(vectors,'embed_query',side_effect=TimeoutError):
            rows,stats=self.store.select('迭代')
        self.assertEqual(len(rows),1);self.assertEqual(stats['method'],'bm25')


class ReadModel(ProbeModel):
    document_id: str=''
    async def _agenerate(self,messages,**kwargs):
        text='\n'.join(str(m.content) for m in messages)
        self.calls.append({'text':text})
        reused=any('knowledge_excerpt' in str(m.content) and 'BODY-REUSE' in str(m.content) for m in messages)
        read_done=any(isinstance(m,ToolMessage) for m in messages)
        reply=AIMessage('依据资料解释。') if reused or read_done else AIMessage('',tool_calls=[
            {'name':'knowledge_read','id':'read-live-path','args':{'document_id':self.document_id}}])
        reply.usage_metadata={'input_tokens':10,'output_tokens':2,'total_tokens':12}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class InputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.ws=ProjectWorkspace(Path(self.tmp.name),'u','p','t')
        self.identifier=self.ws.knowledge.add('电流方向','电流方向定义。BODY-REUSE')['id']
        self.ctx=RequestContext(self.ws,'解释电流方向',{},SimpleNamespace(log=lambda *a,**kw:None))

    async def test_same_turn_other_actor_receives_body_own_tool_not_duplicated(self):
        call,payload=read(self.ws,self.identifier)
        self.ctx.tool_result(call,payload,'success','research-1')
        core=[SystemMessage('规则'),HumanMessage('解释电流方向'),
              AIMessage('',tool_calls=[call]),ToolMessage(json.dumps(payload),tool_call_id=call['id'])]
        own=await self.ctx.prepare_model_input(core,actor='research',task_id='research-1',step=2)
        self.assertEqual(str(own).count('BODY-REUSE'),1)
        for role in ('supervisor','practice'):
            messages=await self.ctx.prepare_model_input([SystemMessage('规则'),HumanMessage('解释电流方向')],actor=role,step=1)
            self.assertIn('BODY-REUSE',str(messages))
            self.assertIn('knowledge_excerpt',str(messages))
        self.assertFalse(any(s.kind=='tool_evidence' for s in self.ctx.assembler.sources))
        self.assertEqual(core[-1].content,json.dumps(payload))

    async def test_version_rechecked_on_next_model_call(self):
        call,payload=read(self.ws,self.identifier);self.ctx.tool_result(call,payload,'success','r')
        args={'actor':'supervisor','step':1}
        self.assertIn('BODY-REUSE',str(await self.ctx.prepare_model_input([HumanMessage('电流方向')],**args)))
        self.ws.knowledge.add('电流方向','更新了定义',document_id=self.identifier)
        self.assertNotIn('BODY-REUSE',str(await self.ctx.prepare_model_input([HumanMessage('电流方向')],**args)))

    async def test_reused_receipt_requires_actual_input_and_current_version(self):
        from agent_core.agents import ScopedTools
        call,payload=read(self.ws,self.identifier)
        self.ctx.tool_result(call,payload,'success','research-1')
        manager=SimpleNamespace(context=self.ctx,request_id='r',current_stage='s',log=lambda *a,**kw:None,
            tasks={'practice-1':{'request_id':'r','status':'success','result':{}}})
        scope=ScopedTools([],manager,'practice-1',actor='practice')
        self.assertEqual(scope.source_checks()['knowledge']['status'],'not_queried')
        await self.ctx.prepare_model_input([HumanMessage('解释电流方向')],actor='practice',task_id='practice-1',step=1)
        checks=scope.source_checks()
        self.assertEqual(checks['knowledge']['status'],'reused')
        self.assertEqual(checks['knowledge']['observations'],[])
        self.assertEqual(checks['knowledge']['reused_sources'][0]['document_id'],self.identifier)
        self.assertEqual(self.ctx.reused_knowledge('another-task'),[])
        manager.tasks['practice-1']['result']['source_checks']=checks
        self.ws.knowledge.add('电流方向','定义已经变更',document_id=self.identifier)
        self.assertEqual(scope.source_checks()['knowledge']['status'],'not_queried')

    async def test_semantic_only_candidate_reaches_actual_input(self):
        identifier=self.ws.knowledge.add('迭代','迭代处理 SEMANTIC-ONLY')['id']
        call,payload=read(self.ws,identifier);self.ctx.tool_result(call,payload,'success','r')
        self.ws.embeddings=Vectors();self.ws.embedding_signature='fixture-v1'
        result=await self.ctx.prepare_model_input([HumanMessage('反复执行')],actor='practice',task_id='p',
            step=1,query='反复执行')
        self.assertIn('SEMANTIC-ONLY',str(result))
        self.assertTrue(self.ctx.reused_knowledge('p'))

    async def test_two_real_request_turns_use_snapshot_without_automatic_search(self):
        from companion_harness.request_pipeline import run_turn
        model=ReadModel(document_id=self.identifier)
        with patch.object(self.ws.knowledge,'search',side_effect=AssertionError('unexpected automatic search')):
            first=await run_turn(self.ws,'读取资料解释电流方向',model,{'name':'测试'},{'id':'fixture'},executor='single',
                message_id='first',learn_memory=False,web=False,vision=False)
            self.assertEqual(first['status'],'completed')
            self.assertEqual(len(model.calls),3)
            second=await run_turn(self.ws,'用一个例子继续解释电流方向',model,{'name':'测试'},{'id':'fixture'},executor='single',
                message_id='second',learn_memory=False,web=False,vision=False)
            self.assertEqual(second['status'],'completed')
            self.assertEqual(len(model.calls),5)
            self.assertNotIn('knowledge_read',second['tool_names'])
            self.assertIn('knowledge_excerpt',model.calls[-2]['text'])
        self.assertEqual(KnowledgeSnapshots(self.ws).select('电流方向')[1]['available_count'],1)


class BrowserTests(unittest.TestCase):
    def test_snapshot_reasons_ranges_and_source_links(self):
        from playwright.sync_api import sync_playwright,expect
        from learning_eval.tests.test_context_inspector_ui import setup,REPORTS
        from agent_core.context_inspector import ContextInputCapture
        fixture=setup(self);ws=fixture.runtime.harness.workspace(fixture.session)
        identifier=ws.knowledge.add('声学反射','声学反射 <原文>')['id']
        manager=SimpleNamespace(root=ws.root/'requests'/'knowledge-reuse',request_id='knowledge-reuse',log=lambda *a,**kw:None)
        ctx=RequestContext(ws,'声学反射',{},manager);manager.context=ctx
        call,payload=read(ws,identifier);ctx.tool_result(call,payload,'success','research-1')
        messages=asyncio.run(ctx.prepare_model_input([SystemMessage('规则'),HumanMessage('声学反射')],actor='supervisor',step=1))
        capture=ContextInputCapture(manager,ws);run=uuid4()
        capture.on_chat_model_start({},[messages],run_id=run,metadata={'phase':'supervisor'})
        capture.finish(run,'completed',{'input_tokens':1,'output_tokens':1})
        with sync_playwright() as p,ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie},viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url);page.locator('#open-context-inspector').click()
            page.get_by_role('button',name='装配来源',exact=True).click()
            expect(page.locator('.ci-knowledge-reuse')).to_contain_text('相关候选 1 项')
            card=page.locator('.ci-source-card');expect(card).to_have_count(1)
            card.locator('summary').first.click()
            expect(card.locator('.ci-knowledge-reasons')).to_contain_text('关键词匹配')
            expect(card.locator('.ci-source-locations')).to_contain_text('本会话已读知识快照')
            expect(card.locator('.ci-source-locations')).to_contain_text('KnowledgeSnapshots.select')
            expect(card.locator('.ci-source-body')).to_contain_text('<原文>')
            page.locator('.ci-knowledge-reuse').scroll_into_view_if_needed()
            REPORTS.mkdir(exist_ok=True);page.screenshot(path=str(REPORTS/'knowledge-reuse.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':780})
            self.assertLessEqual(page.locator('#context-inspector').evaluate('(e)=>e.scrollWidth'),391)
            self.assertFalse(errors)


if __name__=='__main__':unittest.main()
