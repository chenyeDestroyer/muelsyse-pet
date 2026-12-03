"""压缩故障、边界、并发及真实临时SQLite检查点；全部使用固定函数/脚本模型。"""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated,TypedDict
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage,HumanMessage,SystemMessage,ToolMessage,messages_to_dict
from agent_core.context_compaction import (ContextCompactor,CompactionPolicy,ContextProtocolError,
    validate_protocol,validate_projection)
from agent_core.budget import BudgetExceeded
from agent_core.usage import UsagePersistenceError
from learning_eval.tests import test_context_compaction as fixtures


async def fixed_summary(*args,**kwargs):return '实例属性由各对象独立保存。'


class SafetyTests(unittest.IsolatedAsyncioTestCase):
    def rows(self):return fixtures.CompactionContracts().messages()
    async def run_projection(self,rows=None,compactor=None,summary=fixed_summary,**overrides):
        compactor=compactor or ContextCompactor(CompactionPolicy(min_body_tokens=100))
        kwargs=dict(actor='research',task_id='A',query='self知识总结',input_budget=7000,
                    cost=lambda values:sum(len(str(m.content))//2 for m in values),summarize=summary)
        return await compactor.project(self.rows() if rows is None else rows,**{**kwargs,**overrides})

    async def test_recent_groups_errors_receipts_unknown_payload_and_named_source_stay_raw(self):
        for variant in ('recent','error','saved','missing_id','missing_version','unknown_tool','not_found',
                        'no_json','list_json','explicit_source','exact_task','title','multimodal'):
            with self.subTest(variant=variant):
                rows=self.rows();query='self知识总结';payload=json.loads(rows[3].content)
                if variant=='recent':rows=rows[:4]
                elif variant=='error':rows[3].status='error'
                elif variant=='saved':payload['saved']=True
                elif variant=='missing_id':payload.pop('id')
                elif variant=='missing_version':payload.pop('version')
                elif variant=='unknown_tool':rows[2].tool_calls[0]['name']='practice_records'
                elif variant=='not_found':payload['query_status']='empty'
                elif variant=='explicit_source':query+=' N-1'
                elif variant=='exact_task':query+='请逐字比对'
                elif variant=='title':payload['title']='对象基础';query+='对象基础'
                rows[3].content=json.dumps(payload,ensure_ascii=False)
                if variant=='no_json':rows[3].content='not-json '+('x '*20000)
                elif variant=='list_json':rows[3].content=json.dumps([payload],ensure_ascii=False)
                elif variant=='multimodal':rows[3].content=[{'type':'text','text':payload['content']}]
                before=deepcopy(messages_to_dict(rows))
                async def forbidden(*args,**kwargs):raise AssertionError('不安全候选不得请求摘要')
                result=await self.run_projection(rows,summary=forbidden,query=query)
                self.assertFalse(result.changed);self.assertEqual(result.attempted,0)
                self.assertEqual(messages_to_dict(rows),before)

    async def test_document_section_structure_and_cursor_untouched(self):
        rows=self.rows();call=rows[2].tool_calls[0]
        call.update(name='document_read_sections',args={'document_id':'D1','start':0,'limit':2})
        payload={'query_status':'found','document_id':'D1','version':'v7','next_start':2,'total_sections':8,
            'warnings':['本节存在公式'],'sections':[{'section_id':'D1:p0001:s1','page':1,'title':'类',
                'headings':['知识'],'markdown':'self实例与属性。\n'*3500},
                {'section_id':'D1:p0002:s1','page':2,'markdown':'短正文'}]}
        from agent_core.content_blocks import section_bodies
        payload=section_bodies(payload)
        rows[3].content=json.dumps(payload,ensure_ascii=False)
        result=await self.run_projection(rows)
        after=json.loads(result.messages[3].content)
        self.assertTrue(result.changed)
        self.assertNotEqual(after['sections'][0]['markdown'],payload['sections'][0]['markdown'])
        after['sections'][0]['markdown']=payload['sections'][0]['markdown']
        self.assertEqual(after,payload)
        self.assertEqual(result.replacements[0]['source_ref']['section_id'],'D1:p0001:s1')

    async def test_malformed_source_shapes_are_not_safe_candidates(self):
        for name,arguments,extra in (
            ('read_note',{'note_id':['invalid']},{'id':['invalid']}),
            ('read_note',{'note_id':'N-1'},{'version':{'unexpected':'object'}}),
            ('read_attachment',{'filename':123},{'filename':123}),
            ('document_read_sections',{'document_id':123},{'document_id':123,'sections':[
                {'section_id':'123:p1','markdown':'self资料。'*4000}]})):
            with self.subTest(name=name,args=arguments):
                rows=self.rows();rows[2].tool_calls[0].update(name=name,args=arguments)
                payload=json.loads(rows[3].content);payload.update(extra);rows[3].content=json.dumps(payload,ensure_ascii=False)
                result=await self.run_projection(rows)
                self.assertFalse(result.changed);self.assertEqual(result.attempted,0)

    async def test_timeout_invalid_summary_and_unavailable_model_keep_raw(self):
        async def timeout(*args,**kwargs):await asyncio.Event().wait()
        for value in ('',None,'x'*5000,{'content':'不接受字典'}):
            async def invalid(*args,**kwargs):return value
            result=await self.run_projection(summary=invalid)
            self.assertFalse(result.changed);self.assertEqual(result.failures[0]['reason'],'summary_failed')
        compactor=ContextCompactor(CompactionPolicy(min_body_tokens=100,summary_timeout_seconds=.01))
        result=await self.run_projection(compactor=compactor,summary=timeout)
        self.assertEqual(result.failures[0]['error_type'],'TimeoutError')
        again=await self.run_projection(compactor=compactor,summary=timeout)
        self.assertEqual(again.attempted,0)

    async def test_cancel_budget_and_usage_persistence_failures_propagate(self):
        for error in (asyncio.CancelledError(),BudgetExceeded('test_limit'),UsagePersistenceError('fixture')):
            async def fail(*args,**kwargs):raise error
            with self.subTest(error=type(error).__name__),self.assertRaises(type(error)):
                await self.run_projection(summary=fail)

    async def test_same_lane_concurrency_reuses_cache_and_other_task_isolated(self):
        calls=[]
        async def summary(*args,**kwargs):calls.append(1);await asyncio.sleep(.001);return 'self摘要。'
        compactor=ContextCompactor(CompactionPolicy(min_body_tokens=100))
        results=await asyncio.gather(*(self.run_projection(compactor=compactor,summary=summary) for _ in range(50)))
        self.assertEqual(len(calls),1);self.assertTrue(all(r.changed for r in results))
        await self.run_projection(compactor=compactor,summary=summary,task_id='B')
        self.assertEqual(len(calls),2)

    async def test_summary_limits_cache_eviction_and_input_limit(self):
        compactor=ContextCompactor(CompactionPolicy(min_body_tokens=100,max_cache_entries=1,max_request_summaries=2))
        await self.run_projection(compactor=compactor,task_id='A')
        await self.run_projection(compactor=compactor,task_id='B')
        self.assertEqual(len(compactor.cache),1)
        result=await self.run_projection(compactor=compactor,task_id='A')
        self.assertEqual(result.attempted,0);self.assertEqual(result.failures[0]['reason'],'request_compaction_limit')
        compactor=ContextCompactor(CompactionPolicy(min_body_tokens=100,max_summary_input_tokens=200))
        result=await self.run_projection(compactor=compactor)
        self.assertFalse(result.changed);self.assertEqual(result.attempted,0)
        self.assertEqual(result.failures[0]['reason'],'summary_input_too_large')

    async def test_parallel_tool_results_reverse_order_and_reused_closed_id(self):
        a,b=fixtures.read_pair(1);c,d=fixtures.read_pair(2)
        rows=[SystemMessage(content='规则'),HumanMessage(content='self'),
            AIMessage(content='',tool_calls=a.tool_calls+c.tool_calls),d,b,*fixtures.read_pair(3,'短'),*fixtures.read_pair(4,'短')]
        result=await self.run_projection(rows)
        self.assertTrue(result.changed);validate_protocol(result.messages)
        validate_protocol([a,b,a,b])
        for corrupt in ([a,b,b],[a,HumanMessage(content='插入')],
                        [AIMessage(content='',tool_calls=a.tool_calls+a.tool_calls),b]):
            with self.assertRaises(ContextProtocolError):validate_protocol(corrupt)

    async def test_validator_rejects_changed_business_fields_and_protocol(self):
        rows=self.rows();result=await self.run_projection(rows)
        changes={3:{('content',):json.loads(result.messages[3].content)['content']}}
        for variant in ('status','id','args','count','drop','reorder'):
            view=deepcopy(result.messages)
            if variant=='status':view[3].status='error'
            elif variant=='id':view[3].tool_call_id='other'
            elif variant=='args':view[2].tool_calls[0]['args']['note_id']='other'
            elif variant=='count':
                payload=json.loads(view[3].content);payload['count']=0;view[3].content=json.dumps(payload)
            elif variant=='drop':view.pop()
            elif variant=='reorder':view[2],view[3]=view[3],view[2]
            with self.subTest(variant=variant),self.assertRaises(ContextProtocolError):validate_projection(rows,view,changes)

    async def test_current_task_and_system_even_when_huge_are_never_shortened(self):
        from agent_core.context_assembly import ContextCapacityError
        context=fixtures.PreparationIntegration().context()
        for rows,kwargs in (([HumanMessage(content='本次问题'*50000)],{}),
                            ([HumanMessage(content='任务')],{'system':SystemMessage(content='规则'*50000)})):
            before=deepcopy(messages_to_dict(rows))
            with self.assertRaises(ContextCapacityError):
                await context.prepare_model_input(rows,actor='single',step=1,summarize=fixed_summary,**kwargs)
            self.assertEqual(messages_to_dict(rows),before)

    async def test_optional_background_does_not_trigger_compaction_and_user_exact_rule_applies_to_child(self):
        context=fixtures.PreparationIntegration().context();rows=[HumanMessage(content='self总结')]
        context.add('memory','huge','self可选背景。'*10000)
        async def forbidden(*args,**kwargs):raise AssertionError('仅背景超限不应触发摘要')
        prepared=await context.prepare_model_input(rows,actor='research',step=1,summarize=forbidden)
        self.assertEqual(prepared,rows);self.assertEqual(context.compactor.calls,0)
        context.assembler.query='请逐字核对原文'
        from agent_core.context_assembly import ContextCapacityError
        with self.assertRaises(ContextCapacityError):
            await context.prepare_model_input(self.rows(),actor='research',query='子任务总结',step=2,summarize=forbidden)
        self.assertEqual(context.compactor.calls,0)

    async def test_new_context_restores_full_sqlite_graph_state_and_rebuilds_summary(self):
        from langgraph.graph import StateGraph,START,END
        from langgraph.graph.message import add_messages
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
        class State(TypedDict):messages:Annotated[list,add_messages]
        context=fixtures.PreparationIntegration().context();rows=self.rows();raw=rows[3].content
        calls=[]
        async def summary(*args,**kwargs):calls.append(1);return 'self保存于当前实例。'
        async def model_node(state):
            prepared=await context.prepare_model_input(state['messages'],actor='single',step=1,summarize=summary)
            self.assertNotIn(raw,str(prepared))
            return {'messages':[AIMessage(content='继续讲解')]}  # 回复追加到原图状态。
        with TemporaryDirectory() as folder:
            async with AsyncSqliteSaver.from_conn_string(str(Path(folder)/'graph.sqlite')) as saver:
                builder=StateGraph(State);builder.add_node('model',model_node)
                builder.add_edge(START,'model');builder.add_edge('model',END)
                graph=builder.compile(checkpointer=saver);config={'configurable':{'thread_id':'fixture'}}
                result=await graph.ainvoke({'messages':rows},config)
                self.assertEqual(result['messages'][3].content,raw)
                self.assertEqual(result['messages'][-1].content,'继续讲解')
            # 关闭再打开真实SQLite，并新建请求对象，丢弃旧内存和摘要缓存。
            async with AsyncSqliteSaver.from_conn_string(str(Path(folder)/'graph.sqlite')) as saver:
                graph=builder.compile(checkpointer=saver);state=await graph.aget_state(config)
                restored=state.values['messages'];self.assertEqual(restored[3].content,raw)
                fresh=fixtures.PreparationIntegration().context()
                await fresh.prepare_model_input(restored,actor='single',step=2,summarize=summary)
        self.assertEqual(len(calls),2)


if __name__=='__main__':unittest.main()
