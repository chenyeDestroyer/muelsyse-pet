"""Light continuation through the formal model loop; no provider calls."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages import ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult
from companion_harness.jobs import JobStore
from companion_harness.workspace import ProjectWorkspace
from companion_harness.request_pipeline import run_turn
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from .test_resume_execution import PausingModel


def last_execution_input(model):
    return next(batch for batch in reversed(model.seen) if not str(batch[0].content).startswith("你是最终回复节点"))


class FollowupModel(PausingModel):
    action: str = 'continue'
    target: str = ''

    async def _agenerate(self, messages, **kwargs):
        names = {item['function']['name'] for item in kwargs.get('tools', [])}
        if 'resolve_followup' in names:
            self.seen.append(messages)
            reply = AIMessage(content='', tool_calls=[{'name':'resolve_followup', 'args':{
                'action':self.action, 'job_id':self.target}, 'id':'resolve', 'type':'tool_call'}])
            reply.usage_metadata = {'input_tokens':4, 'output_tokens':1, 'total_tokens':5}
            return ChatResult(generations=[ChatGeneration(message=reply)])
        if self.action in ('respond', 'new', 'clarify'):
            self.seen.append(messages)
            reply = AIMessage(content='本轮仅回答新消息，原任务保留。', usage_metadata={
                'input_tokens':4, 'output_tokens':1, 'total_tokens':5})
            return ChatResult(generations=[ChatGeneration(message=reply)])
        return await super()._agenerate(messages, **kwargs)


class InspectModel(FollowupModel):
    async def _agenerate(self, messages, **kwargs):
        if any(t['function']['name'] == 'resolve_followup' for t in kwargs.get('tools', [])):
            return await super()._agenerate(messages, **kwargs)
        self.seen.append(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content='按记录解释，并保留实际成果。',
            usage_metadata={'input_tokens':4,'output_tokens':1,'total_tokens':5}))])


class ChangedModel(FollowupModel):
    note_id: str = ''
    version: str = ''
    supervisor_steps: int = 0

    async def _agenerate(self, messages, **kwargs):
        names = {t['function']['name'] for t in kwargs.get('tools', [])}
        if 'resolve_followup' in names:
            return await super()._agenerate(messages, **kwargs)
        self.seen.append(messages)
        if 'start_task' in names:
            self.supervisor_steps += 1
            if self.supervisor_steps == 1:
                reply = AIMessage(content='', tool_calls=[{'name':'start_task','id':'updated-dispatch','type':'tool_call',
                    'args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'learning','task':'按用户新要求更新原笔记，补充限制说明。','key':'update-existing-note',
                            'tool_scope':[{'name':'write_note','actions':['update']}]}}])
            elif any('"status": "success"' in str(m.content) for m in messages):
                reply = AIMessage(content='已更新同一篇笔记并补充限制说明。')
            else:
                reply = AIMessage(content="")
        elif not any(isinstance(m, ToolMessage) for m in messages):
            reply = AIMessage(content='', tool_calls=[{'name':'write_note','id':'update-note','type':'tool_call',
                'args':{'action':'update','note_id':self.note_id,'expected_version':self.version,
                        'title':'总结','content':'新要求已合并；限制：这是离线验证。','operation_key':'update'}}])
        else:
            denied = any(isinstance(m,ToolMessage) and m.status=='error' for m in messages)
            reply = (AIMessage(content='',tool_calls=[{'name':'submit_task_result','id':'submit-update','type':'tool_call',
                'args':{'summary':'写入被拒绝，原文未修改。' if denied else '笔记更新完成，限制说明已加入。',
                        'completion':'partial' if denied else 'completed',
                        'gaps':[{'description':'本轮授权不允许更新笔记','tool_name':'write_note'}] if denied else []}}])
                if 'submit_task_result' in names else AIMessage(content='笔记更新完成，限制说明已加入。'))
        reply.usage_metadata = {'input_tokens':4,'output_tokens':1,'total_tokens':5}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class BrokenModel(InspectModel):
    async def _agenerate(self, messages, **kwargs):
        raise RuntimeError('offline fixture provider disconnected')


class RoutingPauseModel(InspectModel):
    async def _agenerate(self, messages, **kwargs):
        self.ready.set()
        await asyncio.Event().wait()


class ContinuationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = JobStore(self.root/'jobs.sqlite', 'u')
        self.ws = ProjectWorkspace(self.root/'work', 'u', 'p', 't')

    def original(self):
        job = self.store.create('s', 'p', 't', '保存一篇总结笔记', 'origin')
        claim = self.store.claim(job['job_id'], 's', job['revision'], 'first')
        self.store.finish(claim, {'status':'cancelled', 'usage':{'total_tokens':5, 'calls':1, 'complete':True}})
        claim.close()
        return self.store.get(job['job_id'], 's')

    async def followup(self, job, text, action='continue', model=None, executor='multi', candidates=None):
        current = self.store.create('s', 'p', 't', text, 'followup', extra={
            'followup_candidates':candidates or [{'job_id':job['job_id'], 'revision':job['revision']}]})
        claim = self.store.claim(current['job_id'], 's', current['revision'], 'next')
        control = RunControl()
        durable = DurableContext(claim, control, 'followup', text)
        model = model or FollowupModel(action=action, target=job['job_id'])
        try:
            with durable.bind():
                result = await control.run(run_turn(self.ws, text, model,
                    {'name':'测试'}, {'id':'fixture'}, message_id='followup',
                    learn_memory=False, web=False, vision=False, executor=executor))
            self.store.finish(claim, result)
            return durable, model, result
        finally:
            claim.close()

    async def test_arbitrary_followup_reaches_model_and_keeps_origin(self):
        job = self.original()
        text = '沿刚才的工作接着做，交付时请补充限制说明。'
        durable, model, result = await self.followup(job, text)
        self.assertEqual(durable.job_id, job['job_id'])
        self.assertEqual(durable.job['origin_message_id'], 'origin')
        seen = '\n'.join(str(m.content) for batch in model.seen for m in batch)
        self.assertIn(text, seen)
        self.assertIn(job['original_text'], seen)
        self.assertGreaterEqual(result['usage']['calls'], 2)
        self.assertIn('followup_router', {e.get('actor') for e in result['events'] if e['event'] == 'context_assembled'})
        self.assertEqual(len(self.store.get(job['job_id'], 's')['attempts']), 2)

    async def test_long_saved_transcript_is_not_duplicated_inside_recovery_packet(self):
        import hashlib
        from unittest.mock import patch
        job=self.original()
        replies=[''.join(hashlib.sha256(f'{i}:{j}'.encode()).hexdigest() for j in range(35))
                 for i in range(8)]
        self.store.put(job['job_id'],'supervisor',{'messages':messages_to_dict([
            HumanMessage(content=job['original_text']),*[AIMessage(content=t) for t in replies]]),
            'phase':'model_done','step':1,'dispatch':{}})
        self.store.put(job['job_id'],'partial_answer',replies[-1])
        model=InspectModel(target=job['job_id'])
        with patch.dict('os.environ',{'PET_CONTEXT_WINDOW_TOKENS':'32768','PET_CONTEXT_OUTPUT_RESERVE':'4096'}):
            _,_,result=await self.followup(job,'保留已有成果，继续处理新要求 KEEP-NEW-INTENT',model=model)
        self.assertEqual(result['status'],'completed',result.get('stop_reason'))
        execution=str([m.content for m in last_execution_input(model)])
        self.assertIn('KEEP-NEW-INTENT',execution)
        self.assertEqual(execution.count(replies[-1]),1)

    async def test_question_does_not_finish_original_task(self):
        job = self.original()
        durable, _, result = await self.followup(job, '先告诉我刚才哪里失败了。', 'respond')
        self.assertNotEqual(durable.job_id, job['job_id'])
        self.assertEqual(self.store.get(job['job_id'], 's')['status'], 'cancelled')
        self.assertEqual(result['status'], 'completed')

    async def test_independent_task_does_not_inherit_old_execution(self):
        job = self.original()
        durable, _, result = await self.followup(job, '解释另一个完全独立的问题。', 'new')
        self.assertNotEqual(durable.job_id, job['job_id'])
        self.assertFalse(durable.fresh_continuation)
        self.assertEqual(self.store.get(job['job_id'], 's')['status'], 'cancelled')
        self.assertEqual(result['status'], 'completed')

    async def test_old_children_are_not_started_during_restore(self):
        from agent_core.coordination import TaskManager
        job = self.original()
        self.store.put(job['job_id'], 'manager', {'tasks':{'old':{'task_id':'old', 'agent':'learning',
            'task':'过期写入', 'status':'interrupted', 'request_id':'before', 'result':None}}, 'keys':{}, 'turns':{}})
        claim = self.store.claim(job['job_id'], 's', job['revision'], 'check')
        durable = DurableContext(claim, RunControl(), 'followup', '现在只解释')
        durable.fresh_continuation = True
        manager = TaskManager(self.root/'manager')
        try:
            manager.restore_durable(durable)
            await asyncio.sleep(0)
            self.assertFalse(manager.handles)
            self.assertEqual(manager.tasks['old']['status'], 'interrupted')
        finally:
            await manager.close()
            claim.close()

    async def test_pending_tool_protocol_and_unsent_result_are_available(self):
        job = self.original()
        self.store.put(job['job_id'], 'supervisor', {'messages':messages_to_dict([
            HumanMessage(content=job['original_text']), AIMessage(content='', tool_calls=[{
                'name':'start_task','args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'research','task':'读取来源','key':'source'},
                'id':'pending-call','type':'tool_call'}])]), 'dispatch':{}})
        self.store.put(job['job_id'], 'manager', {'tasks':{'done':{'task_id':'done','request_id':'old',
            'agent':'research','task':'读取来源','status':'success','result':{'summary':'来源正文中的关键结论',
            'source_checks':{'source_id':'doc-123'}, 'errors':[]}}},'keys':{},'turns':{}})
        model = InspectModel(target=job['job_id'])
        _, model, result = await self.followup(job, '接着处理，但先解释来源。', model=model)
        execution = last_execution_input(model)
        self.assertIn('来源正文中的关键结论', str([m.content for m in execution]))
        self.assertIn('doc-123', str([m.content for m in execution]))
        self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == 'pending-call' for m in execution))
        self.assertIn('接着处理，但先解释来源。', str(execution[-1].content))
        self.assertEqual(result['status'], 'completed')

    async def test_error_reason_is_loaded_from_saved_result(self):
        job = self.original()
        self.store.put(job['job_id'],'supervisor',{'messages':messages_to_dict([
            HumanMessage(content=job['original_text']),AIMessage(content='已经向用户解释过第一部分。')])})
        with self.store.connect() as db:
            db.execute('UPDATE resume_attempts SET result=? WHERE job_id=?', (json.dumps({
                'stop_reason':'provider_error', 'errors':[{'code':'context_limit','error_type':'BadRequestError'}]}), job['job_id']))
        model = InspectModel(action='respond', target=job['job_id'])
        _, model, result = await self.followup(job, '刚才什么原因没有完成？', model=model)
        self.assertIn('context_limit', str([m.content for m in last_execution_input(model)]))
        self.assertIn('已经向用户解释过第一部分', str([m.content for m in last_execution_input(model)]))
        self.assertEqual(result['status'], 'completed')

    async def test_changed_requirement_updates_one_existing_note(self):
        job = self.store.create('s','p','t','保存一篇总结笔记','origin')
        claim = self.store.claim(job['job_id'],'s',job['revision'],'first')
        control = RunControl()
        durable = DurableContext(claim, control)
        signature = {'strategy':'fixture','character':self.ws.character_id,'protocol':1}
        durable.configure(self.ws, signature)
        ready = asyncio.Event()
        with durable.bind():
            task = asyncio.create_task(control.run(run_turn(self.ws, job['original_text'], PausingModel(pause=True, ready=ready),
                {'name':'测试'}, {'id':'fixture'}, message_id='first', executor='multi',
                learn_memory=False, web=False, vision=False)))
        await asyncio.wait_for(ready.wait(), 15)
        control.stop()
        first = await asyncio.wait_for(task, 15)
        self.store.finish(claim, first)
        claim.close()
        note = self.ws.notes.list()[0]
        model = ChangedModel(target=job['job_id'], note_id=note.note_id, version=self.ws.read_note(note.note_id)['version'])
        current = self.store.get(job['job_id'], 's')
        durable, model, result = await self.followup(current, '保留已经写好的内容，在原笔记补充限制说明后交付。', model=model)
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(len(self.ws.notes.list()), 1)
        self.assertIn('新要求已合并', self.ws.notes.read(note.note_id).path.read_text(encoding='utf-8'))
        self.assertEqual(durable.job['origin_message_id'], 'origin')
        self.assertEqual(len(self.store.get(job['job_id'],'s')['attempts']), 2)

    async def test_new_read_only_instruction_is_enforced_in_child(self):
        job = self.original()
        note = self.ws.notes.save('总结', '原始正文')
        model = ChangedModel(target=job['job_id'], note_id=note.note_id, version=self.ws.read_note(note.note_id)['version'])
        _, _, result = await self.followup(job, '接着核对，但不要保存也不要修改任何内容。', model=model)
        self.assertEqual(self.ws.notes.read(note.note_id).path.read_text(encoding='utf-8'), note.path.read_text(encoding='utf-8'))
        self.assertNotIn('新要求已合并', note.path.read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'incomplete')

    async def test_single_executor_receives_recovery_and_latest_input(self):
        job = self.original()
        model = InspectModel(target=job['job_id'])
        _, model, result = await self.followup(job, '沿前面的安排处理，补充一句说明。', model=model, executor='single')
        self.assertIn(job['original_text'], str([m.content for m in last_execution_input(model)]))
        self.assertIn('补充一句说明', str([m.content for m in last_execution_input(model)]))
        self.assertEqual(result['status'], 'completed')

    async def test_router_failure_keeps_task_and_accounts_unknown_usage(self):
        job = self.original()
        _, _, result = await self.followup(job, '接着处理上次的事情。', model=BrokenModel(target=job['job_id']))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.store.get(job['job_id'],'s')['status'], 'cancelled')
        self.assertEqual(result['usage']['calls'], 1)
        self.assertFalse(result['usage']['complete'])
        manifests = [e['manifest_id'] for e in result['events'] if e['event'] == 'context_assembled']
        self.assertEqual(len(manifests), 1)
        self.assertEqual(result.get('context_manifest_ids'), manifests)
        saved = json.loads((self.ws.root/'requests'/result['request_id']/'result.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['context_manifest_ids'], manifests)

    async def test_router_receives_full_user_message_with_retired_capacity_settings(self):
        from unittest.mock import patch
        job = self.original()
        text = '继续旧任务，同时保留这段用户原文与限制说明。' * 1200
        with patch.dict('os.environ', {'PET_CONTEXT_WINDOW_TOKENS': '2048', 'PET_CONTEXT_OUTPUT_RESERVE': '512'}):
            _, model, result = await self.followup(job, text)
        self.assertEqual(result['status'], 'completed', result['stop_reason'])
        self.assertGreater(result['usage']['calls'], 0)
        self.assertTrue(any(text in str(message.content) for messages in model.seen for message in messages))
        self.assertEqual(self.ws.conversation.read_message('t', 'followup')['content'], text)

    async def test_router_cannot_bind_unlisted_task(self):
        job = self.original()
        foreign = self.store.create('other-session','p','other-thread','其他任务','other-origin')
        durable, _, result = await self.followup(job, '继续处理。', model=InspectModel(target=foreign['job_id']))
        self.assertEqual(result['status'], 'incomplete')
        self.assertNotEqual(durable.job_id, foreign['job_id'])
        self.assertEqual(self.store.get(job['job_id'],'s')['status'], 'cancelled')

    async def test_cancellation_during_input_decision_preserves_message(self):
        job = self.original()
        text = '交付时补充来源，其他先保留。'
        pending = self.store.create('s','p','t',text,'cancel-input',extra={
            'followup_candidates':[{'job_id':job['job_id'],'revision':job['revision']}]})
        claim = self.store.claim(pending['job_id'],'s',pending['revision'],'cancel-route')
        control = RunControl()
        durable = DurableContext(claim,control,'followup',text)
        ready = asyncio.Event()
        try:
            with durable.bind():
                task = asyncio.create_task(control.run(run_turn(self.ws,text,RoutingPauseModel(ready=ready),
                    {'name':'测试'},{'id':'fixture'},message_id='cancel-input',learn_memory=False,
                    web=False,vision=False)))
            await asyncio.wait_for(ready.wait(),10)
            control.stop()
            result = await asyncio.wait_for(task,10)
            self.store.finish(claim,result)
            self.assertEqual(result['status'],'cancelled')
            self.assertEqual(self.ws.conversation.read_message('t','cancel-input')['content'],text)
            self.assertEqual(self.store.get(job['job_id'],'s')['status'],'cancelled')
            self.assertFalse(result['usage']['complete'])
        finally:
            claim.close()

    async def test_binding_is_atomic_for_user_update_and_journal_link(self):
        job = self.original()
        pending = self.store.create('s','p','t','新要求','atomic-input')
        claim = self.store.claim(pending['job_id'],'s',pending['revision'],'atomic')
        try:
            self.store.put(pending['job_id'],'usage:' + claim.attempt_id,'journal.jsonl')
            self.store.continue_claim(claim,job['job_id'],job['revision'],{'message_id':'atomic-input','text':'新要求'})
            reopened = JobStore(self.store.path,'u')
            self.assertEqual(reopened.load(job['job_id'],'user_updates')[-1]['text'],'新要求')
            self.assertEqual(reopened.load(job['job_id'],'usage:' + claim.attempt_id),'journal.jsonl')
            self.assertEqual(reopened.command('atomic')['job_id'],job['job_id'])
        finally:
            claim.close()

    async def test_respond_decision_blocks_writes_even_when_model_requests_them(self):
        job = self.original()
        note = self.ws.notes.save('总结','原始正文')
        original = note.path.read_text(encoding='utf-8')
        model = ChangedModel(action='respond',target=job['job_id'],note_id=note.note_id,
                             version=self.ws.read_note(note.note_id)['version'])
        _, _, result = await self.followup(job,'目前进度怎样？',model=model)
        self.assertEqual(note.path.read_text(encoding='utf-8'),original)
        self.assertEqual(self.store.get(job['job_id'],'s')['status'],'cancelled')
        self.assertEqual(result['status'],'incomplete')

    async def test_changed_input_guard_returns_explainable_conflict(self):
        job = self.original()
        note = self.ws.notes.save('资料','原始正文')
        version = self.ws.read_note(note.note_id)['version']
        self.store.put(job['job_id'],'guard:note:' + note.note_id,{'id':note.note_id,'version':version})
        note.path.write_text('被外部编辑器修改',encoding='utf-8')
        _, _, result = await self.followup(job,'沿原进度处理。',model=InspectModel(target=job['job_id']))
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(result['stop_reason'],'recovery_conflict')
        self.assertIn('笔记已变化',result['answer'])

    async def test_completed_child_can_be_selected_without_reexecution(self):
        from agent_core.coordination import TaskManager
        job = self.original()
        receipt = {'saved':True,'note_id':'existing-note'}
        self.store.put(job['job_id'],'manager',{'tasks':{'saved':{'task_id':'saved','request_id':'previous',
            'agent':'learning','task':'保存总结','status':'success','result':{'status':'completed','receipts':[receipt]}}},
            'keys':{job['job_id'] + ':save':'saved'},'turns':{}})
        claim = self.store.claim(job['job_id'],'s',job['revision'],'reuse')
        durable = DurableContext(claim,RunControl())
        durable.fresh_continuation = True
        manager = TaskManager(self.root/'reuse-manager')
        manager.current_stage = 'reuse-stage'
        try:
            manager.restore_durable(durable)
            with durable.bind():
                result = manager.start('learning','保存总结','save')
            self.assertTrue(result['duplicate'])
            self.assertFalse(manager.handles)
            self.assertEqual(manager.tasks['saved']['result']['receipts'],[receipt])
        finally:
            await manager.close()
            claim.close()

    async def test_multiple_candidates_can_be_selected_by_main_model(self):
        first = self.original()
        second = self.store.create('s','p','t','另一项学习任务','second-origin')
        claim = self.store.claim(second['job_id'],'s',0,'second-first')
        self.store.finish(claim,{'status':'cancelled'})
        claim.close()
        second = self.store.get(second['job_id'],'s')
        refs = [{'job_id':j['job_id'],'revision':j['revision']} for j in (first,second)]
        durable, _, result = await self.followup(first,'处理我刚才提到的另一项学习任务。',
            model=InspectModel(target=second['job_id']),candidates=refs)
        self.assertEqual(durable.job_id,second['job_id'])
        self.assertEqual(self.store.get(first['job_id'],'s')['status'],'cancelled')
        self.assertEqual(result['status'],'completed')

    async def test_source_attachment_reference_is_restored_after_selection(self):
        job = self.original()
        imported = self.ws.import_attachment('来源.txt','来源中的事实。'.encode('utf-8'))
        metadata = {k:v for k,v in imported.items() if k != 'text'}
        (self.ws.root/'attachment_map.json').write_text(json.dumps({'source-file':metadata}),encoding='utf-8')
        with self.store.connect() as db:
            db.execute('UPDATE resume_jobs SET extra=? WHERE job_id=?',
                       (json.dumps({'attachment_ids':['source-file']}),job['job_id']))
        model = InspectModel(target=job['job_id'])
        _, _, result = await self.followup(job,'沿原资料继续说明。',model=model)
        self.assertTrue(self.ws.attachments)
        self.assertIn(metadata['filename'],str([m.content for m in last_execution_input(model)]))
        self.assertEqual(result['status'],'completed')

    async def test_previous_input_interrupted_before_routing_is_still_visible(self):
        job = self.original()
        self.ws.conversation.add_user('t','交付时请补充来源说明。',message_id='previous-unfinished-input')
        model = InspectModel(target=job['job_id'])
        _, _, result = await self.followup(job,'沿原进度接着做。',model=model)
        self.assertIn('交付时请补充来源说明',str([m.content for m in last_execution_input(model)]))
        self.assertEqual(result['status'],'completed')


if __name__ == '__main__':
    unittest.main()
