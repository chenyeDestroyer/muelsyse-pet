"""真实AppRuntime→run_turn→LangGraph→业务工具的输入控制；模型为离线脚本。"""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
import unittest

from pydantic import Field
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from agent_core.durable import CURRENT_JOB
from agent_core.usage import UsageCallback
from app_runtime import AppRuntime
from companion_harness.request_pipeline import run_turn
from companion_harness.jobs import JobConflict
from companion_harness.workspace import ProjectWorkspace
from session_repository import SessionRepository
from settings_store import SettingsStore


class InputModel(BaseChatModel):
    ready: Any = None
    release: Any = None
    mode: str = 'queue'
    paused: bool = False
    seen: list = Field(default_factory=list)

    def __init__(self, **kwargs):
        super().__init__(callbacks=[UsageCallback(model='session-control-fixture',provider='offline')],**kwargs)

    @property
    def _llm_type(self): return 'session-control-offline'

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools])

    def _generate(self,*args,**kwargs):raise AssertionError('async only')

    async def _agenerate(self,messages,**kwargs):
        names={t['function']['name'] for t in kwargs.get('tools',[])}
        self.seen.append((names,list(messages)))
        if 'resolve_live_input' in names:
            reply=AIMessage(content='',tool_calls=[{'name':'resolve_live_input','id':'control','type':'tool_call','args':{'mode':self.mode}}])
        elif 'resolve_followup' in names:
            reply=AIMessage(content='',tool_calls=[{'name':'resolve_followup','id':'route','type':'tool_call','args':{'action':'new','job_id':''}}])
        elif any(isinstance(m,HumanMessage) and ('STEER-NO-SAVE-731' in str(m.content) or 'NEXT-REQUEST-742' in str(m.content)) for m in messages):
            reply=AIMessage(content='已按新消息只作解释，没有新增笔记。')
        elif not self.paused:
            self.paused=True; self.ready.set()
            while not self.release.is_set(): await asyncio.sleep(.01)
            reply=AIMessage(content='',tool_calls=[{'name':'write_note','id':'save','type':'tool_call',
                'args':{'action':'create','title':'session-test','content':'只保存一次','operation_key':'save'}}])
        else:
            reply=AIMessage(content='已保存原要求的一篇笔记。')
        reply.usage_metadata={'input_tokens':8,'output_tokens':2,'total_tokens':10}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class SessionGraphTests(unittest.TestCase):
    def setUp(self):
        reports=Path(__file__).resolve().parents[1]/'reports'
        self.tmp=TemporaryDirectory(dir=reports);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.ready,self.release=Event(),Event()
        self.model=InputModel(ready=self.ready,release=self.release)
        self.actions=[]
        def runner(message,run_control,emit,**kwargs):
            durable=CURRENT_JOB.get();self.actions.append((durable.action,durable.job_id))
            if durable.action not in ('followup','steer'):
                durable.configure(self.ws,{'strategy':'fixture','character':'muelsyse','protocol':1})
            return asyncio.run(run_control.run(run_turn(self.ws,message,self.model,{'name':'测试'},{'id':'fixture'},
                emit=emit,message_id='ui-'+str(self.runtime.repository.messages(self.session)[-1]['position']),
                executor='single',learn_memory=False,web=False,vision=False)))
        self.runtime=AppRuntime(SessionRepository(self.root/'sessions.sqlite','u'),runner=runner,settings=SettingsStore(self.root))
        self.session=self.runtime.active_session_id
        s=self.runtime.repository.get(self.session)
        self.ws=ProjectWorkspace(self.root/'work','u',str(s.get('project_id') or 'session:'+self.session),s['thread_id'])
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.release.set()
        if self.runtime.busy:
            active=self.runtime.snapshot()['active_run']
            try:self.runtime.stop_run(active['session_id'],active['run_id'])
            except JobConflict:pass
        self.runtime.wait_idle(20)

    def start(self):
        run=self.runtime.submit(self.session,'保存一篇标题session-test、正文只保存一次的笔记。',command_id='initial')
        self.assertTrue(self.ready.wait(10))
        return run

    def test_auto_queue_lets_original_write_finish_then_starts_independent_turn(self):
        self.start();self.runtime.submit(self.session,'NEXT-REQUEST-742：之后再解释什么是实例，不保存。',command_id='next')
        self.release.set();self.assertTrue(self.runtime.wait_idle(25))
        self.assertEqual(len(self.ws.notes.list()),1)
        self.assertEqual(len(self.actions),2)
        self.assertNotEqual(self.actions[0][1],self.actions[1][1])
        self.assertTrue(any('resolve_live_input' in names for names,_ in self.model.seen))
        self.assertFalse(self.runtime.pending_inputs(self.session))

    def test_auto_steer_after_model_response_prevents_stale_write_batch(self):
        self.model.mode='steer'
        run=self.start();self.runtime.submit(self.session,'STEER-NO-SAVE-731：不要保存了，只解释。',command_id='change',expected_run_id=run)
        self.release.set();self.assertTrue(self.runtime.wait_idle(25))
        self.assertEqual(len(self.ws.notes.list()),0)
        self.assertEqual(len(self.actions),2)
        self.assertEqual(self.actions[0][1],self.actions[1][1])
        self.assertEqual(self.actions[-1][0],'steer')
        job=self.runtime.jobs.get(self.actions[0][1],self.session)
        self.assertEqual(job['status'],'completed')
        self.assertEqual(len(job['attempts']),2)
        self.assertFalse(self.runtime.pending_inputs(self.session))


class DurableBranchTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_manager_restore_does_not_restart_children_of_old_requirements(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from agent_core.coordination import TaskManager
        reports=Path(__file__).resolve().parents[1]/'reports'
        with TemporaryDirectory(dir=reports) as folder:
            manager=TaskManager(Path(folder))
            def task(identifier,request):
                return {'task_id':identifier,'request_id':request,'agent':'learning','task':identifier,
                        'status':'cancelled','result':None}
            saved={'request_id':'latest','tasks':{'old':task('old','old'),'latest':task('latest','latest')}}
            durable=SimpleNamespace(fresh_continuation=False,load=lambda key,default:saved)
            manager._execute=AsyncMock()
            try:
                manager.restore_durable(durable)
                await asyncio.sleep(0)
                self.assertEqual(set(manager.handles),{'latest'})
                self.assertEqual(manager.tasks['old']['status'],'cancelled')
                manager._execute.assert_awaited_once_with('latest')
            finally:await manager.close()

    async def test_exact_resume_uses_latest_steered_graph_branch(self):
        from typing import TypedDict
        from langgraph.graph import StateGraph, END
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        class State(TypedDict): marker: str
        def factory(saver, interrupt=False):
            graph=StateGraph(State)
            graph.add_node('work',lambda state:state)
            graph.add_node('finish',lambda state:state)
            graph.set_entry_point('work');graph.add_edge('work','finish');graph.add_edge('finish',END)
            return graph.compile(checkpointer=saver,interrupt_before=['finish'] if interrupt else [])
        reports=Path(__file__).resolve().parents[1]/'reports'
        with TemporaryDirectory(dir=reports) as folder:
            store=JobStore(Path(folder)/'jobs.sqlite','u')
            job=store.create('s','p','t','任务','origin')
            claim=store.claim(job['job_id'],'s',job['revision'],'attempt')
            try:
                original=DurableContext(claim,RunControl())
                await original.graph_run(factory,{'marker':'original'},{},'single')
                original.save('user_updates',[{'message_id':'new','text':'保留新要求'}])
                changed=DurableContext(claim,RunControl());changed.fresh_continuation=True
                await changed.graph_run(lambda saver:factory(saver,True),{'marker':'steered'},{},'single')
                resumed=DurableContext(claim,RunControl())
                result=await resumed.graph_run(factory,{'marker':'should-not-run'},{},'single')
                self.assertEqual(result['marker'],'steered')
                resumed.instruction_text='擅自替换要求'
                with self.assertRaises(JobConflict):
                    await resumed.graph_run(factory,{'marker':'unsafe'},{},'single')
            finally:claim.close()

    async def test_stopped_steer_cannot_apply_shortcut_business_write(self):
        from unittest.mock import patch
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        from companion_harness.jobs import JobStore
        from companion_harness import request_pipeline as engine
        reports=Path(__file__).resolve().parents[1]/'reports'
        with TemporaryDirectory(dir=reports) as folder:
            root=Path(folder);repo=SessionRepository(root/'session.sqlite','u')
            session=repo.create('test');sid=session['session_id']
            repo.append(sid,'user','学习模式')
            ws=ProjectWorkspace(root/'work','u','session:'+sid,session['thread_id'])
            store=JobStore(root/'jobs.sqlite','u')
            job=store.create(sid,ws.project_id,ws.thread_id,'原任务','origin')
            claim=store.claim(job['job_id'],sid,job['revision'],'cmd')
            control=RunControl();control.stop('steer')
            durable=DurableContext(claim,control,'steer','学习模式')
            before=ws.plan_service.snapshot(ws.thread_id)
            try:
                with durable.bind(), patch.object(engine,'workspace_for',return_value=ws), \
                     patch.object(engine,'selected_character',return_value=('fixture',{'name':'测试'})), \
                     patch.object(engine,'strategy_snapshot',return_value={'id':'fixture'}):
                    with self.assertRaises(asyncio.CancelledError):
                        engine.execute_request('学习模式',repository=repo,session_id=sid,thread_id=ws.thread_id,run_control=control)
                self.assertEqual(ws.plan_service.snapshot(ws.thread_id),before)
            finally:claim.close()


if __name__=='__main__':unittest.main()
