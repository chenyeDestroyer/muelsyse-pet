"""工具策略/两阶段恢复合同：真实临时SQLite与文件，固定模型，无服务商调用。"""
import asyncio
from dataclasses import dataclass,replace
import importlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage,HumanMessage,ToolMessage,messages_to_dict


@dataclass
class Request:
    tool_call: dict

    def override(self,**kwargs):return replace(self,**kwargs)


def call(name='read_note',identifier='call-1',**args):
    return {'name':name,'id':identifier,'args':args,'type':'tool_call'}


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    def api(self):
        name='agent_core.tool_policy'
        self.assertIsNotNone(importlib.util.find_spec(name),'缺少集中工具策略和执行器')
        return importlib.import_module(name)

    async def test_transient_read_retries_only_tool_and_logs_no_arguments(self):
        api=self.api();attempts=[];events=[]
        async def execute():
            attempts.append(1)
            if len(attempts)==1:raise TimeoutError('SECRET-response-body')
            return ToolMessage(content='found',tool_call_id='call-1')
        result=await api.execute_tool(call(note_id='SECRET-note'),execute,on_retry=events.append)
        self.assertEqual(result.content,'found');self.assertEqual(len(attempts),2)
        self.assertEqual(len(events),1);self.assertNotIn('SECRET',json.dumps(events))

    async def test_parameter_error_write_and_unknown_tool_are_not_retried(self):
        api=self.api()
        for request,error in [(call(),ValueError('wrong field')),
                (call('document_write',filename='x.md'),TimeoutError()),
                (call('practice_records',action='create'),TimeoutError()),
                (call('unregistered_tool'),TimeoutError())]:
            with self.subTest(tool=request['name']):
                attempts=[]
                async def execute():attempts.append(1);raise error
                with self.assertRaises(type(error)):await api.execute_tool(request,execute)
                self.assertEqual(len(attempts),1)

    async def test_structured_transient_error_retries_but_validation_does_not(self):
        api=self.api()
        for code,expected in [('service_unavailable',2),('invalid_parameters',1)]:
            attempts=[]
            async def execute():
                attempts.append(1)
                return ToolMessage(content=json.dumps({'ok':False,'error':{'code':code}}),
                                   tool_call_id='call-1',status='error')
            result=await api.execute_tool(call(),execute)
            self.assertEqual(result.status,'error');self.assertEqual(len(attempts),expected)

    async def test_stop_between_attempts_prevents_second_execution(self):
        api=self.api();attempts=[]
        def check():
            if attempts:raise asyncio.CancelledError()
        async def execute():attempts.append(1);raise TimeoutError()
        with self.assertRaises(asyncio.CancelledError):await api.execute_tool(call(),execute,check=check)
        self.assertEqual(len(attempts),1)

    async def test_retries_have_a_fixed_upper_bound_and_conflicts_escape(self):
        from companion_harness.jobs import JobConflict
        api=self.api()
        for error,expected in [(TimeoutError(),2),(JobConflict('unknown effect'),1)]:
            attempts=[]
            async def execute():attempts.append(1);raise error
            with self.assertRaises(type(error)):await api.execute_tool(call(),execute)
            self.assertEqual(len(attempts),expected)

    async def test_policy_keeps_old_write_definition_and_centralizes_reconciliation(self):
        from agent_core.evidence import WRITE_TOOLS,WRITE_ACTIONS
        api=self.api()
        self.assertIs(WRITE_TOOLS,api.WRITE_TOOLS);self.assertIs(WRITE_ACTIONS,api.WRITE_ACTIONS)
        self.assertEqual(api.tool_policy('document_prepare',{}).kind,'derived')
        self.assertTrue(api.tool_policy('write_note',{}).reconcilable)
        self.assertTrue(api.tool_policy('practice_records',{'action':'assess'}).is_write)
        self.assertFalse(api.tool_policy('practice_records',{'action':'read'}).is_write)
        self.assertFalse(api.tool_policy('document_write',{}).reconcilable)

    async def test_derived_pdf_reuses_committed_batches_after_transient_failure(self):
        from learning_eval.tests.test_long_pdf import LongPDFTests,make_pdf
        from companion_harness.pdf_pipeline import parse_document
        fixture=LongPDFTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        raw=make_pdf(45);fired=[]
        def worker(source,output,start,end,use_formula_ocr,check=None):
            if start==20 and not fired:
                fired.append(1);fixture.calls.append((start,end));raise TimeoutError('batch timeout')
            return fixture.worker(source,output,start,end,use_formula_ocr,check)
        async def execute():return parse_document(raw,'fixture.pdf',fixture.root/'cache',use_formula_ocr=False)
        with patch('companion_harness.pdf_pipeline.run_batch',worker):
            result=await self.api().execute_tool(call('document_prepare',document_id='fixture'),execute)
        self.assertEqual(len(result['pages']),45)
        self.assertEqual(fixture.calls,[(0,20),(20,40),(20,40),(40,45)])


class DurablePolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from companion_harness.jobs import JobStore
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.ws=ProjectWorkspace(self.root/'work','u','p','t')
        self.store=JobStore(self.root/'jobs.sqlite','u')
        job=self.store.create('s','p','t','保存并核对成果','origin')
        self.ws.conversation.add_user('t',job['original_text'],'origin')
        self.claim=self.store.claim(job['job_id'],'s',job['revision'],'first')
        self.addCleanup(lambda:self.claim.close())
        self.context=DurableContext(self.claim,RunControl());self.context.configure(self.ws,{'fixture':1})

    def schema(self):
        with self.store.connect() as db:
            return [tuple(r) for r in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")]

    async def test_retry_uses_one_checkpoint_and_preserves_schema_and_record_shape(self):
        before=self.schema();attempts=[]
        async def execute(request):
            attempts.append(1)
            if len(attempts)==1:raise TimeoutError()
            return ToolMessage(content='read success',tool_call_id=request.tool_call['id'])
        await self.context.tool(Request(call(note_id='N1')),execute,'learning')
        self.assertEqual(len(attempts),2)
        rows=self.store.items(self.context.job_id,'tool:');self.assertEqual(len(rows),1)
        self.assertEqual(set(rows[0][1]),{'name','args','original_args','fingerprint','operation_id','status','is_write','message','receipt_order'})
        self.assertEqual(self.schema(),before)

    async def test_failed_return_is_not_committed_and_safe_read_can_be_retried(self):
        async def failed(request):return ToolMessage(content='bad field',tool_call_id='call-1',status='error')
        await self.context.tool(Request(call()),failed,'learning')
        self.assertNotIn(self.context.load('progress')['status'],('committed','read'))
        attempts=[]
        async def fixed(request):attempts.append(1);return ToolMessage(content='fixed',tool_call_id='call-1')
        result=await self.context.tool(Request(call()),fixed,'learning')
        self.assertEqual(result.content,'fixed');self.assertEqual(attempts,[1])

    async def test_unknown_write_is_executed_once_and_cannot_be_blindly_resumed(self):
        from companion_harness.jobs import JobConflict
        attempts=[];request=Request(call('document_write',filename='file.md',content='body',operation_key='write'))
        async def execute(request):attempts.append(1);raise TimeoutError()
        with self.assertRaises(TimeoutError):await self.context.tool(request,execute,'learning')
        self.context.tool_error(request.tool_call,'learning',ToolMessage(content='unknown',tool_call_id='call-1',status='error'))
        self.assertEqual(self.store.items(self.context.job_id,'tool:')[0][1]['status'],'unknown')
        with self.assertRaises(JobConflict):self.context.configure(self.ws,{'fixture':1})
        self.assertEqual(attempts,[1])

    async def test_unknown_write_blocks_new_call_id_and_lane_in_same_attempt(self):
        from companion_harness.jobs import JobConflict
        attempts=[]
        async def execute(request):attempts.append(1);raise TimeoutError()
        request=Request(call('document_write','first',filename='file.md'))
        with self.assertRaises(TimeoutError):await self.context.tool(request,execute,'research')
        self.context.tool_error(request.tool_call,'research',ToolMessage(content='unknown',tool_call_id='first',status='error'))
        with self.assertRaises(JobConflict):
            await self.context.tool(Request(call('document_write','second',filename='file.md')),execute,'another-lane')
        self.assertEqual(attempts,[1])

    async def test_uncertain_write_error_return_also_blocks_new_write(self):
        from companion_harness.jobs import JobConflict
        attempts=[]
        async def execute(request):
            attempts.append(1)
            return ToolMessage(content=json.dumps({'error_type':'TimeoutError'}),tool_call_id=request.tool_call['id'],status='error')
        await self.context.tool(Request(call('document_write','first',filename='file.md')),execute,'research')
        self.assertEqual(self.context.load('tool:research:first')['status'],'unknown')
        with self.assertRaises(JobConflict):
            await self.context.tool(Request(call('write_note','second',title='替代写入',content='body')),execute,'learning')
        self.assertEqual(attempts,[1]);self.assertEqual(self.ws.notes.list(),[])

    async def test_explicit_parameter_rejection_still_allows_corrected_write(self):
        from pydantic import BaseModel,ValidationError
        class Parameters(BaseModel):filename:int
        try:Parameters(filename='not-an-integer')
        except ValidationError as error:validation=error
        request=Request(call('document_write','bad',filename='bad'))
        async def rejected(request):raise validation
        with self.assertRaises(ValidationError):await self.context.tool(request,rejected,'research')
        self.context.tool_error(request.tool_call,'research',ToolMessage(content='invalid_parameters',tool_call_id='bad',status='error'),rejected=True)
        attempts=[]
        async def fixed(request):
            attempts.append(1)
            return ToolMessage(content=json.dumps({'saved':True,'filename':'fixed.md'}),tool_call_id=request.tool_call['id'])
        result=await self.context.tool(Request(call('document_write','corrected',filename='fixed.md')),fixed,'research')
        self.assertTrue(json.loads(result.content)['saved']);self.assertEqual(attempts,[1])

    async def test_analysis_coverage_rejection_allows_read_then_corrected_submission(self):
        from agent_core.context import TurnContext,bind_turn
        from companion_harness.document_tools import document_tools
        from companion_harness.document_errors import DocumentError,tool_error
        from learning_eval.tests.test_long_pdf import make_pdf
        from agent_core import tool_policy as policy
        item=self.ws.documents.register('analysis.pdf',make_pdf(1));docid=item['document_id']
        (self.ws.documents.root/docid/'document.json').write_text(json.dumps({'version':'v1','sections':[
            {'section_id':'s1','markdown':'first'},{'section_id':'s2','markdown':'second'}]}),encoding='utf-8')
        tool=next(t for t in document_tools(self.ws,'research') if t.name=='document_analysis_submit')
        args={'document_id':docid,'version':'v1','findings':[{'topic':'主题','summary':'说明','section_ids':['s1']}]}
        request=Request(call('document_analysis_submit','incomplete',**args))
        async def execute(request):return await tool.ainvoke(request.tool_call)
        with bind_turn(TurnContext('u','t','origin',self.context.job['original_text'])) as turn:
            with self.assertRaises(DocumentError) as caught:await self.context.tool(request,execute,'research')
            self.assertEqual(caught.exception.code,'analysis_coverage')
            self.context.tool_error(request.tool_call,'research',ToolMessage(content=json.dumps(tool_error(caught.exception)),
                tool_call_id='incomplete',status='error'),rejected=policy.known_rejection('document_analysis_submit',error=caught.exception))
            self.assertEqual(self.context.load('tool:research:incomplete')['status'],'error')
            self.ws.documents.read(docid,0,turn,'research')
            args['findings'][0]['section_ids']=['s1','s2']
            result=await self.context.tool(Request(call('document_analysis_submit','corrected',**args)),execute,'research')
        self.assertTrue(json.loads(result.content)['saved'])
        self.assertEqual(len(list((self.ws.documents.root/docid).glob('analysis-*.json'))),1)
        self.assertFalse(policy.known_rejection('document_write',error=DocumentError('analysis_coverage','not a contract here')))

    async def test_outer_cancellation_does_not_start_another_shielded_read_attempt(self):
        ready=asyncio.Event();release=asyncio.Event();attempts=[]
        async def execute(request):
            attempts.append(1);ready.set();await release.wait()
            if len(attempts)==1:raise TimeoutError('first attempt failed after outer cancel')
            return ToolMessage(content='second attempt',tool_call_id='call-1')
        task=asyncio.create_task(self.context.tool(Request(call()),execute,'learning'))
        await ready.wait();task.cancel();await asyncio.sleep(.01);release.set()
        with self.assertRaises(asyncio.CancelledError):await asyncio.wait_for(task,2)
        self.assertFalse(self.context.control.stopped.is_set())
        self.assertEqual(attempts,[1])

    async def test_outer_cancellation_still_waits_for_started_writer_and_receipt(self):
        ready=asyncio.Event();release=asyncio.Event();target=self.root/'published.txt';attempts=[]
        async def execute(request):
            attempts.append(1);ready.set();await release.wait();target.write_text('committed',encoding='utf-8')
            return ToolMessage(content=json.dumps({'saved':True,'filename':'published.txt'}),tool_call_id='call-1')
        task=asyncio.create_task(self.context.tool(Request(call('document_write',filename='published.txt')),execute,'learning'))
        await ready.wait();task.cancel();await asyncio.sleep(.01);release.set()
        with self.assertRaises(asyncio.CancelledError):await asyncio.wait_for(task,2)
        self.assertEqual(target.read_text(encoding='utf-8'),'committed')
        self.assertEqual(self.store.items(self.context.job_id,'tool:')[0][1]['status'],'done')
        self.assertEqual(attempts,[1])

    async def test_restarted_note_save_with_new_call_id_keeps_one_actual_note(self):
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        args={'action':'create','title':'同一成果','content':'保存后恢复，不重复。','operation_key':'model-key'}
        async def unused(request):raise AssertionError('write_note must use verified commit protocol')
        await self.context.tool(Request(call('write_note','old-id',**args)),unused,'learning')
        first=self.ws.notes.list()[0].note_id
        self.store.finish(self.claim,{'status':'incomplete'});self.claim.close()
        job=self.store.get(self.context.job_id,'s')
        self.claim=self.store.claim(job['job_id'],'s',job['revision'],'second')
        context=DurableContext(self.claim,RunControl());context.configure(self.ws,{'fixture':1})
        await context.tool(Request(call('write_note','new-id',**args)),unused,'learning')
        self.assertEqual([n.note_id for n in self.ws.notes.list()],[first])

    async def test_practice_write_with_new_call_id_keeps_one_archive(self):
        from agent_core.tools import build_tools
        from agent_core.context import TurnContext,bind_turn
        tool=next(t for t in build_tools(self.ws)['practice'] if t.name=='practice_records')
        args={'action':'create','topic':'self','question':'self指谁？','reference_answer':'当前实例',
              'rubric':'明确实例','operation_key':'model-key','mode':'standalone'}
        async def execute(request):return await tool.ainvoke(request.tool_call)
        turn=TurnContext('u','t','origin',self.context.job['original_text'])
        with bind_turn(turn):
            first=await self.context.tool(Request(call('practice_records','old-id',**args)),execute,'practice')
            self.store.finish(self.claim,{'status':'incomplete'});self.claim.close()
            from agent_core.durable import DurableContext
            from agent_core.run_control import RunControl
            job=self.store.get(self.context.job_id,'s')
            self.claim=self.store.claim(job['job_id'],'s',job['revision'],'second')
            context=DurableContext(self.claim,RunControl());context.configure(self.ws,{'fixture':1})
            second=await context.tool(Request(call('practice_records','new-id',**args)),execute,'practice')
        self.assertEqual(json.loads(first.content)['archive_id'],json.loads(second.content)['archive_id'])
        with self.ws.practice._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM practice_archives').fetchone()[0],1)

    async def test_real_agent_loop_retries_without_an_extra_model_decision(self):
        from contextlib import nullcontext
        from learning_eval.tests.test_resume_execution import PausingModel
        from langchain_core.outputs import ChatGeneration,ChatResult
        from companion_harness.request_pipeline import run_turn
        class ReadModel(PausingModel):
            note_id:str=''
            async def _agenerate(model,messages,**kwargs):
                model.seen.append(messages)
                if not any(isinstance(m,ToolMessage) for m in messages):
                    reply=AIMessage(content='',tool_calls=[call('read_note',note_id=model.note_id)])
                else:reply=AIMessage(content='已依据实际读取结果回答。')
                reply.usage_metadata={'input_tokens':4,'output_tokens':1,'total_tokens':5}
                return ChatResult(generations=[ChatGeneration(message=reply)])
        note=self.ws.notes.save('读取目标','真实临时笔记正文。')
        for persistent in (False,True):
            with self.subTest(persistent=persistent):
                attempts=[];original=self.ws.read_note
                def read(identifier):
                    attempts.append(1)
                    if len(attempts)==1:raise TimeoutError('transient read')
                    return original(identifier)
                model=ReadModel(note_id=note.note_id)
                with patch.object(self.ws,'read_note',read),self.context.bind() if persistent else nullcontext():
                    result=await run_turn(self.ws,self.context.intent_text,model,{'name':'测试'},{'id':'fixture'},
                        message_id='read-'+str(persistent),executor='single',learn_memory=False,web=False,vision=False)
                self.assertEqual(result['status'],'completed',result.get('errors'))
                self.assertEqual(len(attempts),2)
                self.assertEqual(len(model.seen),2)
                self.assertEqual(sum(e['event']=='tool_retry' for e in result['events']),1)
                self.assertTrue(all(m.status!='error' for m in model.seen[-1] if isinstance(m,ToolMessage)))


class RecoveryViewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from learning_eval.tests.test_light_continuation import ContinuationTests
        self.fixture=ContinuationTests(methodName='runTest');self.fixture.setUp()
        self.addCleanup(self.fixture.temp.cleanup)

    def api(self):
        name='agent_core.recovery_view'
        self.assertIsNotNone(importlib.util.find_spec(name),'缺少轻量恢复视图')
        return importlib.import_module(name)

    def seed(self,job):
        store=self.fixture.store
        store.put(job['job_id'],'supervisor',{'messages':messages_to_dict([AIMessage(content='PRIVATE-TRANSCRIPT '*2000)])})
        store.put(job['job_id'],'tool:early:1',{'name':'document_write','args':{},'is_write':True,
            'status':'unknown','operation_id':'unknown-op','message':messages_to_dict([
                ToolMessage(content=json.dumps({'error':{'code':'WRITE_UNKNOWN'}}),tool_call_id='1',status='error')])[0]})
        for n in range(35):
            store.put(job['job_id'],f'tool:z:{n:03d}',{'name':'read_note','args':{},'is_write':False,
                'status':'done','operation_id':str(n),'message':messages_to_dict([
                    ToolMessage(content='PRIVATE-TOOL-BODY '*2000,tool_call_id=f'{n:03d}')])[0]})

    async def test_card_has_unknown_write_and_references_bodies_without_copying_them(self):
        job=self.fixture.original();self.seed(job)
        with self.fixture.store.connect() as db:before=db.execute('SELECT key,value FROM resume_checkpoints ORDER BY key').fetchall()
        cards=self.api().candidate_cards(self.fixture.store,[job],self.fixture.ws)
        rendered=json.dumps(cards,ensure_ascii=False)
        self.assertNotIn('PRIVATE-',rendered)
        self.assertEqual(cards[0]['unknown_writes'],1)
        self.assertIn('WRITE_UNKNOWN',rendered)
        with self.fixture.store.connect() as db:after=db.execute('SELECT key,value FROM resume_checkpoints ORDER BY key').fetchall()
        self.assertEqual([tuple(r) for r in before],[tuple(r) for r in after])

    async def test_only_selected_task_is_loaded_in_detail_and_route_sees_cards(self):
        from learning_eval.tests.test_light_continuation import InspectModel
        from agent_core.continuation import recovery_record
        first=self.fixture.original();second=self.fixture.original()
        self.fixture.store.put(first['job_id'],'supervisor',{'messages':messages_to_dict([AIMessage(content='UNSELECTED-DETAIL')])})
        self.fixture.store.put(second['job_id'],'supervisor',{'messages':messages_to_dict([AIMessage(content='SELECTED-DETAIL')])})
        candidates=[{'job_id':j['job_id'],'revision':j['revision']} for j in (first,second)]
        with patch('agent_core.continuation.recovery_record',wraps=recovery_record) as reader:
            _,model,result=await self.fixture.followup(first,'继续第二个任务',model=InspectModel(target=second['job_id']),candidates=candidates)
        self.assertEqual(result['status'],'completed')
        self.assertEqual([args.args[1]['job_id'] for args in reader.call_args_list],[second['job_id']])
        self.assertNotIn('UNSELECTED-DETAIL',str(model.seen))
        self.assertNotIn('SELECTED-DETAIL',str(model.seen[0]));self.assertIn('SELECTED-DETAIL',str(model.seen[-1]))

    async def test_new_task_does_not_load_old_execution_details(self):
        from learning_eval.tests.test_light_continuation import InspectModel
        from agent_core.continuation import recovery_record
        job=self.fixture.original()
        with patch('agent_core.continuation.recovery_record',wraps=recovery_record) as reader:
            _,_,result=await self.fixture.followup(job,'新的独立问题',action='new',model=InspectModel(action='new',target=job['job_id']))
        self.assertEqual(result['status'],'completed');self.assertEqual(reader.call_count,0)

    async def test_document_progress_is_read_without_starting_parser(self):
        import pymupdf
        job=self.fixture.original();ws=self.fixture.ws
        with pymupdf.open() as doc:
            doc.new_page();raw=doc.tobytes()
        item=ws.documents.register('fixture.pdf',raw);docid=item['document_id']
        meta=ws.documents.root/docid/'meta.json';value=json.loads(meta.read_text(encoding='utf-8'))
        value.update(status='failed',parse_progress={'completed_pages':20,'total_pages':40,'failed_range':[21,40]})
        meta.write_text(json.dumps(value),encoding='utf-8')
        self.fixture.store.put(job['job_id'],'tool:research:pdf',{'name':'document_prepare','args':{'document_id':docid},
            'status':'error','is_write':False,'operation_id':'pdf'})
        with patch.object(ws.documents,'prepare',side_effect=AssertionError('routing must be read-only')):
            cards=self.api().candidate_cards(self.fixture.store,[job],ws)
        self.assertIn('completed_pages',json.dumps(cards));self.assertIn(docid,json.dumps(cards))

    async def test_single_agent_receipts_are_visible_without_manager_tasks(self):
        job=self.fixture.original()
        self.fixture.store.put(job['job_id'],'tool:single:save',{'name':'write_note','args':{},'is_write':True,
            'status':'done','operation_id':'op','message':messages_to_dict([
                ToolMessage(content=json.dumps({'saved':True,'note_id':'note-existing'}),tool_call_id='save')])[0]})
        cards=self.api().candidate_cards(self.fixture.store,[job],self.fixture.ws)
        self.assertIn('note-existing',json.dumps(cards[0]['saved_receipts']))


if __name__=='__main__':unittest.main()
