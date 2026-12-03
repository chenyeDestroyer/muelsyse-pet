"""已接收新要求但尚无新检查点的崩溃窗口；真实SQLite/Agent循环，脚本模型。"""
import asyncio
from dataclasses import asdict
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_core.context import TurnContext
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from companion_harness.request_pipeline import run_turn
from companion_harness.jobs import JobStore
from companion_harness.workspace import ProjectWorkspace
from .test_resume_execution import PausingModel


class RequirementsModel(PausingModel):
    """主Agent只解释；只有错误恢复旧专业任务时才会执行旧写入。"""
    child_calls: int = 0
    answer: str = '已按最新要求只作解释。'
    target: str = ''
    abandon: str = ''

    async def _agenerate(self, messages, **kwargs):
        self.seen.append(messages)
        names = {t['function']['name'] for t in kwargs.get('tools', [])}
        if 'resolve_followup' in names:
            reply = AIMessage(content='', tool_calls=[{'name':'resolve_followup','id':'route',
                'args':{'action':'resume','job_id':self.target,'abandon_job_ids':[self.abandon]}}])
        elif 'start_task' in names or 'submit_task_result' not in names:
            reply = AIMessage(content=self.answer)
        else:
            self.child_calls += 1
            if any(isinstance(m, ToolMessage) for m in messages):
                reply = AIMessage(content='', tool_calls=[{'name':'submit_task_result','id':'old-report',
                    'args':{'summary':'旧任务写入完成。','completion':'completed','gaps':[]}}])
            else:
                reply = AIMessage(content='', tool_calls=[{'name':'write_note','id':'old-write',
                    'args':{'action':'create','title':'过期任务','content':'不应执行的旧内容。','operation_key':'old'}}])
        reply.usage_metadata = {'input_tokens':5,'output_tokens':2,'total_tokens':7}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class RequirementsRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = JobStore(self.root/'jobs.sqlite','u')
        self.ws = ProjectWorkspace(self.root/'work','u','p','t')

    def original(self, text='保存一篇总结笔记'):
        job = self.store.create('s','p','t',text,'origin')
        claim = self.store.claim(job['job_id'],'s',job['revision'],'initial-'+job['job_id'])
        self.store.finish(claim,{'status':'cancelled'})
        claim.close()
        return self.store.get(job['job_id'],'s')

    def claim(self, job):
        claim = self.store.claim(job['job_id'],'s',job['revision'],'resume-'+uuid4().hex)
        self.addCleanup(claim.close)
        return claim

    def accept_update(self, job):
        self.store.put(job['job_id'],'user_updates',[{'message_id':'latest-input',
            'text':'新要求标记LATEST-731：不要保存，只解释，不启动旧子任务。'}])

    async def execute(self, durable, model, executor='multi'):
        durable.configure(self.ws,{'fixture':1})
        with durable.bind():
            return await durable.control.run(run_turn(self.ws,durable.instruction_text,model,
                {'name':'测试'},{'id':'fixture'},message_id='recovery-'+uuid4().hex,executor=executor,
                learn_memory=False,web=False,vision=False,max_decisions=4))

    def old_supervisor(self, job, *, child=False):
        scope=[{'name':'write_note','actions':['create']}]
        task='保存一篇总结笔记，标题过期任务，正文不应执行的旧内容。'
        pending = AIMessage(content='',tool_calls=[{'name':'start_task','id':'old-dispatch',
            'args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'learning','task':task,'key':'old-save','tool_scope':scope}}])
        digest=hashlib.sha256(job['original_text'].encode()).hexdigest()
        self.store.put(job['job_id'],'supervisor',{'requirements':digest,'phase':'model_done',
            'step':0,'messages':messages_to_dict([SystemMessage(content='旧监督者'),
                HumanMessage(content='程序状态待读取'),HumanMessage(content=job['original_text']),pending]),'dispatch':{}})
        tasks={};turns={};keys={}
        if child:
            tasks['old-child']={'task_id':'old-child','request_id':'old-request','agent':'learning',
                'task':task,'status':'queued','result':None,'tool_scope':scope,'after_task_id':'',
                'requested_after_task_id':''}
            turns['old-child']=asdict(TurnContext('u','t','old-input',job['original_text']))
            keys[job['job_id']+':old-save']='old-child'
        self.store.put(job['job_id'],'manager',{'requirements':digest,'request_id':'old-request',
            'tasks':tasks,'turns':turns,'keys':keys})

    async def test_prepare_resume_marks_uncheckpointed_update_for_replanning(self):
        job=self.original();self.old_supervisor(job,child=True);self.accept_update(job)
        durable=DurableContext(self.claim(job),RunControl(),'resume','继续')
        durable.prepare_resume('multi')
        self.assertTrue(durable.fresh_continuation)
        self.assertIn('LATEST-731',durable.instruction_text)
        self.assertIn('old-child',durable.recovery_context)

    async def test_resume_cannot_execute_old_supervisor_batch_after_accepted_update(self):
        job=self.original();self.old_supervisor(job);self.accept_update(job)
        durable=DurableContext(self.claim(job),RunControl(),'resume','继续')
        model=RequirementsModel()
        result=await self.execute(durable,model)
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(model.child_calls,0)
        self.assertFalse(self.ws.notes.list())
        self.assertTrue(durable.fresh_continuation)
        self.assertIn('LATEST-731',str([m.content for batch in model.seen for m in batch]))

    async def test_resume_does_not_launch_old_child_with_stale_turn_permissions(self):
        job=self.original();self.old_supervisor(job,child=True);self.accept_update(job)
        durable=DurableContext(self.claim(job),RunControl(),'resume','继续')
        model=RequirementsModel()
        result=await self.execute(durable,model)
        self.assertFalse(self.ws.notes.list(),'已接收禁写限制后，旧TurnContext不能在实际笔记库写入')
        self.assertEqual(model.child_calls,0,'旧子任务不能在不含新禁写限制的TurnContext下重启')
        self.assertEqual(result['status'],'completed',result)

    async def test_single_resume_replans_if_update_precedes_new_graph_checkpoint(self):
        job=self.original()
        claim=self.claim(job)
        old=DurableContext(claim,RunControl(),'resume','继续原任务')
        first=await self.execute(old,RequirementsModel(answer='旧要求的缓存回答。'),'single')
        self.assertEqual(first['status'],'completed',first)
        self.store.finish(claim,{'status':'cancelled'});claim.close()
        job=self.store.get(job['job_id'],'s')
        self.accept_update(job)
        durable=DurableContext(self.claim(job),RunControl(),'resume','继续')
        model=RequirementsModel()
        result=await self.execute(durable,model,'single')
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(result['answer'],'已按最新要求只作解释。')
        self.assertTrue(model.seen,'不得返回旧图的完成缓存')
        self.assertFalse(self.ws.notes.list())
        self.assertIn('LATEST-731',str([m.content for batch in model.seen for m in batch]))

    async def test_current_requirements_checkpoint_and_legacy_without_updates_keep_exact_resume(self):
        job=self.original();self.old_supervisor(job)
        for key in ('supervisor','manager'):
            state=self.store.load(job['job_id'],key)
            state.pop('requirements')
            self.store.put(job['job_id'],key,state)
        durable=DurableContext(self.claim(job),RunControl(),'resume','继续')
        durable.prepare_resume('multi')
        self.assertFalse(durable.fresh_continuation)
        self.accept_update(job)
        unmarked=DurableContext(durable.claim,RunControl(),'resume','继续')
        unmarked.prepare_resume('multi')
        self.assertTrue(unmarked.fresh_continuation,'有已接收更新的旧格式快照不能当作已包含最新要求')
        updated=DurableContext(durable.claim,RunControl(),'resume','继续')
        digest=hashlib.sha256(updated.instruction_text.encode()).hexdigest()
        for key in ('supervisor','manager'):
            state=self.store.load(job['job_id'],key)
            self.store.put(job['job_id'],key,{**state,'requirements':digest})
        updated.prepare_resume('multi')
        self.assertFalse(updated.fresh_continuation)

    async def test_semantic_resume_and_abandon_other_job_both_take_effect(self):
        a=self.original('解释Python实例');b=self.original('之后保存另一篇笔记')
        source=self.store.create('s','p','t','继续第一个任务，第二个放弃','followup',extra={
            'followup_candidates':[{'job_id':j['job_id'],'revision':j['revision']} for j in (a,b)]})
        durable=DurableContext(self.claim(source),RunControl(),'followup',source['original_text'])
        model=RequirementsModel(target=a['job_id'],abandon=b['job_id'])
        result=await self.execute(durable,model)
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(durable.job_id,a['job_id'])
        self.assertEqual(self.store.get(b['job_id'],'s')['status'],'abandoned')
        self.assertFalse(self.store.load(a['job_id'],'user_updates',[]),'单纯继续不能成为新业务要求')
        self.assertEqual(durable.control.input_goal,a['original_text'])

    async def test_old_completed_delivery_cache_cannot_hide_accepted_new_requirements(self):
        from unittest.mock import AsyncMock, patch
        from agent_core.results import execution_result
        from companion_harness import request_pipeline as engine
        from conversation_service import SessionConversation
        from session_repository import SessionRepository
        repo=SessionRepository(self.root/'sessions.sqlite','u')
        session=repo.create('缓存恢复',thread_id='t')
        sid=session['session_id']
        workspace=ProjectWorkspace(self.root/'cache-work','u','session:'+sid,'t')
        SessionConversation(repo).user(sid,'继续最新要求')
        job=self.store.create(sid,workspace.project_id,'t','保存一篇总结笔记','origin')
        claim=self.store.claim(job['job_id'],sid,job['revision'],'cache-recovery')
        self.addCleanup(claim.close)
        self.store.put(job['job_id'],'execution_result',{
            **execution_result('旧要求的成功回答。'),'requirements':hashlib.sha256(job['original_text'].encode()).hexdigest()})
        self.accept_update(job)
        durable=DurableContext(claim,RunControl(),'resume','继续最新要求')
        expected=execution_result('最新要求已经重新执行。')
        model_entry=AsyncMock(return_value=expected)
        with durable.bind(), patch.object(engine,'workspace_for',return_value=workspace), \
             patch.object(engine,'selected_character',return_value=('fixture',{'name':'测试'})), \
             patch.object(engine,'strategy_snapshot',return_value={'id':'fixture'}), \
             patch.object(engine,'run_model_turn',model_entry), \
             patch('settings_store.load_settings_environment'), \
             patch('session_memory.memory_context',return_value=''), \
             patch.dict('os.environ',{'EMBEDDING_MODEL':''}):
            result=await asyncio.to_thread(engine.execute_request,durable.instruction_text,
                repository=repo,session_id=sid,thread_id='t',run_control=durable.control)
        self.assertEqual(result['answer'],expected['answer'],'已接收新要求时不得提前回放旧成功缓存')
        model_entry.assert_awaited_once()
        self.assertFalse(result.get('delivery_recovered'))


if __name__=='__main__':unittest.main()
