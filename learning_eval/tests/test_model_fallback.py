"""真实OpenAI SDK/HTTP序列化，模拟服务响应；不使用真实密钥。"""
import asyncio
import importlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from langchain_core.messages import HumanMessage,ToolMessage
from agent_core.usage import UsageCallback,UsageLedger,CURRENT_USAGE


def reply(model='backup',content='备用回答',tool_calls=None,reasoning=None):
    message={'role':'assistant','content':content}
    if tool_calls:message['tool_calls']=tool_calls
    if reasoning:message['reasoning_content']=reasoning
    return httpx.Response(200,json={'id':'fixture','object':'chat.completion','model':model,
        'choices':[{'index':0,'message':message,'finish_reason':'tool_calls' if tool_calls else 'stop'}],
        'usage':{'prompt_tokens':10,'completion_tokens':3,'total_tokens':13}})


def failure(status):return httpx.Response(status,json={'error':{'message':'PRIVATE-error-body','type':'fixture'}})


def sse(text):
    chunk={'id':'stream-fixture','object':'chat.completion.chunk','model':'backup',
        'choices':[{'index':0,'delta':{'role':'assistant','content':text},'finish_reason':None}]}
    return ('data: '+json.dumps(chunk)+'\n\n').encode()


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('agent_core.model_fallback'),'尚未实现服务故障备用模型')
        return importlib.import_module('agent_core.model_fallback')

    def model(self,primary,backup,**options):
        api=self.api();self.calls=[]
        def handler(request):
            data=json.loads(request.content);self.calls.append((request.url.host,data,request.headers['authorization']))
            return primary(request,data) if request.url.host=='primary.test' else backup(request,data)
        transport=httpx.MockTransport(handler)
        sync=httpx.Client(transport=transport);asynchronous=httpx.AsyncClient(transport=transport)
        self.addCleanup(sync.close);self.addAsyncCleanup(asynchronous.aclose)
        b=api.MiniMaxChatOpenAI(model='MiniMax-M3.1-Flash',api_key='backup-test-key',base_url='https://backup.test/v1',
            max_retries=0,http_client=sync,http_async_client=asynchronous,openai_proxy='',stream_usage=True,
            callbacks=[UsageCallback(model='MiniMax-M3.1-Flash',provider='minimax')])
        return api.ServiceFallbackChatOpenAI(model='primary',api_key='primary-test-key',base_url='https://primary.test/v1',
            max_retries=0,http_client=sync,http_async_client=asynchronous,openai_proxy='',stream_usage=True,
            callbacks=[UsageCallback(model='primary',provider='primary')],fallback_model=b,**options)

    async def test_healthy_primary_does_not_call_backup(self):
        model=self.model(lambda *_:reply('primary','主回答'),lambda *_:reply())
        result=await model.ainvoke('hello')
        self.assertEqual(result.content,'主回答');self.assertEqual(len(self.calls),1)

    async def test_failure_switches_once_and_stays_on_backup_for_this_request(self):
        model=self.model(lambda *_:failure(503),lambda *_:reply())
        for expected in (3,6):
            token=CURRENT_USAGE.set(UsageLedger())
            try:
                await model.ainvoke('one');await model.ainvoke('two')
            finally:CURRENT_USAGE.reset(token)
            self.assertEqual(len(self.calls),expected)
        self.assertEqual([host for host,_,_ in self.calls],['primary.test','backup.test','backup.test']*2)
        self.assertTrue(all(auth=='Bearer '+('primary-test-key' if host=='primary.test' else 'backup-test-key')
                            for host,_,auth in self.calls))

    async def test_only_retryable_service_errors_switch(self):
        for status in (400,401,403,404,408,429,500,502,503,504):
            with self.subTest(status=status):
                model=self.model(lambda *_:failure(status),lambda *_:reply())
                if status in (400,401,403,404):
                    with self.assertRaises(Exception):await model.ainvoke('hello')
                    self.assertEqual(len(self.calls),1)
                else:
                    self.assertEqual((await model.ainvoke('hello')).content,'备用回答')
                    self.assertEqual(len(self.calls),2)

    async def test_backup_failure_escapes_without_loop(self):
        model=self.model(lambda *_:failure(503),lambda *_:failure(503))
        with self.assertRaises(Exception):await model.ainvoke('hello')
        self.assertEqual(len(self.calls),2)

    async def test_cancel_does_not_trigger_backup(self):
        model=self.model(lambda *_:reply(),lambda *_:reply());ready=asyncio.Event()
        async def waiting(*args,**kwargs):ready.set();await asyncio.Event().wait()
        with patch('agent_core.budget.BudgetedChatOpenAI._agenerate',waiting):
            task=asyncio.create_task(model.ainvoke('hello'))
            await asyncio.wait_for(ready.wait(),2);task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(len(self.calls),0)

    async def test_failed_and_backup_calls_are_separately_accounted_without_secret_log(self):
        events=[];ledger=UsageLedger(lambda kind,data:events.append((kind,data)))
        token=CURRENT_USAGE.set(ledger)
        try:
            model=self.model(lambda *_:failure(503),lambda *_:reply())
            await model.ainvoke('PRIVATE-user-text',config={'run_id':'11111111-1111-1111-1111-111111111111','tags':['usage:supervisor']})
        finally:CURRENT_USAGE.reset(token)
        self.assertEqual(ledger.snapshot()['calls'],2)
        self.assertEqual({c['provider'] for c in ledger.calls.values()},{'primary','minimax'})
        self.assertEqual(sorted(c['status'] for c in ledger.calls.values()),['completed','failed'])
        self.assertFalse(ledger.snapshot()['complete'])
        switches=[data for kind,data in events if kind=='trace' and data.get('event')=='model_fallback']
        self.assertEqual(len(switches),1)
        self.assertNotIn('PRIVATE',json.dumps(switches));self.assertNotIn('test-key',json.dumps(switches))

    async def test_tool_binding_reasoning_roundtrip_and_strict_compatibility(self):
        tc=[{'id':'C1','type':'function','function':{'name':'read_note','arguments':'{"note_id":"N1"}'}}]
        count=[]
        def backup(*_):
            count.append(1)
            return reply(tool_calls=tc,content='',reasoning='PRIVATE-thinking') if len(count)==1 else reply(content='已读取')
        model=self.model(lambda *_:failure(503),backup)
        schema={'type':'function','function':{'name':'read_note','strict':True,'parameters':{'type':'object',
            'properties':{'note_id':{'type':'string'}},'required':['note_id'],'additionalProperties':False}}}
        bound=model.bind_tools([schema])
        first=await bound.ainvoke([HumanMessage(content='读取')])
        self.assertEqual(first.tool_calls[0]['name'],'read_note');self.assertEqual(first.content,'')
        self.assertEqual(first.additional_kwargs['reasoning_content'],'PRIVATE-thinking')
        second=await bound.ainvoke([HumanMessage(content='读取'),first,ToolMessage(content='原笔记',tool_call_id='C1')])
        payload=self.calls[-1][1]
        self.assertEqual(payload['messages'][1]['reasoning_content'],'PRIVATE-thinking')
        self.assertNotIn('strict',payload['tools'][0]['function']);self.assertTrue(schema['function']['strict'])
        self.assertEqual(second.content,'已读取')

    async def test_stream_can_switch_before_any_chunk(self):
        raw=sse('备用流式回答')+b'data: [DONE]\n\n'
        model=self.model(lambda *_:failure(503),lambda *_:httpx.Response(200,content=raw,headers={'content-type':'text/event-stream'}))
        parts=[c.content async for c in model.astream('hello')]
        self.assertEqual(''.join(parts),'备用流式回答');self.assertEqual(len(self.calls),2)

    async def test_partial_stream_is_never_joined_to_another_model(self):
        class BrokenStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield sse('已经显示的半句')
                raise httpx.ReadError('PRIVATE-broken-stream')
        model=self.model(lambda *_:httpx.Response(200,stream=BrokenStream(),headers={'content-type':'text/event-stream'}),lambda *_:reply())
        parts=[]
        with self.assertRaises(Exception):
            async for chunk in model.astream('hello'):parts.append(chunk.content)
        self.assertEqual(''.join(parts),'已经显示的半句');self.assertEqual(len(self.calls),1)

    async def test_backup_capacity_checked_before_request(self):
        model=self.model(lambda *_:failure(503),lambda *_:reply(),fallback_window_tokens=2048)
        with self.assertRaises(self.api().FallbackContextError):await model.ainvoke('long '*5000)
        self.assertEqual(len(self.calls),1)

    async def test_backup_cannot_bypass_shared_budget(self):
        from agent_core.budget import EpisodeBudget,BudgetConfig,BudgetExceeded,budget_scope
        model=self.model(lambda *_:failure(503),lambda *_:reply())
        with budget_scope(EpisodeBudget(BudgetConfig(max_model_calls=1))):
            with self.assertRaises(BudgetExceeded):await model.ainvoke('hello')
        self.assertEqual(len(self.calls),1)

    async def test_stream_reasoning_is_retained_but_not_visible(self):
        chunk={'id':'r','model':'backup','choices':[{'index':0,'delta':{'role':'assistant','reasoning_content':'PRIVATE-thinking'},'finish_reason':None}]}
        raw=('data: '+json.dumps(chunk)+'\n\n').encode()+sse('公开回答')+b'data: [DONE]\n\n'
        model=self.model(lambda *_:failure(503),lambda *_:httpx.Response(200,content=raw,headers={'content-type':'text/event-stream'}))
        chunks=[c async for c in model.astream('hello')]
        self.assertEqual(''.join(c.content for c in chunks),'公开回答')
        self.assertEqual(''.join(c.additional_kwargs.get('reasoning_content','') for c in chunks),'PRIVATE-thinking')

    async def test_loader_keeps_keys_models_and_lifetimes_separate(self):
        import os
        from agent_core.agents import load_model
        from agent_core.model_lifecycle import model_client_scope
        from settings_store import _FIELD_MAP
        self.assertTrue(_FIELD_MAP['FALLBACK_API_KEY']['secret'])
        environment={'OPENAI_MODEL':'primary','OPENAI_API_KEY':'primary-test-key','OPENAI_BASE_URL':'https://primary.test/v1',
            'PET_MODEL_FALLBACK_ENABLED':'true','FALLBACK_MODEL':'MiniMax-M3.1-Flash','FALLBACK_API_KEY':'backup-test-key',
            'FALLBACK_BASE_URL':'https://backup.test/v1'}
        with patch.dict(os.environ,environment,clear=True),patch('settings_store.load_settings_environment'):
            async with model_client_scope():
                model=load_model();backup=model.fallback_model
                self.assertEqual(model.openai_api_key.get_secret_value(),'primary-test-key')
                self.assertEqual(backup.openai_api_key.get_secret_value(),'backup-test-key')
                self.assertIsNot(model.http_async_client,backup.http_async_client)
                self.assertNotIn('backup-test-key',repr(model))
                self.assertNotIn('fallback_model',model.model_dump())
                self.assertTrue(backup.extra_body['reasoning_split'])
                copied=model.model_copy(update={'model_kwargs':{'timeout':90}})
                self.assertIs(copied.fallback_model,backup)
            self.assertTrue(model.http_client.is_closed);self.assertTrue(backup.http_client.is_closed)
            self.assertTrue(model.http_async_client.is_closed);self.assertTrue(backup.http_async_client.is_closed)

    async def test_minimax_payload_does_not_mutate_bound_tool_schema(self):
        model=self.model(lambda *_:reply(),lambda *_:reply())
        schema={'type':'function','function':{'name':'echo','strict':True,
            'parameters':{'type':'object','properties':{},'additionalProperties':False}}}
        bound=model.fallback_model.bind_tools([schema])
        await bound.ainvoke('hello')
        self.assertTrue(bound.kwargs['tools'][0]['function'].get('strict'))
        self.assertNotIn('strict',self.calls[0][1]['tools'][0]['function'])

    async def test_optional_trace_observer_cannot_prevent_fallback(self):
        def observer(kind,data):
            if kind=='trace':raise RuntimeError('PRIVATE-observer-failure')
        ledger=UsageLedger(observer);token=CURRENT_USAGE.set(ledger)
        try:
            model=self.model(lambda *_:failure(503),lambda *_:reply())
            self.assertEqual((await model.ainvoke('hello')).content,'备用回答')
        finally:CURRENT_USAGE.reset(token)
        self.assertIn('fallback_observer_failed',ledger.snapshot()['issues'])

    async def test_saved_note_is_not_repeated_when_next_model_request_switches(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.request_pipeline import run_turn
        tc=[{'id':'save','type':'function','function':{'name':'write_note','arguments':json.dumps({
            'action':'create','title':'self笔记','content':'self指向当前实例。','operation_key':'one-note'})}}]
        count=[]
        def primary(*_):
            count.append(1)
            return reply('primary','',tc) if len(count)==1 else failure(503)
        model=self.model(primary,lambda *_:reply(content='笔记已保存。'))
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as folder:
            ws=ProjectWorkspace(Path(folder)/'work','u','p','t')
            result=await run_turn(ws,'保存一篇self笔记',model,{'name':'测试'},{'id':'fallback-fixture'},
                executor='single',web=False,vision=False,learn_memory=False)
            self.assertEqual(result['status'],'completed',result)
            self.assertEqual(len(ws.notes.list()),1)
        self.assertEqual([host for host,_,_ in self.calls],['primary.test','primary.test','backup.test'])


class FallbackTraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright=sync_playwright().start();cls.browser=cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.playwright.stop()

    def test_chinese_switch_event_omits_raw_fields(self):
        page=self.browser.new_page()
        try:
            page.add_script_tag(path=str(Path(__file__).resolve().parents[2]/'web/trace-view.js'))
            rows=page.evaluate('(records)=>TraceView.translate(records)',[{'event':'model_fallback',
                'primary_model':'primary','fallback_model':'MiniMax-M3.1-Flash','error_type':'APIConnectionError','status_code':503}])
            self.assertEqual(len(rows),1);self.assertIn('已切换备用模型',rows[0]['text'])
            self.assertEqual(rows[0]['tone'],'warning');self.assertNotIn('APIConnectionError',rows[0]['text'])
        finally:page.close()


if __name__=='__main__':unittest.main()
