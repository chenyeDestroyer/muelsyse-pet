"""Model-boundary capture, disk recovery and API scope; no provider calls."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4
import unittest

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import LLMResult, ChatGeneration
from agent_core.context_inspector import ContextInputCapture, input_blocks, list_inputs, read_input, compare_blocks


class ContextInspectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ws = SimpleNamespace(root=Path(self.temp.name), user_id='u', project_id='p', thread_id='t')
        self.events = []
        self.manager = SimpleNamespace(root=self.ws.root/'requests'/'r1', request_id='r1',
            context=SimpleNamespace(manifests=[]), log=lambda event, **kw:self.events.append((event, kw)))
        self.capture = ContextInputCapture(self.manager, self.ws)

    def start(self, *, task='', actor='supervisor', messages=None):
        identifier = uuid4()
        self.capture.on_chat_model_start({}, [messages or [SystemMessage('规则'), HumanMessage('用户问题')]],
            run_id=identifier, metadata={'phase':actor, 'task_id':task, 'ls_model_name':'fixture'},
            invocation_params={'tools':[{'type':'function','function':{'name':'read_note','parameters':{'type':'object'}}}], 'api_key':'never-store'})
        return str(identifier)

    def test_exact_order_tool_schema_and_error_pair_preserved(self):
        messages=[SystemMessage('规则'), HumanMessage('请求'), AIMessage(content='',tool_calls=[
            {'id':'c1','name':'read_note','args':{'note_id':'N1'}}]), ToolMessage('缺少资料', tool_call_id='c1',status='error')]
        identifier=self.start(messages=messages)
        data=read_input(self.ws,'r1',identifier)
        self.assertEqual([b['category'] for b in data['blocks']],['tools','system','user','assistant','tool_result'])
        self.assertEqual([b['message_index'] for b in data['blocks'][1:]],[0,1,2,3])
        self.assertIn('c1', data['blocks'][-1]['content'])
        self.assertIn('error', data['blocks'][-1]['content'])
        self.assertNotIn('never-store',json.dumps(data))

    def test_finished_usage_survives_reopen(self):
        identifier=self.start()
        response=LLMResult(generations=[[ChatGeneration(message=AIMessage(content='答案',usage_metadata={
            'input_tokens':12,'output_tokens':3,'total_tokens':15}))]])
        self.capture.on_llm_end(response,run_id=identifier)
        self.assertEqual(list_inputs(self.ws)['calls'][0]['status'],'completed')
        self.assertEqual(read_input(self.ws,'r1',identifier)['usage']['input_tokens'],12)

    def test_thread_user_project_isolation(self):
        identifier=self.start()
        for key in ('thread_id','project_id','user_id'):
            other=SimpleNamespace(**{**vars(self.ws),key:'foreign'})
            self.assertEqual(list_inputs(other)['total'],0)
            with self.assertRaises(KeyError):read_input(other,'r1',identifier)

    def test_path_traversal_rejected(self):
        for value in ('../r1','..','C:\\secret','a/b'):
            with self.assertRaises(ValueError):read_input(self.ws,value,'call')

    def test_concurrent_tasks_match_their_own_manifest(self):
        self.manager.context.manifests=[{'actor':'research','task_id':'T1','step':2,'manifest_id':'m1'},
            {'actor':'learning','task_id':'T2','step':3,'manifest_id':'m2'}]
        first=self.start(task='T1',actor='research');second=self.start(task='T2',actor='learning')
        self.assertEqual(read_input(self.ws,'r1',first)['manifest']['manifest_id'],'m1')
        self.assertEqual(read_input(self.ws,'r1',second)['step'],3)

    def test_background_and_handoff_categories(self):
        blocks=input_blocks([HumanMessage('材料',additional_kwargs={'context_origin':{'kind':'assembled_background'}}),
            HumanMessage('后台事件（参考数据）：交卷结果'),HumanMessage('原问题',additional_kwargs={'context_origin':{'kind':'current_user'}})],[])
        self.assertEqual([b['category'] for b in blocks],['context','context','user'])

    def test_comparison_add_remove_modify_and_roles(self):
        before=input_blocks([SystemMessage('规则'),HumanMessage('旧背景'),AIMessage('查资料'),
            ToolMessage('很长的原文',tool_call_id='read-1')],[])
        after=input_blocks([SystemMessage('规则'),AIMessage('查资料'),
            ToolMessage('压缩后的摘要',tool_call_id='read-1'),HumanMessage('新增交接')],[])
        diff=compare_blocks(before,after)
        self.assertEqual(diff['counts'],{'added':1,'removed':1,'modified':1,'moved':0,'repacked':0,'unchanged':2})
        self.assertEqual([b['protocol_role'] for b in before],['system','user','assistant','tool'])
        self.assertEqual(before[1]['message_type'],'HumanMessage')
        self.assertEqual(before[2]['message_type'],'AIMessage')

    def test_moves_and_duplicate_occurrences(self):
        before=input_blocks([HumanMessage('A'),HumanMessage('B'),HumanMessage('B'),HumanMessage('C')],[])
        after=input_blocks([HumanMessage('C'),HumanMessage('A'),HumanMessage('B')],[])
        diff=compare_blocks(before,after)
        self.assertEqual(diff['counts'],{'added':0,'removed':1,'modified':0,'moved':1,'repacked':0,'unchanged':2})
        self.assertEqual(sorted(r['before'] for r in diff['rows'] if r['before'] is not None),list(range(4)))
        self.assertEqual(sorted(r['after'] for r in diff['rows'] if r['after'] is not None),list(range(3)))

    def test_distinct_tool_call_results_are_not_false_edits(self):
        before=input_blocks([ToolMessage('原文',tool_call_id='one')],[])
        after=input_blocks([ToolMessage('原文',tool_call_id='two')],[])
        self.assertEqual(compare_blocks(before,after)['counts']['modified'],0)
        self.assertEqual(compare_blocks(before,after)['counts']['added'],1)

    def test_original_is_frozen_and_persisted(self):
        messages=[HumanMessage('原问题',id='u1')]
        self.manager.context.manifests=[{'actor':'supervisor','task_id':'','step':1}]
        self.capture.before_assembly(messages,[],actor='supervisor',step=1)
        messages[0].content='已被修改'
        identifier=self.start(messages=messages)
        data=read_input(self.ws,'r1',identifier)
        self.assertIn('原问题',data['original_blocks'][0]['content'])
        self.assertEqual(data['comparison']['counts']['modified'],1)
        meta=list_inputs(self.ws)['calls'][0]
        self.assertTrue(meta['has_original'])
        self.assertNotIn('original_blocks',meta)
        self.assertNotIn('comparison',meta)

    def test_baselines_are_scoped_to_actor_task_and_step(self):
        self.manager.context.manifests=[{'actor':'research','task_id':'T1','step':2},
            {'actor':'learning','task_id':'T2','step':2}]
        self.capture.before_assembly([HumanMessage('研究原问题')],[],actor='research',task_id='T1',step=2,system=SystemMessage('规则'))
        self.capture.before_assembly([HumanMessage('学习原问题')],[],actor='learning',task_id='T2',step=2)
        a=read_input(self.ws,'r1',self.start(actor='research',task='T1'))
        b=read_input(self.ws,'r1',self.start(actor='learning',task='T2'))
        self.assertIn('研究原问题',str(a['original_blocks']))
        self.assertNotIn('学习原问题',str(a['original_blocks']))
        self.assertIn('学习原问题',str(b['original_blocks']))
        self.assertEqual(a['original_blocks'][0]['message_type'],'SystemMessage')
        self.manager.context.manifests.append({'actor':'research','task_id':'T1','step':3})
        self.assertIsNone(read_input(self.ws,'r1',self.start(actor='research',task='T1'))['original_blocks'])

    def test_original_credentials_are_redacted(self):
        self.manager.context.manifests=[{'actor':'supervisor','step':1}]
        self.capture.before_assembly([HumanMessage('api_key=ORIGINAL-SECRET')],[],actor='supervisor',step=1)
        data=read_input(self.ws,'r1',self.start())
        self.assertNotIn('ORIGINAL-SECRET',json.dumps(data))

    def test_missing_original_is_explicit(self):
        data=read_input(self.ws,'r1',self.start())
        self.assertIsNone(data['original_blocks'])
        self.assertIsNone(data['comparison'])

    def test_history_repacked_into_background_is_not_marked_missing(self):
        from agent_core.context_assembly import ContextAssembler, ContextSource
        scope={'user_id':'u','project_id':'p','thread_id':'t','character_id':''}
        rows=[SystemMessage('规则'),HumanMessage('之前的问题',additional_kwargs={'context_history':{
            'kind':'history_message','source_id':'u0','group_id':'pair0'}}),
            AIMessage('之前的完整回答',additional_kwargs={'context_history':{
                'kind':'history_message','source_id':'a0','group_id':'pair0'}}),HumanMessage('这次的问题')]
        assembler=ContextAssembler(scope,'这次的问题')
        assembler.add(ContextSource('history_pair','pair0',[{'role':m.type,'source_id':m.additional_kwargs['context_history']['source_id'],'text':m.content} for m in rows[1:3]],scope))
        final,manifest=assembler.assemble(rows,actor='supervisor',step=1)
        before,after=input_blocks(rows,[]),input_blocks(final,[])
        diff=compare_blocks(before,after,manifest)
        self.assertEqual(diff['counts']['repacked'],2)
        self.assertEqual(diff['counts']['removed'],0)
        for row in diff['rows']:
            if row['status']=='repacked':self.assertEqual(after[row['embedded_after']]['message_index'],1)
        # Missing provenance or altered text must never claim exact preservation.
        before[1]['origin']['source_id']='another-message'
        wrong=compare_blocks(before,after,manifest)
        self.assertEqual(wrong['counts']['repacked'],1)
        self.assertEqual(wrong['counts']['removed'],1)
        self.manager.context.manifests=[manifest]
        self.capture.before_assembly(rows,[],actor='supervisor',step=1)
        identifier=self.start(messages=final)
        path=self.capture.root/(identifier+'.json')
        stored=json.loads(path.read_text(encoding='utf8'));stored['comparison']={'rows':[],'counts':{}}
        path.write_text(json.dumps(stored,ensure_ascii=False),encoding='utf8')
        unchanged=path.read_bytes()
        self.assertEqual(read_input(self.ws,'r1',identifier)['comparison']['counts']['repacked'],2)
        self.assertEqual(path.read_bytes(),unchanged)

    def test_real_history_omission_exposes_capacity_reason(self):
        from agent_core.context_assembly import ContextAssembler, ContextSource
        scope={'user_id':'u','project_id':'p','thread_id':'t','character_id':''}
        rows=[SystemMessage('规则'),HumanMessage('很长的历史正文。'*3000,additional_kwargs={'context_history':{
            'kind':'history_message','source_id':'old','group_id':'pair'}}),HumanMessage('当前问题')]
        assembler=ContextAssembler(scope,'当前问题',window_tokens=2000,output_reserve=100)
        assembler.add(ContextSource('history_pair','pair',[{'role':'human','source_id':'old','text':rows[1].content}],scope))
        final,manifest=assembler.assemble(rows,actor='supervisor',step=1)
        diff=compare_blocks(input_blocks(rows,[]),input_blocks(final,[]),manifest)
        removed=next(r for r in diff['rows'] if r['status']=='removed')
        self.assertEqual(removed['reason'],'capacity')
        self.assertEqual(diff['counts']['repacked'],0)

    def test_secrets_binary_and_hidden_reasoning(self):
        identifier=self.start(messages=[HumanMessage('Bearer abcdefghijk sk-123456789012345678 api_key=TOPSECRET'),
            AIMessage(content='公开正文',additional_kwargs={'reasoning_content':'HIDDEN-THOUGHT'}),
            HumanMessage(content=[{'type':'image_url','image_url':{'url':'data:image/png;base64,AAAA'}}])])
        content=json.dumps(read_input(self.ws,'r1',identifier),ensure_ascii=False)
        for token in ('abcdefghijk','sk-123456789012345678','TOPSECRET','HIDDEN-THOUGHT','base64,AAAA'):
            self.assertNotIn(token,content)
        self.assertIn('hidden_reasoning_omitted',content)

    def test_failure_and_corrupted_metadata(self):
        identifier=self.start();self.capture.on_llm_error(ValueError('x'),run_id=identifier)
        self.assertEqual(read_input(self.ws,'r1',identifier)['status'],'failed')
        (self.capture.root/'broken.meta.json').write_text('{',encoding='utf-8')
        self.assertEqual(list_inputs(self.ws)['total'],1)

    def test_api_uses_resolved_session_scope(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from web_api.sessions import router
        identifier=self.start()
        other=SimpleNamespace(**{**vars(self.ws),'thread_id':'other'})
        def workspace(sid):
            if sid not in ('one','two'):raise KeyError(sid)
            return self.ws if sid=='one' else other
        app=FastAPI();app.include_router(router)
        app.state.service=SimpleNamespace(runtime=SimpleNamespace(harness=SimpleNamespace(workspace=workspace)))
        with TestClient(app) as client:
            self.assertEqual(client.get('/api/sessions/one/model-inputs').json()['total'],1)
            self.assertEqual(client.get('/api/sessions/two/model-inputs').json()['total'],0)
            self.assertEqual(client.get('/api/sessions/one/model-inputs?limit=201').status_code,422)
            self.assertEqual(client.get(f'/api/sessions/one/model-inputs/r1/{identifier}').json()['actor'],'supervisor')

        # Browser JSON encodes query pairs as lists; exercise the real RPC adapter.
        from web_api.rpc import RpcGateway, RpcFault
        gateway=RpcGateway(app,port=lambda:8123,token=lambda:'fixture')
        async def check_rpc():
            result=await gateway.dispatch('model_inputs.get',{'path':{'session_id':'one'},
                'query':[['offset','0'],['limit','1']]})
            self.assertEqual(result['data']['calls'][0]['call_id'],identifier)
            with self.assertRaises(RpcFault):
                await gateway.dispatch('model_inputs.get',{'path':{'session_id':'one'},'query':[['limit','201']]})
        asyncio.run(check_rpc())


if __name__ == '__main__':unittest.main()
