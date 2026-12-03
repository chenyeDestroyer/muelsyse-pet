"""Linked-search retrieval and actual input presentation, isolated SQLite and deterministic vectors."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import HumanMessage, SystemMessage
from agent_core.conversation_store import ConversationStore
from agent_core.context_assembly import RequestContext, ContextAssembler
from agent_core.search_history import retrieve, ordered_materials
from record_search import RecordSearch


class Vectors:
    def __init__(self):
        self.documents = 0

    def embed_documents(self, texts):
        self.documents += len(texts)
        return [[1., 0.] if '迭代' in t else [0., 1.] for t in texts]

    def embed_query(self, text):
        return [1., 0.]


def seed(store, conversation, identity, topic, *, thread='t', linked=True, kind='practice_archive', answer=None):
    conversation.add_user(thread, '查找' + topic, identity)
    reply = conversation.add_assistant(thread, identity, answer or '找到了：1. '+topic, speaker_id='c')
    row = {'search_id': 'search-'+identity, 'resource_type': kind, 'query': topic,
           'original_text': '查找'+topic, 'created_at': '2026-11-07T00:00:00Z',
           'candidates': [{'resource_id': 'Q-'+identity, 'archive_id':'Q-'+identity, 'topic': topic,
                           'excerpt':topic, 'source_version':'v1'}]}
    if linked:
        row['trigger_message_id'] = identity
    with store.connect() as db:
        db.execute('INSERT INTO record_search_runs(user_id,thread_id,search_id,resource_type,created_at,payload) '
                   'VALUES(?,?,?,?,?,?)', (store.user_id, thread, row['search_id'], kind, row['created_at'], json.dumps(row)))
    return row, reply


class SearchHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'learning.sqlite'
        self.store=RecordSearch(self.path,'u')
        self.conversation=ConversationStore(self.path,'u')

    def retrieve(self, question, **kwargs):
        return retrieve(self.store,self.conversation,'t',question,**kwargs)

    def test_older_than_two_and_no_match_and_id_boundary(self):
        seed(self.store,self.conversation,'old','电流方向')
        for i in range(20):seed(self.store,self.conversation,'new'+str(i),'语言发音')
        rows,exchanges,stats=self.retrieve('电流方向')
        self.assertEqual([r['search_id'] for r in rows],['search-old'])
        self.assertIn('old',exchanges)
        self.assertEqual(stats['available_count'],21)
        self.assertEqual(self.retrieve('今天有点累')[0],[])
        self.assertEqual(self.retrieve('Q-old')[0][0]['search_id'],'search-old')
        self.assertEqual(self.retrieve('回顾Q-old那道')[0][0]['search_id'],'search-old')
        self.assertEqual(self.retrieve('Q-old2')[0],[])

    def test_semantic_only_cache_and_failure(self):
        seed(self.store,self.conversation,'old','迭代')
        seed(self.store,self.conversation,'noise','发音')
        backend=Vectors()
        self.assertEqual(self.retrieve('反复执行')[0],[])
        rows,_,stats=self.retrieve('反复执行',embeddings=backend,signature='fixed')
        self.assertEqual([r['search_id'] for r in rows],['search-old'])
        self.assertEqual(rows[0]['history_selection']['reasons'],['semantic_match'])
        self.assertEqual(stats['method'],'hybrid_rrf')
        self.retrieve('反复执行',embeddings=backend,signature='fixed')
        self.assertEqual(backend.documents,2)
        with patch.object(backend,'embed_query',side_effect=TimeoutError):
            rows,_,stats=self.retrieve('迭代',embeddings=backend,signature='fixed')
        self.assertEqual(rows[0]['search_id'],'search-old')
        self.assertIn('embedding_failed:TimeoutError',stats['warnings'])
        self.assertEqual(stats['method'],'bm25')

    def test_index_coverage_is_reported_and_progresses(self):
        for i in range(4):seed(self.store,self.conversation,str(i),'迭代')
        backend=Vectors()
        _,_,stats=self.retrieve('反复执行',embeddings=backend,index_limit=1)
        self.assertEqual(stats['pending_index_count'],3)
        _,_,stats=self.retrieve('反复执行',embeddings=backend,index_limit=1)
        self.assertEqual(stats['pending_index_count'],2)

    def test_embedding_calls_enter_existing_usage_ledger(self):
        from agent_core.usage import CURRENT_USAGE,UsageLedger
        seed(self.store,self.conversation,'old','迭代')
        ledger=UsageLedger();token=CURRENT_USAGE.set(ledger)
        try:
            self.retrieve('反复执行',embeddings=Vectors())
        finally:CURRENT_USAGE.reset(token)
        usage=ledger.snapshot()
        self.assertEqual(usage['calls'],2)
        self.assertEqual({row['label'] for row in usage['details']},{'search_history_embedding'})
        self.assertEqual(usage['missing_calls'],2)  # Fixture supplies no provider billing; keep it unknown.

    def test_scope_and_current_turn_excluded(self):
        seed(self.store,self.conversation,'other-thread','电流方向',thread='other')
        seed(RecordSearch(self.path,'other-user'),ConversationStore(self.path,'other-user'),'other-user','电流方向')
        seed(self.store,self.conversation,'current','电流方向')
        self.assertEqual(self.retrieve('电流方向',exclude_message_id='current')[0],[])
        self.assertEqual(self.conversation.read_exchange('t','other-thread'),[])

    def test_legacy_and_missing_message_never_guess(self):
        seed(self.store,self.conversation,'legacy','电流方向',linked=False)
        seed(self.store,self.conversation,'missing','电流方向')
        with self.conversation._connection() as db:
            db.execute('DELETE FROM lab_conversation_messages WHERE message_id=?',('missing',))
        rows,exchanges,_=self.retrieve('电流方向')
        self.assertEqual(exchanges,{})
        self.assertEqual({r['history_selection']['link_status'] for r in rows},{'legacy_unlinked','message_missing'})

    def test_continuation_uses_actual_reply_and_does_not_choose_second_search_hit(self):
        _,reply=seed(self.store,self.conversation,'old','电学',answer='1. Q-other 串联\n2. Q-old 电流方向')
        recent=self.conversation.context('t')['recent']
        rows,exchanges,stats=self.retrieve('刚才第二道，解释一下',recent=recent)
        self.assertIn('dialogue_reference',rows[0]['history_selection']['reasons'])
        self.assertEqual(stats['dialogue_status'],'linked')
        self.assertEqual(exchanges['old'][1]['content'],reply['content'])
        self.assertNotIn('selected_resource_id',rows[0])
        self.assertEqual(self.retrieve('改变话题练习法语',recent=recent)[0],[])

    def test_new_search_saves_program_bound_message_id(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.tools import build_tools
        from agent_core.tool_catalog import CURRENT_ACTOR, union_tools
        from agent_core.context import TurnContext,bind_turn
        ws=ProjectWorkspace(Path(self.temp.name)/'real','u','p','t')
        ws.learning.record('电流方向','review','正电荷方向')
        tool=next(t for t in union_tools(build_tools(ws)) if t.name=='record_search')
        token=CURRENT_ACTOR.set('learning')
        try:
            with bind_turn(TurnContext('u','t','original','原始问题',request_message_id='new-turn')):
                tool.invoke({'resource_type':'learning_record','query':'电流方向'})
        finally:CURRENT_ACTOR.reset(token)
        row=RecordSearch(ws.learning.database,'u').history('t')[0]
        self.assertEqual(row['trigger_message_id'],'new-turn')


class AssemblyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        from companion_harness.workspace import ProjectWorkspace
        self.ws=ProjectWorkspace(Path(self.temp.name),'u','p','t')
        self.ws.character_id='c'
        self.store=RecordSearch(self.ws.learning.database,'u')

    async def context(self,query):
        manager=SimpleNamespace(log=lambda *a,**kw:None)
        ctx=RequestContext(self.ws,query,{},manager)
        ctx.load_history(exclude_message_id='current')
        await ctx.prepare_search_history()
        return ctx

    async def test_old_exchange_restored_recent_deduplicated_roles_and_order(self):
        seed(self.store,self.ws.conversation,'old','电流方向',answer='1. Q-other\n2. Q-old <历史原文>')
        for i in range(8):
            self.ws.conversation.add_user('t','发音'+str(i),'u'+str(i))
            self.ws.conversation.add_assistant('t','u'+str(i),'发音回答'+str(i),speaker_id='c')
        ctx=await self.context('电流方向')
        self.assertEqual(len([s for s in ctx.assembler.sources if s.kind=='history_pair' and s.source_id=='old']),1)
        sources=deepcopy(ctx.assembler.sources)
        messages=ctx.assemble([SystemMessage('规则'),HumanMessage('电流方向')],actor='supervisor',step=1)
        materials=json.loads(messages[1].content.split('\n',1)[1])
        group=[s for s in materials if s.get('origin',{}).get('history_group_id')=='old']
        self.assertEqual([s['kind'] for s in group],['history_pair','record_search_context','history_pair'])
        self.assertEqual(group[0]['presentation_part'],'question')
        self.assertIn('2. Q-old',group[-1]['content'][0]['text'])
        self.assertEqual(ctx.assembler.sources,sources)
        child=ctx.assemble([HumanMessage('主Agent已确认目标，读取Q-old')],actor='practice',step=1)
        self.assertNotIn('Q-old <历史原文>',str(child))
        self.assertIn('record_search_context',str(child))
        self.assertFalse(any(s['kind'].startswith('history_') for s in ctx.manifests[-1]['selected']))
        self.assertNotIn('Q-old <历史原文>',str(ctx.assemble([HumanMessage('电流方向')],actor='research',step=1)))
        await ctx.prepare_search_history()
        self.assertEqual(len(ctx.assembler.sources),len(sources))

    async def test_recent_pair_reused_and_chronological_groups(self):
        seed(self.store,self.ws.conversation,'first','电流方向')
        seed(self.store,self.ws.conversation,'second','电流方向')
        ctx=await self.context('电流方向')
        self.assertEqual(len([s for s in ctx.assembler.sources if s.kind=='history_pair']),2)
        items=ordered_materials(list(reversed(ctx.assembler.sources)))
        self.assertEqual([s['origin']['history_group_id'] for s in items if s.get('presentation_part')=='question'],['first','second'])
        self.assertEqual([s.priority for s in ctx.assembler.sources if s.kind=='record_search_context'],[800,800])

    async def test_multiple_searches_keep_saved_order_and_source_types(self):
        row,_=seed(self.store,self.ws.conversation,'first','电流方向')
        row.update(search_id='search-followup',resource_type='practice_attempt',query='电流方向错误批改')
        with self.store.connect() as db:
            db.execute('INSERT INTO record_search_runs(user_id,thread_id,search_id,resource_type,created_at,payload) '
                       'VALUES(?,?,?,?,?,?)',('u','t',row['search_id'],row['resource_type'],row['created_at'],json.dumps(row)))
        ctx=await self.context('电流方向错误批改')
        items=ordered_materials(ctx.assembler.sources)
        self.assertEqual([s['source_id'] for s in items],['first','search-first','search-followup','first'])
        self.assertEqual([s['content']['resource_type'] for s in items if s['kind']=='record_search_context'],
                         ['practice_archive','practice_attempt'])

    async def test_raw_history_and_search_restore_full_pair_once(self):
        seed(self.store,self.ws.conversation,'old','电流方向',answer='BOUNDARY-ANSWER')
        # Eleven later messages leave only the old reply within the last twelve.
        for i in range(5):
            self.ws.conversation.add_user('t','别的话题','later'+str(i))
            self.ws.conversation.add_assistant('t','later'+str(i),'别的回答',speaker_id='c')
        self.ws.conversation.add_user('t','另一个问题','last')
        ctx=await self.context('电流方向')
        pairs=[s for s in ctx.assembler.sources if s.kind=='history_pair' and s.source_id=='old']
        self.assertEqual(len(pairs),1)
        self.assertEqual(len(pairs[0].content),2)
        self.assertFalse(any(s.kind=='history_summary' for s in ctx.assembler.sources))
        payload=ordered_materials(ctx.assembler.sources)
        self.assertEqual(json.dumps(payload).count('BOUNDARY-ANSWER'),1)

    async def test_partial_group_report_preserves_existing_capacity_rule(self):
        seed(self.store,self.ws.conversation,'large','电流方向',answer='原文'*8000)
        ctx=await self.context('电流方向')
        assembler=ContextAssembler(ctx.scope,'电流方向',window_tokens=4096,output_reserve=512)
        assembler.sources=ctx.assembler.sources
        messages,manifest=assembler.assemble([HumanMessage('电流方向')],actor='supervisor',step=1)
        group=next(g for g in manifest['history_groups'] if g['group_id']=='large')
        self.assertFalse(group['complete'])
        self.assertEqual(group['selected_count'],1)
        self.assertEqual(len([s for s in manifest['omitted'] if s['kind']=='history_pair']),1)

    async def test_request_entry_actual_model_input(self):
        from companion_harness.request_pipeline import run_turn
        from learning_eval.context_probe import ProbeModel
        seed(self.store,self.ws.conversation,'old','电流方向',answer='候选说明 ORIGINAL-ANSWER')
        for i in range(3):seed(self.store,self.ws.conversation,'extra'+str(i),'语言发音')
        model=ProbeModel()
        result=await run_turn(self.ws,'回顾电流方向题',model,{'name':'测试'},{'id':'fixture'},
            executor='single',message_id='current',learn_memory=False,web=False,vision=False)
        self.assertEqual(result['status'],'completed')
        text=model.calls[0]['text']
        self.assertIn('search-old',text)
        self.assertIn('ORIGINAL-ANSWER',text)
        self.assertNotIn('search-extra',text)
        event=next(e for e in result['events'] if e['event']=='context_assembled')
        self.assertEqual(event['search_history_selection']['selected_count'],1)


class BrowserTests(unittest.TestCase):
    def test_linked_sources_and_reasons_in_browser_with_public_transcript(self):
        from contextlib import ExitStack
        from uuid import uuid4
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_context_inspector_ui import setup, REPORTS
        from agent_core.context_inspector import ContextInputCapture
        fixture=setup(self)
        ws=fixture.runtime.harness.workspace(fixture.session)
        store=RecordSearch(ws.learning.database,ws.user_id)
        public=ws.conversation.transcript
        public.main.append(public.session_id,'你','查找声学反射')
        message_id='ui-'+str(public.main.messages(public.session_id)[-1]['position'])
        seed(store,ws.conversation,message_id,'声学反射',thread=ws.thread_id,
             answer='1. Q-other\n2. Q-history-browser <原始回答>')
        manager=SimpleNamespace(root=ws.root/'requests'/'search-history-browser',request_id='search-history-browser',log=lambda *a,**kw:None)
        ctx=RequestContext(ws,'声学反射',{},manager);manager.context=ctx
        ctx.load_history(exclude_message_id='current')
        asyncio.run(ctx.prepare_search_history())
        # The production public-body reference is resolved, not the empty index content.
        exchange=ws.conversation.read_exchange(ws.thread_id,message_id)
        self.assertIn('<原始回答>',exchange[-1]['content'])
        capture=ContextInputCapture(manager,ws)
        messages=ctx.assemble([SystemMessage('规则'),HumanMessage('声学反射')],actor='supervisor',step=1)
        identifier=uuid4()
        capture.on_chat_model_start({},[messages],run_id=identifier,metadata={'phase':'supervisor'})
        capture.finish(identifier,'completed',{'input_tokens':1,'output_tokens':1})
        with sync_playwright() as p, ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie},viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url)
            page.locator('#open-context-inspector').click()
            page.get_by_role('button',name='装配来源',exact=True).click()
            expect(page.locator('.ci-search-history')).to_contain_text('已关联原始问答')
            cards=page.locator('.ci-source-card')
            expect(cards).to_have_count(3)
            expect(cards.nth(0)).to_contain_text('当时用户提问')
            expect(cards.nth(2)).to_contain_text('当时助手回复')
            cards.nth(1).locator('summary').first.click()
            expect(page.locator('.ci-search-reasons')).to_contain_text('关键词匹配')
            expect(cards.nth(1).locator('.ci-source-locations')).to_contain_text('prepare_search_history')
            cards.nth(2).locator('summary').first.click()
            expect(cards.nth(2).locator('.ci-source-body')).to_contain_text('<原始回答>')
            REPORTS.mkdir(exist_ok=True)
            cards.nth(1).locator('summary').first.click()
            cards.nth(2).locator('summary').first.click()
            page.locator('.ci-detail').evaluate('(e)=>e.scrollTop=0')
            page.screenshot(path=str(REPORTS/'search-history-reasons.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':780})
            self.assertLessEqual(page.locator('#context-inspector').evaluate('(e)=>e.scrollWidth'),391)
            self.assertFalse(errors)


if __name__=='__main__':unittest.main()
