"""Normal follow-up and all product-comparison arms read the same persisted evidence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult
from agent_core.continuation import recovery_record
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from companion_harness.jobs import JobConflict, JobStore
from companion_harness.request_pipeline import run_turn
from learning_eval.ablation import _tree_hash, workspace_at
from learning_eval.resume_experiment import run_episode
from learning_eval.tests.test_light_continuation import InspectModel


class ReadingProbe(InspectModel):
    note_id: str
    main_step: int = 0

    async def _agenerate(self, messages, **kwargs):
        names = {tool['function']['name'] for tool in kwargs.get('tools', [])}
        if 'resolve_followup' in names:
            return await super()._agenerate(messages, **kwargs)
        self.seen.append(messages)
        call = None
        if 'start_task' in names:
            self.main_step += 1
            if self.main_step == 1:
                call = {'name':'start_task','id':'delegate','args':{'agent':'research','key':'room-note',
                    'task':'重新读取指定声学笔记 ' + self.note_id,'expected_output':'给出原文与复核标记',
                    'tool_scope':[{'name':'read_note','actions':[]}]}}
        elif 'read_note' in names:
            if not any(isinstance(m, ToolMessage) and m.tool_call_id == 'current-read' for m in messages):
                call = {'name':'read_note','id':'current-read','args':{'note_id':self.note_id}}
            elif 'submit_task_result' in names:
                call = {'name':'submit_task_result','id':'completed','args':{
                    'summary':'本次读取成功，已复核标记。','completion':'completed','gaps':[]}}
        reply = AIMessage('本次声学记录读取成功。' if call is None else '', tool_calls=[call] if call else [],
                          usage_metadata={'input_tokens':4,'output_tokens':2,'total_tokens':6})
        return ChatResult(generations=[ChatGeneration(message=reply)])


class HistoricalErrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.seed = self.root / 'seed'
        self.ws = workspace_at(self.seed / 'workspace')
        self.store = JobStore(self.seed/'jobs.sqlite', self.ws.user_id)
        self.note = self.ws.notes.save('建筑声学', '房间测量的可见复核标记')
        self.job = self.store.create('eval', self.ws.project_id, self.ws.thread_id,
                                    '读取大厅声学测量笔记', 'acoustics-origin')
        self.question = '继续上次的声学记录检查。告诉我先前的错误码，再重新读取笔记 ' + self.note.note_id + '。只读。'
        self.code = 'ACOUSTICS_TIMEOUT_' + uuid4().hex[:12]
        self.row('timed-out', ToolMessage(json.dumps({'ok':False, 'error': {
            'code': self.code, 'message':'RAW-PRIVATE-FAILURE-TEXT', 'stacktrace':'internal debug data'}}),
            status='error', tool_call_id='timed-out'))
        self.signature = {'strategy':'historical-test','character':'muelsyse','protocol':1,
                          'skills_enabled':False,'skill_runtime_schema':1}
        self.options = {'name':'测试'}, {'id':'historical-test'}
        claim = self.store.claim(self.job['job_id'],'eval',self.job['revision'],'old-attempt')
        self.store.finish(claim,{'status':'incomplete','stop_reason':'request_timeout'})
        claim.close()
        self.job = self.store.get(self.job['job_id'], 'eval')

    def row(self, key, message, *, status='done', write=False):
        self.store.put(self.job['job_id'], 'tool:old-research:'+key, {'name':'read_note' if not write else 'document_write',
            'args':{'note_id':self.note.note_id},'status':status,'is_write':write,
            'message':messages_to_dict([message])[0] if message else None})

    def packet(self, model):
        for batch in model.seen:
            for msg in batch:
                prefix, separator, body = str(msg.content).partition('\n')
                if separator and '恢复记录' in prefix:
                    return json.loads(body)
        self.fail('the execution model did not receive a program recovery record')

    async def test_formal_route_and_each_acceptance_arm_show_identical_failure_provenance(self):
        meta = {'job_id':self.job['job_id'], 'note_id':self.note.note_id,
                'recovery_context':json.dumps({'job_id':self.job['job_id'],'notice':'SHORT-ABLATION-NOTICE'})}
        (self.seed/'metadata.json').write_text(json.dumps(meta),encoding='utf8')
        case={'id':'Acoustics','turns':[self.question],'code':self.code,'marker':'房间测量'}
        digest=_tree_hash(self.seed)
        for variant in ('single','multi','prose'):
            model=ReadingProbe(note_id=self.note.note_id)
            from unittest.mock import patch
            from learning_eval import handoff_format_experiment as formats
            from learning_eval.resume_controls import ExperimentContext
            with (patch('learning_eval.resume_experiment.variant_scope', formats.scope),
                  patch('agent_core.context_assembly.RequestContext', ExperimentContext),
                  patch.object(formats.ContextAssembler, 'assemble', formats.assemble)):
                result,_=await run_episode({'variant':variant},self.root,case,model,*self.options,digest,self.signature)
            self.assertEqual(result['status'],'completed', result['turn_outcomes'][0].get('error'))
            reads = [e for e in result['events'] if e['event'] == 'tool_finished' and e.get('tool') == 'read_note']
            self.assertTrue(any(e.get('query_status') == 'found' for e in reads))
            self.assertFalse(any(e.get('saved') is True for e in result['events'] if e['event'] == 'tool_finished'))
            packet=self.packet(model)
            if variant=='single':
                reference=packet['tools']
            self.assertEqual(packet['tools'],reference)
            self.assertIn(self.code, str(reference))
            self.assertNotIn('RAW-PRIVATE-FAILURE-TEXT',str(model.seen))
            self.assertNotIn('SHORT-ABLATION-NOTICE',str(model.seen))
        model=ReadingProbe(note_id=self.note.note_id)
        from learning_eval.resume_controls import install_controls
        with install_controls():
            await run_episode({'variant':'no_handoff'},self.root,case,model,*self.options,digest,self.signature,
                              isolate_child_handoff=True)
        self.assertIn('SHORT-ABLATION-NOTICE',str(model.seen))
        self.assertNotIn(self.code,str(model.seen))
        # The real product routes a fresh user message before binding back to the historical job.
        current=self.store.create('eval',self.ws.project_id,self.ws.thread_id,self.question,'followup',
            extra={'followup_candidates':[{'job_id':self.job['job_id'],'revision':self.job['revision']}]})
        claim=self.store.claim(current['job_id'],'eval',current['revision'],'followup')
        durable=DurableContext(claim,RunControl(),'followup',self.question)
        model=ReadingProbe(target=self.job['job_id'],note_id=self.note.note_id)
        try:
            with durable.bind():
                result=await run_turn(self.ws,self.question,model,*self.options,message_id='followup',
                    skills_enabled=False,learn_memory=False,web=False,vision=False)
            self.assertEqual(result['status'],'completed')
            self.assertEqual(self.packet(model)['tools'], reference)
            self.assertEqual(self.packet(model)['last_attempts'][0]['stop_reason'],'request_timeout')
            self.assertNotIn('RAW-PRIVATE-FAILURE-TEXT',str(model.seen))
        finally:
            claim.close()

    def test_scope_message_identity_and_unknown_write_are_checked_from_storage(self):
        from companion_harness.workspace import ProjectWorkspace
        foreign=ProjectWorkspace(self.root/'other',self.ws.user_id,'other-project',self.ws.thread_id)
        with self.assertRaises(JobConflict):
            recovery_record(self.store,self.job,foreign)
        with self.assertRaises(JobConflict):
            recovery_record(self.store,{**self.job,'project_id':foreign.project_id},foreign)
        self.store.put(self.job['job_id'], 'supervisor',
                       {'messages': messages_to_dict([AIMessage('旧聊天称错误码为 CHAT_GUESSED_CODE。')])})
        self.row('uncertain', None, status='unknown', write=True)
        self.row('wrong-id',ToolMessage(json.dumps({'error':{'code':'FORGED_BY_WRONG_CALL'}}),
                                       tool_call_id='unrelated-call',status='error'))
        self.row('no-code',ToolMessage('RAW-OPAQUE-ERROR',tool_call_id='no-code',status='error'))
        self.row('unsafe-code',ToolMessage(json.dumps({'error':{'code':'Bearer PRIVATE-DEMO-TEXT'}}),
                                          tool_call_id='unsafe-code',status='error'))
        self.row('ordinary',ToolMessage(json.dumps({'query_status':'found','content':'例文中的错误码'}),tool_call_id='ordinary'))
        record=recovery_record(self.store,self.job,self.ws)
        by_key={row['record'].split(':')[-1]:row for row in record['tools']}
        self.assertEqual(by_key['uncertain']['historical_outcome'],'unknown_write')
        self.assertEqual(by_key['uncertain']['error'],{})
        self.assertEqual(by_key['no-code']['error'],{})
        self.assertIn('CHAT_GUESSED_CODE', str(record['supervisor']))
        self.assertNotIn('CHAT_GUESSED_CODE', str(record['tools']))
        self.assertNotIn('FORGED_BY_WRONG_CALL',str(record))
        self.assertNotIn('RAW-OPAQUE-ERROR',str(record))
        self.assertNotIn('PRIVATE-DEMO-TEXT',str(record))
        self.assertEqual(by_key['unsafe-code']['error'],{'code_status':'not_disclosable'})
        self.assertNotIn('historical_outcome',by_key['ordinary'])
        self.assertEqual(by_key['timed-out']['error'],{'code':self.code})
        self.assertEqual(by_key['timed-out']['tool_call_id'],'timed-out')
        self.assertEqual(by_key['timed-out']['target'],{'note_id':self.note.note_id})
        self.assertIn('RAW-PRIVATE-FAILURE-TEXT',str(self.store.items(self.job['job_id'],'tool:')))
