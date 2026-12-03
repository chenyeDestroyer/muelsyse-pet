import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

import httpx
from langchain_core.messages import AIMessageChunk, HumanMessage
from langchain_openai import ChatOpenAI
from agent_core.delivery import stream_supervisor, delivered_result
from agent_core.coordination import TaskManager, run_supervisor_result
from agent_core.usage import CURRENT_USAGE, UsageLedger, UsageCallback
from session_repository import SessionRepository


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_question_is_delivered_from_verified_unique_read(self):
        from types import SimpleNamespace
        from agent_core.delivery import deliver_original_question
        events=[]
        manager=SimpleNamespace(request_id='r', public_parts=['旧题概述'], on_event=events.append,
            workspace=SimpleNamespace(workflow=SimpleNamespace(read=lambda identifier: {'question':'原题正文\n最后一行要求'})),
            tasks={'t':{'request_id':'r','status':'success','result':{'successful_operations':[
                {'request':{'tool':'practice_records','arguments':{'action':'read','archive_id':'q1'}},'query_status':'found'}]}}},
            log=lambda *args,**kwargs:None)
        self.assertTrue(deliver_original_question(manager,'请回顾原题和答案'))
        self.assertIn('原题正文\n最后一行要求',''.join(e.get('text','') for e in events))
        self.assertIn('原题正文\n最后一行要求','\n'.join(manager.public_parts))
        self.assertFalse(deliver_original_question(manager,'请回顾原题和答案'))

    async def test_original_question_skips_ambiguous_and_summary_requests(self):
        from types import SimpleNamespace
        from agent_core.delivery import deliver_original_question
        op=lambda identifier:{'request':{'tool':'practice_records','arguments':{'action':'read','archive_id':identifier}},'query_status':'found'}
        manager=SimpleNamespace(request_id='r',public_parts=[],on_event=None,
            workspace=SimpleNamespace(workflow=SimpleNamespace(read=lambda i:{'question':i})),
            tasks={'t':{'request_id':'r','status':'success','result':{'successful_operations':[op('q1'),op('q2')]}}},log=lambda *a,**k:None)
        self.assertFalse(deliver_original_question(manager,'请回顾原题'))
        manager.tasks['t']['result']['successful_operations']=[op('q1')]
        self.assertFalse(deliver_original_question(manager,'只需概述原题，不必全文'))
        manager.tasks['t']['result']['source_checks']={'practice_records':{'observations':[
            {'action':'list','count':2,'query_status':'found','query':{'record_type':'archives'}}]}}
        self.assertFalse(deliver_original_question(manager,'请回顾原题'))

    async def test_original_question_supports_natural_recall_phrasing(self):
        from types import SimpleNamespace
        from agent_core.delivery import deliver_original_question
        def make_manager():
            return SimpleNamespace(request_id='r', public_parts=[], on_event=None,
                workspace=SimpleNamespace(workflow=SimpleNamespace(read=lambda identifier: {'question':'完整练习内容'})),
                tasks={'t':{'request_id':'r','status':'success','result':{'successful_operations':[
                    {'request':{'tool':'practice_records','arguments':{'action':'read','archive_id':'q1'}},'query_status':'found'}]}}},
                log=lambda *args,**kwargs:None)
        self.assertTrue(deliver_original_question(make_manager(),'把上次做过的题完整发给我'))
        self.assertTrue(deliver_original_question(make_manager(),'请把之前的题目原文贴出来'))
        self.assertFalse(deliver_original_question(make_manager(),'只总结之前的题目，不用展示原文'))

    async def test_created_practice_question_uses_saved_receipt_and_respects_no_display(self):
        from types import SimpleNamespace
        from agent_core.delivery import deliver_created_question
        events=[]
        manager=SimpleNamespace(request_id='r',public_parts=['已经创建'],on_event=events.append,
            tasks={'t':{'request_id':'r','status':'success','result':{'receipts':[
                {'saved':True,'archive_id':'q-new','question':'新题完整正文\n作答要求'}]}}},log=lambda *a,**k:None)
        self.assertFalse(deliver_created_question(manager,'出一道题保存，暂时不要展示题目'))
        self.assertTrue(deliver_created_question(manager,'出一道相似的新题保存到练习档案'))
        self.assertIn('新题完整正文\n作答要求',''.join(e.get('text','') for e in events))
        self.assertFalse(deliver_created_question(manager,'出一道相似的新题保存到练习档案'))

    async def test_explanation_is_streamed_before_save_and_wait_can_be_silent(self):
        from agent_core.coordination import _run_supervisor
        events = []
        with TemporaryDirectory() as folder:
            manager = TaskManager(Path(folder), on_event=events.append)
            async def save(agent, task, task_id):
                self.assertIn('实例属性属于各自实例。', ''.join(e.get('text', '') for e in events))
                self.assertFalse(any(e.get('status') == 'delivered' for e in events))
                return {'status': 'completed', 'receipts': [{'saved': True}], 'write_errors': []}
            manager.runner = save
            class Model:
                n = 0
                def bind_tools(self, tools): return self
                async def astream(self, messages, config=None):
                    n = self.n; self.n += 1
                    if n == 0:
                        yield AIMessageChunk(content='实例属性属于各自实例。', tool_call_chunks=[
                            {'name': 'start_task', 'args': json.dumps({'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'learning','task':'保存讲解','key':'save'}), 'id':'save','index':0}])
                    else:
                        yield AIMessageChunk(content='已保存。')
            result = await _run_supervisor(Model(), manager, '先讲解，再保存')
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(len(manager.tasks), 1)
            self.assertEqual(''.join(e.get('text','') for e in events if e['event']=='response_delta'),
                             '实例属性属于各自实例。\n\n已保存。')

    async def test_formal_harness_counts_execution_expression_memory_and_replay(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        with TemporaryDirectory() as folder:
            workspace = ProjectWorkspace(Path(folder), 'fixture', 'project', 'thread')
            for n in range(9):
                user = workspace.conversation.add_user('thread', f'旧问题{n}', message_id=f'old-{n}')
                workspace.conversation.add_assistant('thread', user['message_id'], '旧回答')
            requests = []
            async def handle(request):
                body = json.loads(request.content); requests.append(body)
                if body.get('stream'):
                    content = '这是一段新的正式回答。'
                    data = {'id':'x','object':'chat.completion.chunk','created':0,'model':'fixture','choices':[{'index':0,'delta':{'content':content},'finish_reason':None}]}
                    end = {**data, 'choices':[], 'usage':{'prompt_tokens':10,'completion_tokens':2,'total_tokens':12}}
                    return httpx.Response(200, headers={'content-type':'text/event-stream'}, content='data: '+json.dumps(data)+'\n\ndata: '+json.dumps(end)+'\n\ndata: [DONE]\n\n')
                content = '这是正式交付的回答。' if body['messages'][0]['content'].startswith('你是最终回复节点') else '[]'
                return httpx.Response(200,json={'id':'x','object':'chat.completion','created':0,'model':'fixture','choices':[{'index':0,'message':{'role':'assistant','content':content},'finish_reason':'stop'}],'usage':{'prompt_tokens':4,'completion_tokens':1,'total_tokens':5}})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                model = ChatOpenAI(model='fixture',api_key='fixture',base_url='https://fixture.invalid/v1',http_async_client=client,callbacks=[UsageCallback()],stream_usage=True)
                events = []
                result = await run_turn(workspace, '继续讲解', model, {'name':'测试','persona':'清晰'}, {'id':'fixture'}, emit=lambda k,d:events.append((k,d)), message_id='new', web=False, vision=False)
                self.assertEqual(result['status'],'completed', result)
                self.assertEqual(result['answer'], '这是正式交付的回答。')
                self.assertEqual({c['label'] for c in result['usage']['details']}, {'supervisor','final_response','memory'})
                self.assertEqual(result['usage']['total_tokens'],22)
                manifests = [e for e in result['events'] if e['event'] == 'context_assembled']
                self.assertEqual({m['actor'] for m in manifests}, {'supervisor', 'final_response', 'memory'})
                self.assertEqual(len(result['context_manifest_ids']), 3)
                self.assertTrue(all(not m['background_enabled'] for m in manifests if m['actor'] in ('final_response', 'memory')))
                self.assertEqual(workspace.conversation.result_for('thread', 'new')['context_manifest_ids'], result['context_manifest_ids'])
                self.assertEqual(''.join(d['text'] for k,d in events if k=='chunk'), result['answer'])
                before = len(requests)
                replay = await run_turn(workspace, '继续讲解', model, {'name':'测试'}, {'id':'fixture'}, message_id='new',web=False,vision=False)
                self.assertTrue(replay['replayed']); self.assertEqual(len(requests),before)
                self.assertEqual(replay['usage'],result['usage'])

    async def test_stream_before_model_finishes_and_tool_args_are_not_text(self):
        events = []
        class Model:
            async def astream(self, messages, config=None):
                yield AIMessageChunk(content='先讲第一段。')
                self_test.assertTrue(any(e.get('text') == '先讲第一段。' for e in events))
                yield AIMessageChunk(content='然后保存。', tool_call_chunks=[{'index': 0, 'id': 'tool1', 'name': 'check_task', 'args': '{"task_id":'}])
                yield AIMessageChunk(content='', tool_call_chunks=[{'index': 0, 'id': None, 'name': None, 'args': '"example"}'}])
        self_test = self
        with TemporaryDirectory() as folder:
            manager = TaskManager(Path(folder), on_event=events.append)
            reply = await stream_supervisor(Model(), [], manager, 1)
            self.assertEqual(reply.tool_calls[0]['args']['task_id'], 'example')
            self.assertEqual(''.join(e.get('text', '') for e in events if e['event'] == 'response_delta'), '先讲第一段。然后保存。')
            result = delivered_result(manager, {'answer': '保存失败', 'status': 'incomplete'})
            self.assertEqual(result['answer'], '先讲第一段。然后保存。\n\n保存失败')

    async def test_partial_survives_stream_error(self):
        class Model:
            async def astream(self, *args, **kwargs):
                yield AIMessageChunk(content='已显示')
                raise RuntimeError('fixture')
        with TemporaryDirectory() as folder:
            m = TaskManager(Path(folder))
            with self.assertRaises(RuntimeError): await stream_supervisor(Model(), [], m, 1)
            self.assertIn('已显示', delivered_result(m, {'answer': '失败'})['answer'])

    async def test_real_chatopenai_callback_tracks_stream_and_auxiliary_calls(self):
        ledger = UsageLedger(); token = CURRENT_USAGE.set(ledger)
        async def handle(request):
            body = json.loads(request.content)
            if body.get('stream'):
                packets = [dict(id='x', object='chat.completion.chunk', created=0, model='fixture', choices=[{'index': 0, 'delta': {'content': '回答'}, 'finish_reason': None}]),
                    dict(id='x', object='chat.completion.chunk', created=0, model='fixture', choices=[], usage={'prompt_tokens': 10, 'completion_tokens': 3, 'total_tokens': 13})]
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=''.join('data: '+json.dumps(p)+'\n\n' for p in packets)+'data: [DONE]\n\n')
            return httpx.Response(200, json={'id':'x','object':'chat.completion','created':0,'model':'fixture',
                'choices':[{'index':0,'message':{'role':'assistant','content':'辅助结果'},'finish_reason':'stop'}],
                'usage':{'prompt_tokens':5,'completion_tokens':2,'total_tokens':7}})
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                model = ChatOpenAI(model='fixture', api_key='fixture', base_url='https://fixture.invalid/v1',
                    http_async_client=client, callbacks=[UsageCallback()], stream_usage=True)
                async for _ in model.astream([HumanMessage(content='问题')], config={'tags':['usage:supervisor']}): pass
                await asyncio.gather(*(model.ainvoke([HumanMessage(content='辅助')], config={'tags':['usage:'+label]}) for label in ('research','memory','summary')))
            snapshot = ledger.snapshot()
            self.assertEqual(snapshot['calls'], 4)
            self.assertEqual(snapshot['total_tokens'], 34)
            self.assertEqual({r['label'] for r in snapshot['details']}, {'supervisor','research','memory','summary'})
        finally: CURRENT_USAGE.reset(token)

    async def test_ledger_dedup_missing_and_persistence(self):
        ledger = UsageLedger(); identifier = uuid4()
        ledger.start(identifier, ['usage:memory'])
        for _ in range(2): ledger.finish(identifier, {'input_tokens': 10, 'output_tokens': 2, 'total_tokens':12})
        ledger.start('missing', []); ledger.finish('missing', None)
        usage = ledger.snapshot()
        self.assertEqual(usage['total_tokens'],12); self.assertEqual(usage['missing_calls'],1)
        with TemporaryDirectory() as folder:
            path = Path(folder)/'sessions.sqlite'; repo = SessionRepository(path,'alice'); sid = repo.create()['session_id']
            repo.append(sid,'缪尔赛思','正文'); repo.save_delivery(sid,0,usage,[{'stage_id':'one','status':'delivered','title':'讲解'}])
            restored = SessionRepository(path,'alice').messages(sid)[0]
            self.assertEqual(restored['usage'], usage); self.assertEqual(restored['stages'][0]['title'],'讲解')
            with self.assertRaises(KeyError): SessionRepository(path,'bob').save_delivery(sid,0,{},[])


if __name__ == '__main__': unittest.main()

