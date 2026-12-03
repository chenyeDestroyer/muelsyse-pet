"""子任务交接合同：真实临时SQLite与模型实收消息，固定模型，无服务商调用。"""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage,HumanMessage,SystemMessage,ToolMessage,messages_to_dict
from langchain_core.tools import tool


@tool
def read_note(note_id:str)->dict:
    """读取指定笔记。"""
    raise AssertionError('assembly must not execute tools')


@tool
def write_note(action:str,title:str,content:str,note_id:str='',expected_version:str='',operation_key:str='')->dict:
    """保存指定笔记。"""
    raise AssertionError('assembly must not execute tools')


TOOLS=[read_note,write_note]


@tool
def learning_records(action:str,record_id:int=0)->dict:
    """读取学习记录。"""
    raise AssertionError('assembly must not execute tools')


@tool
def task_board(action:str,task_id:str='')->dict:
    """管理项目待办。"""
    raise AssertionError('assembly must not execute tools')


def packets(messages):
    result=[]
    for message in messages:
        if isinstance(message.content,str) and message.content.startswith('程序装配的背景材料'):
            result.extend(s['content'] for s in json.loads(message.content.split('\n',1)[1]) if s['kind']=='task_handoff')
    return result


class HandoffTests(unittest.TestCase):
    def setUp(self):
        from companion_harness.jobs import JobStore
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.ws=ProjectWorkspace(self.root/'work','u','p','t')
        self.store=JobStore(self.root/'jobs.sqlite','u')
        job=self.store.create('s','p','t','继续self笔记任务','origin')
        self.claim=self.store.claim(job['job_id'],'s',job['revision'],'attempt')
        self.addCleanup(self.claim.close)
        self.durable=DurableContext(self.claim,RunControl())
        self.durable.configure(self.ws,{'fixture':1});self.job_id=job['job_id']
        self.old_tasks={};self.events=[]
        self.manager=SimpleNamespace(tasks={'new-T':{'agent':'learning','task':'继续读取self笔记 N001'}},
                                     log=lambda event,**data:self.events.append({'event':event,**data}))

    def record(self,lane='old-T',identifier='failed',*,name='read_note',args=None,payload=None,
               status='error',job_id=None,owner='learning',completed=False,task='读取self笔记'):
        args=args if args is not None else {'note_id':'N001'}
        payload=payload if payload is not None else {'ok':False,'error':{'code':'SELF_TIMEOUT','error_type':'TimeoutError'}}
        key='tool:'+lane+':'+identifier
        self.store.put(job_id or self.job_id,key,{'name':name,'args':args,'original_args':args,
            'operation_id':hashlib.sha256(json.dumps([name,args],sort_keys=True).encode()).hexdigest()[:36],
            'fingerprint':'fixture','status':status,'is_write':name=='write_note' or args.get('action')=='create',
            'message':messages_to_dict([ToolMessage(content=json.dumps(payload),tool_call_id=identifier,
                status='error' if status=='error' else 'success')])[0]})
        if not job_id:
            self.old_tasks[lane]={'task_id':lane,'agent':owner,'task':task,'request_id':'old-request',
                'status':'success' if completed else 'incomplete','result':{
                    'status':'completed' if completed else 'incomplete','errors':[] if completed else [{'code':'tool_failed'}]}}
            self.store.put(self.job_id,'manager',{'tasks':self.old_tasks,'keys':{},'turns':{}})
        return key

    def context(self):
        from agent_core.context_assembly import RequestContext
        with self.durable.bind():return RequestContext(self.ws,'继续self笔记任务',{},self.manager)

    def assemble(self,context,*,query='继续读取self笔记 N001',task_id='new-T',actor='learning',messages=None,step=1):
        return context.assemble(messages or [SystemMessage(content='真实规则'),HumanMessage(content=query)],
            actor=actor,task_id=task_id,query=query,step=step,tools=TOOLS)

    def database_state(self):
        with self.store.connect() as db:
            return ([tuple(r) for r in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")],
                    [tuple(r) for r in db.execute('SELECT job_id,key,value FROM resume_checkpoints ORDER BY job_id,key')])

    def test_new_task_gets_related_error_and_real_receipt_without_main_retelling(self):
        self.record()
        self.record(identifier='saved',name='write_note',args={'action':'create','title':'self','content':'PRIVATE-SAVED-BODY'},
                    payload={'saved':True,'note_id':'N001','version':'v1'},status='done')
        before=self.database_state();context=self.context();actual=self.assemble(context)
        self.assertTrue(packets(actual),'new child has no automatic handoff')
        text=json.dumps(packets(actual));self.assertIn('SELF_TIMEOUT',text);self.assertIn('N001',text)
        self.assertIn('"state": "historical_success"',text);self.assertNotIn('PRIVATE-SAVED-BODY',text)
        self.assertEqual(before,self.database_state())
        self.assertTrue(any(s['kind']=='task_handoff' for s in context.manifests[-1]['selected']))
        self.assertNotIn('SELF_TIMEOUT',json.dumps(context.manifests[-1]))

    def test_other_jobs_users_and_unrelated_tasks_are_not_in_model_input(self):
        self.record()
        other=self.store.create('s','p','t','other job','other')
        self.record(job_id=other['job_id'],payload={'error':{'code':'OTHER-JOB-SECRET'}})
        from companion_harness.jobs import JobStore
        foreign=JobStore(self.store.path,'another-user');j=foreign.create('s','p','t','foreign','foreign')
        foreign.put(j['job_id'],'tool:old:secret',{'name':'read_note','status':'error','message':{'data':{'content':'FOREIGN-SECRET'}}})
        self.record(lane='unrelated',args={'note_id':'N002'},payload={'error':{'code':'OTHER-TARGET-SECRET'}})
        self.record(lane='practice',name='practice_records',owner='practice',args={'action':'read','archive_id':'Q001'},
                    payload={'error':{'code':'OTHER-ROLE-SECRET'}},task='self练习')
        actual=self.assemble(self.context());text=str(actual)
        self.assertIn('SELF_TIMEOUT',text)
        for marker in ('OTHER-JOB-SECRET','FOREIGN-SECRET','OTHER-TARGET-SECRET','OTHER-ROLE-SECRET'):
            self.assertNotIn(marker,text)
        independent=self.assemble(self.context(),query='处理闭包笔记 N002',task_id='different-T')
        self.assertNotIn('SELF_TIMEOUT',str(independent))

    def test_other_project_or_thread_workspace_cannot_load_this_job(self):
        from companion_harness.jobs import JobConflict
        from companion_harness.workspace import ProjectWorkspace
        self.record()
        for project,thread in [('different-project','t'),('p','different-thread')]:
            self.ws=ProjectWorkspace(self.root/('work-'+project+'-'+thread),'u',project,thread)
            with self.assertRaises(JobConflict):self.assemble(self.context())

    def test_task_completion_and_success_evidence_mark_old_error_resolved(self):
        self.record()
        self.record(identifier='success',payload={'query_status':'found','note_id':'N001','version':'v1','content':'PRIVATE-READ-BODY'},
                    status='done',completed=True)
        actual=self.assemble(self.context());text=json.dumps(packets(actual))
        self.assertTrue(packets(actual));self.assertIn('"state": "resolved"',text)
        self.assertNotIn('PRIVATE-READ-BODY',text)

    def test_success_and_failure_without_order_or_completion_are_not_guessed_resolved(self):
        self.record(identifier='z-failure')
        self.record(identifier='a-success',payload={'query_status':'found','content':'body'},status='done')
        actual=self.assemble(self.context());text=json.dumps(packets(actual))
        self.assertTrue(packets(actual));self.assertIn('"state": "needs_review"',text)
        self.assertNotIn('"state": "resolved"',text)

    def test_saved_parent_claim_without_tool_receipt_is_not_a_confirmed_product(self):
        self.record()
        self.old_tasks['old-T']['result']['summary']='已保存笔记 FAKE-NOTE-CLAIM'
        self.store.put(self.job_id,'manager',{'tasks':self.old_tasks})
        actual=self.assemble(self.context())
        self.assertTrue(packets(actual));self.assertNotIn('FAKE-NOTE-CLAIM',str(actual))

    def test_restored_error_tool_message_is_not_duplicated_or_protocol_changed(self):
        self.record();context=self.context()
        payload={'ok':False,'error':{'code':'SELF_TIMEOUT','error_type':'TimeoutError'}}
        core=[HumanMessage(content='继续N001'),AIMessage(content='',tool_calls=[{
            'name':'read_note','args':{'note_id':'N001'},'id':'failed','type':'tool_call'}]),
            ToolMessage(content=json.dumps(payload),tool_call_id='failed',status='error')]
        actual=self.assemble(context,messages=core)
        self.assertEqual(str(actual).count('SELF_TIMEOUT'),1)
        self.assertEqual([m for m in actual if isinstance(m,ToolMessage)],[core[-1]])
        self.assertEqual([m for m in actual if isinstance(m,AIMessage)],[core[-2]])

    def test_current_real_tool_success_marks_old_failure_resolved(self):
        self.record();context=self.context()
        self.assemble(context)
        core=[HumanMessage(content='继续读取N001'),AIMessage(content='',tool_calls=[{
            'name':'read_note','args':{'note_id':'N001'},'id':'new-call','type':'tool_call'}]),
            ToolMessage(content=json.dumps({'query_status':'found','content':'CURRENT-READ-BODY'}),tool_call_id='new-call')]
        actual=self.assemble(context,messages=core);text=json.dumps(packets(actual))
        self.assertTrue(packets(actual));self.assertIn('"state": "resolved"',text)
        self.assertEqual(str(actual).count('CURRENT-READ-BODY'),1)

    def test_resource_prefix_does_not_mix_two_notes(self):
        self.record()
        self.record(lane='longer-id',args={'note_id':'N0019'},payload={'error':{'code':'LONGER-NOTE-ERROR'}})
        actual=self.assemble(self.context(),query='继续读取self笔记 N0019')
        self.assertIn('LONGER-NOTE-ERROR',str(actual));self.assertNotIn('SELF_TIMEOUT',str(actual))

    def test_unknown_explicit_resource_does_not_fall_back_to_same_topic(self):
        self.record()
        actual=self.assemble(self.context(),query='继续读取self笔记 N999')
        self.assertNotIn('SELF_TIMEOUT',str(actual))

    def test_reused_task_target_change_does_not_override_explicit_resource(self):
        self.record(lane='new-T')
        self.record(lane='other-old',args={'note_id':'N002'},payload={'error':{'code':'RIGHT-TARGET'}})
        actual=self.assemble(self.context(),query='继续读取self笔记 N002')
        self.assertIn('RIGHT-TARGET',str(actual));self.assertNotIn('SELF_TIMEOUT',str(actual))

    def test_new_failure_is_not_marked_resolved_by_an_older_success(self):
        self.record()
        self.record(identifier='success',payload={'query_status':'found','note_id':'N001'},status='done',completed=True)
        context=self.context();self.assemble(context)
        core=[HumanMessage(content='读取N001'),AIMessage(content='',tool_calls=[{
            'name':'read_note','args':{'note_id':'N001'},'id':'new-failure','type':'tool_call'}]),
            ToolMessage(content=json.dumps({'error':{'code':'NEW_FAILURE'}}),tool_call_id='new-failure',status='error')]
        text=json.dumps(packets(self.assemble(context,messages=core)))
        self.assertNotIn('"state": "resolved"',text)

    def test_restored_old_success_does_not_resolve_a_different_tasks_failure(self):
        self.record(lane='new-T',identifier='old-success',payload={'query_status':'found','note_id':'N001'},status='done',completed=True)
        self.record(lane='later-failed',identifier='newer-failure')
        core=[HumanMessage(content='恢复N001'),AIMessage(content='',tool_calls=[{
            'name':'read_note','args':{'note_id':'N001'},'id':'old-success','type':'tool_call'}]),
            ToolMessage(content=json.dumps({'query_status':'found','note_id':'N001'}),tool_call_id='old-success')]
        text=json.dumps(packets(self.assemble(self.context(),messages=core)))
        self.assertIn('"state": "needs_review"',text);self.assertNotIn('"state": "resolved"',text)

    def test_successful_corrected_note_update_repairs_target_not_original_version(self):
        args={'action':'update','note_id':'N001','title':'self','content':'body','expected_version':'v1'}
        self.record(name='write_note',args=args,payload={'error':{'code':'version_conflict'}})
        context=self.context();self.assemble(context)
        fixed={**args,'expected_version':'v2'}
        core=[HumanMessage(content='更新N001'),AIMessage(content='',tool_calls=[{
            'name':'write_note','args':fixed,'id':'fixed-update','type':'tool_call'}]),
            ToolMessage(content=json.dumps({'saved':True,'note_id':'N001','version':'v3'}),tool_call_id='fixed-update')]
        text=json.dumps(packets(self.assemble(context,messages=core)))
        self.assertIn('"state": "resolved"',text)

    def test_explicit_old_task_id_is_a_scoped_handoff_reference(self):
        self.record(lane='aabbccddeeff')
        actual=self.assemble(self.context(),query='继续处理任务 aabbccddeeff')
        self.assertIn('SELF_TIMEOUT',str(actual))
        actual=self.assemble(self.context(),query='继续任务 aabbccddeeff，但只处理笔记 N999',task_id='different-T')
        self.assertNotIn('SELF_TIMEOUT',str(actual))

    def test_short_numeric_record_id_is_matched_only_in_explicit_record_context(self):
        self.record(name='learning_records',args={'action':'read','record_id':1},payload={'error':{'code':'WRONG-RECORD-ONE'}},task='self学习记录')
        self.record(lane='old-two',name='learning_records',args={'action':'read','record_id':2},
                    payload={'error':{'code':'RIGHT-RECORD-TWO'}},task='self学习记录')
        context=self.context()
        def view(query):return context.assemble([HumanMessage(content=query)],actor='learning',step=1,
            task_id='new-T',query=query,tools=[learning_records])
        for query in ('继续读取self学习记录 2','查看 record_id=2'):
            actual=view(query);self.assertIn('RIGHT-RECORD-TWO',str(actual));self.assertNotIn('WRONG-RECORD-ONE',str(actual))
        self.assertFalse(packets(view('读取self学习记录编号 3')))
        generic=view('复习self学习记录，今天学2分钟')
        self.assertIn('WRONG-RECORD-ONE',str(generic))

    def test_saved_project_todo_task_id_is_not_confused_with_execution_task_id(self):
        todo_id='1234567890abcdef1234567890abcdef'
        self.record(name='task_board',args={'action':'create','title':'self待办'},status='done',task='self待办',
                    payload={'saved':True,'task_id':todo_id})
        context=self.context();query='继续查看self待办 '+todo_id
        actual=context.assemble([HumanMessage(content=query)],actor='learning',step=1,task_id='new-T',query=query,tools=[task_board])
        self.assertTrue(packets(actual));self.assertIn(todo_id,json.dumps(packets(actual)))
        self.assertEqual(packets(actual)[0]['records'][0]['receipt']['task_id'],todo_id)

    def test_multiple_calls_preserve_every_matching_record(self):
        for n in range(60):
            self.record(lane='old-'+str(n),identifier='error-'+str(n),args={'note_id':'NOTE-'+str(n)},
                payload={'error':{'code':'SELF_TIMEOUT_'+str(n),'message':'诊断信息'*300}},task='self笔记查询')
        context=self.context();sizes=[]
        for step in range(1,4):
            actual=self.assemble(context,query='继续self笔记查询',step=step)
            package=packets(actual);self.assertTrue(package)
            sizes.append(len(json.dumps(package,ensure_ascii=False)))
            self.assertEqual(len(package[0]['records']),60)
            self.assertEqual(package[0]['omitted_count'],0)
            self.assertIsNone(context.manifests[-1]['input_budget'])
        self.assertEqual(len(set(sizes)),1)
        self.assertFalse(any(s.kind=='task_handoff' for s in context.assembler.sources))

    def test_legacy_env_does_not_discard_handoff(self):
        for n in range(3):self.record(identifier=str(n),payload={'error':{'code':'ERROR-'+str(n),'message':'说明'*300}})
        with patch.dict('os.environ',{'PET_CONTEXT_WINDOW_TOKENS':'1800','PET_CONTEXT_OUTPUT_RESERVE':'256'}):
            context=self.context()
        actual=self.assemble(context)
        self.assertTrue(packets(actual))
        stats=context.manifests[-1]['task_handoff']
        self.assertTrue(stats['delivered']);self.assertEqual(stats['included_count'],3)

    def test_later_new_task_reads_completed_sibling_records(self):
        self.record();context=self.context();self.assemble(context)
        self.record(lane='finished-B',args={'note_id':'N002'},payload={'error':{'code':'LATER-RECORD'}})
        self.manager.tasks['new-B']={'agent':'learning','task':'读取N002'}
        actual=self.assemble(context,task_id='new-B',query='读取N002')
        self.assertIn('LATER-RECORD',str(actual));self.assertNotIn('SELF_TIMEOUT',str(actual))

    def test_unknown_write_stays_unknown_without_becoming_saved_product(self):
        self.record(name='write_note',args={'action':'update','note_id':'N001'},status='unknown',
                    payload={'saved':True,'note_id':'N001','error_type':'TimeoutError'})
        package=packets(self.assemble(self.context()))[0]
        self.assertEqual(package['records'][0]['state'],'unknown')
        self.assertEqual(package['counts']['historical_success'],0)

    def test_other_current_running_child_is_not_an_interrupted_old_write(self):
        self.record(lane='running-T',name='write_note',args={'action':'update','note_id':'N001'},status='dispatched',payload={})
        self.manager.request_id='current'
        self.manager.tasks['running-T']={'agent':'learning','status':'running','request_id':'current'}
        self.assertFalse(packets(self.assemble(self.context())))

    def test_new_independent_job_receives_no_old_handoff(self):
        self.record()
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        job=self.store.create('s','p','t','new question','new-origin')
        self.claim.close();self.claim=self.store.claim(job['job_id'],'s',job['revision'],'new-attempt')
        self.addCleanup(self.claim.close)
        self.durable=DurableContext(self.claim,RunControl());self.durable.configure(self.ws,{'fixture':1})
        self.assertFalse(packets(self.assemble(self.context())))


class HandoffIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_followup_and_new_delegation_deliver_handoff_at_model_boundary(self):
        from pydantic import Field
        from langchain_core.outputs import ChatGeneration,ChatResult
        from learning_eval.tests.test_light_continuation import FollowupModel
        from companion_harness.request_pipeline import run_turn
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        fixture=HandoffTests(methodName='runTest');fixture.setUp();self.addCleanup(fixture.doCleanups)
        note=fixture.ws.notes.save('self原笔记','ACTUAL-NOTE-BODY：self代表当前实例。')
        fixture.record(args={'note_id':note.note_id})
        fixture.record(identifier='saved',name='write_note',args={'action':'create','title':'self','content':'PRIVATE-SAVED-BODY'},
                       payload={'saved':True,'note_id':note.note_id},status='done')
        fixture.store.finish(fixture.claim,{'status':'incomplete'});fixture.claim.close()
        fixture.store.put(fixture.job_id,'configuration',{'strategy':'fixture','character':fixture.ws.character_id,'protocol':1})
        old=fixture.store.get(fixture.job_id,'s')
        question='继续解释self，参考笔记 '+note.note_id
        pending=fixture.store.create('s','p','t',question,'next-user',extra={
            'followup_candidates':[{'job_id':old['job_id'],'revision':old['revision']}]})
        claim=fixture.store.claim(pending['job_id'],'s',pending['revision'],'next');self.addCleanup(claim.close)
        durable=DurableContext(claim,RunControl(),'followup',question)
        class Model(FollowupModel):
            main_steps:int=0
            child_seen:list=Field(default_factory=list)
            note_id:str=''
            async def _agenerate(model,messages,**kwargs):
                names={t['function']['name'] for t in kwargs.get('tools',[])}
                if 'resolve_followup' in names:return await super()._agenerate(messages,**kwargs)
                model.seen.append(messages)
                if 'start_task' in names:
                    model.main_steps+=1
                    if model.main_steps==1:
                        reply=AIMessage(content='',tool_calls=[{'name':'start_task','id':'new-delegation','type':'tool_call',
                            'args':{'agent':'learning','task':'继续解释self，参考笔记 '+model.note_id,'key':'new-task-key','expected_output':'返回有真实笔记依据的self解释',
                                    'tool_scope':[{'name':'read_note','actions':[]}]}}])
                    elif any('"status": "success"' in str(m.content) for m in messages):
                        reply=AIMessage(content='已依据真实笔记继续解释。')
                    else:reply=AIMessage(content="")
                else:
                    model.child_seen.append(messages)
                    if not any(isinstance(m,ToolMessage) for m in messages):
                        reply=AIMessage(content='',tool_calls=[{'name':'read_note','args':{'note_id':model.note_id},'id':'new-read','type':'tool_call'}])
                    else:reply=AIMessage(content='',tool_calls=[{'name':'submit_task_result','id':'submit',
                        'type':'tool_call','args':{'summary':'已读取笔记，self表示当前实例。','completion':'completed','gaps':[]}}])
                reply.usage_metadata={'input_tokens':5,'output_tokens':2,'total_tokens':7}
                return ChatResult(generations=[ChatGeneration(message=reply)])
        model=Model(target=old['job_id'],note_id=note.note_id)
        with durable.bind():
            result=await run_turn(fixture.ws,question,model,{'name':'测试'},{'id':'fixture'},
                message_id='next-user',learn_memory=False,web=False,vision=False)
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(durable.job_id,old['job_id']);self.assertEqual(len(model.child_seen),2)
        first=packets(model.child_seen[0]);self.assertTrue(first)
        self.assertIn('SELF_TIMEOUT',json.dumps(first));self.assertIn('"state": "historical_success"',json.dumps(first))
        self.assertNotEqual(first[0]['for_task'],'old-T')
        self.assertIn('"state": "resolved"',json.dumps(packets(model.child_seen[1])))
        self.assertEqual(str(model.child_seen[1]).count('ACTUAL-NOTE-BODY'),1)
        delegated=[m for m in model.child_seen[0] if m.additional_kwargs.get('context_origin',{}).get('kind')=='delegated_task']
        self.assertTrue(delegated);self.assertNotIn('SELF_TIMEOUT',str(delegated))
        self.assertEqual(len(fixture.ws.notes.list()),1)
        evidence={'mode':'fixed-model-real-agent-loop','real_provider_calls':0,'selected_job_id':durable.job_id,
            'child_model_calls':len(model.child_seen),'delegation_contains_old_error':False,
            'first_handoff':first,'second_handoff':packets(model.child_seen[1]),'actual_note_count':len(fixture.ws.notes.list()),
            'second_input_note_body_occurrences':str(model.child_seen[1]).count('ACTUAL-NOTE-BODY'),
            'child_context_manifests':[e for e in result['events'] if e['event']=='context_assembled' and e.get('agent')=='learning']}
        (Path(__file__).resolve().parents[1]/'reports/task-handoff-model-boundary.json').write_text(
            json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')

    async def test_compacting_old_success_does_not_create_a_new_success_event(self):
        from agent_core.context_compaction import ContextCompactor,CompactionPolicy
        fixture=HandoffTests(methodName='runTest');fixture.setUp();self.addCleanup(fixture.doCleanups)
        from agent_core.content_blocks import declare
        payload=declare({'query_status':'found','id':'N001','version':'v1','content':'self属性说明。'*1000,'truncated':False},
                        'read_note',[(('content',),{'note_id':'N001','version':'v1'})],identity=('id','version'))
        fixture.record(lane='new-T',identifier='old-success',payload=payload,status='done',completed=True)
        fixture.record(lane='later-failed',identifier='newer-failure')
        core=[HumanMessage(content='继续self笔记'),AIMessage(content='',tool_calls=[{
            'name':'read_note','args':{'note_id':'N001'},'id':'old-success','type':'tool_call'}]),
            ToolMessage(content=json.dumps(payload,ensure_ascii=False),tool_call_id='old-success')]
        from agent_core.context_assembly import ContextAssembler
        context=fixture.context()
        context.assembler=ContextAssembler(context.scope,'继续self笔记任务',window_tokens=32768,output_reserve=4096)
        fixture.assemble(context,messages=core,query='继续self笔记')
        context.compactor=ContextCompactor(CompactionPolicy(trigger_ratio=.1,target_ratio=.05,keep_recent_groups=0,min_body_tokens=100),scope=context.scope)
        async def summarize(*args,**kwargs):return 'self是当前实例。'
        actual=await context.prepare_model_input(core,actor='learning',task_id='new-T',step=2,query='继续self笔记',tools=TOOLS,summarize=summarize)
        self.assertTrue(context.manifests[-1]['compaction']['changed'])
        text=json.dumps(packets(actual));self.assertIn('"state": "needs_review"',text)
        self.assertNotIn('"state": "resolved"',text)

    async def test_parallel_child_assemblies_keep_their_own_handoff(self):
        import asyncio
        fixture=HandoffTests(methodName='runTest');fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.record()
        fixture.record(lane='old-B',args={'note_id':'N002'},payload={'error':{'code':'SECOND-TASK-ERROR'}})
        fixture.manager.tasks['new-B']={'agent':'learning','task':'读取N002'}
        context=fixture.context()
        async def view(task_id,note_id):
            return await context.prepare_model_input([HumanMessage(content='读取'+note_id)],actor='learning',
                step=1,task_id=task_id,query='读取'+note_id,tools=TOOLS)
        first,second=await asyncio.gather(view('new-T','N001'),view('new-B','N002'))
        self.assertIn('SELF_TIMEOUT',str(first));self.assertNotIn('SECOND-TASK-ERROR',str(first))
        self.assertIn('SECOND-TASK-ERROR',str(second));self.assertNotIn('SELF_TIMEOUT',str(second))


if __name__=='__main__':unittest.main()
