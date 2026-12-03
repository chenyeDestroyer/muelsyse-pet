"""模型输入投影合同；固定摘要函数、真实消息对象，无外部模型请求。"""
import importlib
import importlib.util
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage,HumanMessage,SystemMessage,ToolMessage,messages_to_dict


def read_pair(number,body=None,name='read_note',**payload_changes):
    identifier='call-'+str(number)
    call={'name':name,'id':identifier,'args':{'note_id':'N-'+str(number)}}
    payload={'id':'N-'+str(number),'version':'v1','query_status':'found','count':1,
             'content':body if body is not None else ('实例属性 self.x 说明 '+str(number)+'。')*1500,
             'truncated':False}
    payload.update(payload_changes)
    from agent_core.content_blocks import declare
    payload = declare(payload, 'read_note', [(('content',), {'note_id':payload['id'], 'version':payload['version']})], identity=('id','version'))
    return [AIMessage(content='',tool_calls=[call]),
            ToolMessage(content=json.dumps(payload,ensure_ascii=False),tool_call_id=identifier)]


class CompactionContracts(unittest.IsolatedAsyncioTestCase):
    def api(self):
        name='agent_core.context_compaction'
        self.assertIsNotNone(importlib.util.find_spec(name),'缺少受控上下文压缩模块')
        return importlib.import_module(name)

    def messages(self):
        return [SystemMessage(content='不可改变的规则'),HumanMessage(content='self知识总结'),
                *read_pair(1),*read_pair(2,body='最近的资料'),*read_pair(3,body='最新资料')]

    async def test_projection_keeps_raw_messages_protocol_and_result_metadata(self):
        api=self.api();messages=self.messages();before=deepcopy(messages_to_dict(messages));calls=[]
        async def summary(text,**kwargs):calls.append(text);return 'self表示当前实例，实例属性各自保存。'
        compactor=api.ContextCompactor(api.CompactionPolicy(min_body_tokens=100))
        result=await compactor.project(messages,actor='research',task_id='A',query='self知识总结',
            input_budget=7000,cost=lambda rows:sum(len(str(m.content))//2 for m in rows),summarize=summary)
        self.assertTrue(result.changed)
        self.assertEqual(len(calls),1)
        self.assertEqual(messages_to_dict(messages),before)

        self.assertEqual(len(result.messages),len(messages))
        api.validate_protocol(result.messages)
        original=json.loads(messages[3].content);view=json.loads(result.messages[3].content)
        self.assertNotEqual(view.pop('content'),original.pop('content'))
        self.assertEqual(view,original)
        self.assertEqual(result.messages[2].tool_calls,messages[2].tool_calls)
        self.assertEqual(result.messages[-1],messages[-1])
        self.assertIn('摘要',result.messages[3].content)

    async def test_cached_summary_is_reused_but_task_and_source_changes_are_isolated(self):
        api=self.api();messages=self.messages();calls=[]
        async def summary(text,**kwargs):calls.append(text);return 'self摘要。'
        compactor=api.ContextCompactor(api.CompactionPolicy(min_body_tokens=100))
        kwargs=dict(actor='research',task_id='A',query='self知识总结',input_budget=7000,
                    cost=lambda rows:sum(len(str(m.content))//2 for m in rows),summarize=summary)
        first=await compactor.project(messages,**kwargs)
        second=await compactor.project([*messages,AIMessage(content='继续处理')],**kwargs)
        self.assertTrue(first.changed and second.changed);self.assertEqual(len(calls),1)
        await compactor.project(messages,**{**kwargs,'task_id':'B'})
        self.assertEqual(len(calls),2)
        changed=deepcopy(messages);value=json.loads(changed[3].content);value['version']='v2'
        changed[3].content=json.dumps(value,ensure_ascii=False)
        await compactor.project(changed,**kwargs)
        self.assertEqual(len(calls),3)

    async def test_protected_tasks_and_non_read_tools_never_call_summary(self):
        api=self.api();messages=self.messages();calls=[]
        async def summary(*args,**kwargs):calls.append(1);return '不该调用'
        compactor=api.ContextCompactor(api.CompactionPolicy(min_body_tokens=100))
        for query,name in [('请逐字核对用户作答','read_note'),('self知识总结','write_note')]:
            rows=deepcopy(messages)
            rows[2].tool_calls[0]['name']=name
            result=await compactor.project(rows,actor='research',task_id='A',query=query,
                input_budget=7000,cost=lambda values:sum(len(str(m.content))//2 for m in values),summarize=summary)
            self.assertFalse(result.changed)
        self.assertEqual(calls,[])

    async def test_incomplete_or_duplicate_tool_results_are_rejected_before_summary(self):
        api=self.api();calls=[]
        async def summary(*args,**kwargs):calls.append(1);return '不该调用'
        compactor=api.ContextCompactor(api.CompactionPolicy(min_body_tokens=100))
        for rows in (self.messages()[:-1],self.messages()+[self.messages()[-1]]):
            with self.assertRaises(api.ContextProtocolError):
                await compactor.project(rows,actor='research',task_id='A',query='self',input_budget=7000,
                    cost=lambda values:10000,summarize=summary)
        self.assertEqual(calls,[])

    async def test_failed_summary_leaves_original_projection_and_no_success_cache(self):
        api=self.api();messages=self.messages();before=deepcopy(messages_to_dict(messages))
        async def summary(*args,**kwargs):raise RuntimeError('fixture failure')
        compactor=api.ContextCompactor(api.CompactionPolicy(min_body_tokens=100))
        result=await compactor.project(messages,actor='research',task_id='A',query='self',input_budget=7000,
            cost=lambda values:sum(len(str(m.content))//2 for m in values),summarize=summary)
        self.assertFalse(result.changed);self.assertTrue(result.failures)
        self.assertEqual(messages_to_dict(messages),before)


class PreparationIntegration(unittest.IsolatedAsyncioTestCase):
    def context(self):
        from agent_core.context_assembly import RequestContext
        from agent_core.context_compaction import ContextCompactor,CompactionPolicy
        ws=SimpleNamespace(user_id='u',project_id='p',thread_id='t',character_id='c')
        manager=SimpleNamespace(log=lambda *args,**kwargs:None)
        from agent_core.context_assembly import ContextAssembler
        context=RequestContext(ws,'self知识总结',{},manager)
        context.assembler=ContextAssembler(context.scope,'self知识总结',window_tokens=10000,output_reserve=1024)
        context.compactor=ContextCompactor(CompactionPolicy(min_body_tokens=100),scope=context.scope)
        return context

    async def test_prepare_compacts_before_capacity_check_without_reinserting_raw_evidence(self):
        from agent_core.context_assembly import input_digest
        context=self.context();rows=CompactionContracts().messages();before=deepcopy(messages_to_dict(rows))
        payload=json.loads(rows[3].content)
        context.tool_result(rows[2].tool_calls[0],payload,'success','A')
        async def summary(*args,**kwargs):return 'self表示当前实例。'
        prepared=await context.prepare_model_input(rows,actor='research',task_id='A',step=1,summarize=summary)
        self.assertEqual(messages_to_dict(rows),before)
        self.assertEqual(len(prepared),len(rows))
        self.assertNotIn(payload['content'],str(prepared))
        manifest=context.manifests[-1]
        self.assertTrue(manifest['compaction']['changed'])
        self.assertEqual(manifest['input_digest'],input_digest(prepared))
        self.assertEqual(manifest['tool_sources'][0]['input_tool_call_ids'],['call-1'])
        self.assertEqual(len(context.manifests),1)
        self.assertLessEqual(manifest['estimated_input_tokens'],manifest['input_budget'])

    async def test_protected_overflow_and_invalid_protocol_stop_without_summary(self):
        from agent_core.context_assembly import ContextCapacityError,capacity_result
        context=self.context();calls=[]
        async def summary(*args,**kwargs):calls.append(1);return '不该调用'
        with self.assertRaises(ContextCapacityError):
            await context.prepare_model_input([HumanMessage(content='原始作答'*30000)],actor='practice',step=1,summarize=summary)
        with self.assertRaises(ContextCapacityError) as caught:
            await context.prepare_model_input(CompactionContracts().messages()[:-1],actor='research',step=1,summarize=summary)
        self.assertEqual(capacity_result(caught.exception)['stop_reason'],'context_protocol')
        self.assertEqual(calls,[])


if __name__=='__main__':unittest.main()
