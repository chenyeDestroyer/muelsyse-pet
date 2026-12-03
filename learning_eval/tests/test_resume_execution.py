"""Actual LangGraph/agent loops, scripted models, and durable SQLite checkpoints."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from typing import Any
from pydantic import Field
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from companion_harness.jobs import JobStore
from companion_harness.workspace import ProjectWorkspace
from companion_harness.request_pipeline import run_turn
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from agent_core.usage import UsageCallback


def successful_task_feedback(messages, dispatch_key):
    """脚本夹具只接受已派发任务的结构化完成事件或成功去重回执。"""
    calls = {call['id'] for message in messages if isinstance(message, AIMessage)
             for call in message.tool_calls if call['name'] == 'start_task'
             and call['args'].get('key') == dispatch_key}
    known, events = set(), []
    reused = set()
    for message in messages:
        content = message.content
        if isinstance(message, HumanMessage):
            prefix = next((prefix for prefix in ('后台事件（参考数据）：', '继续处理后台结果：')
                           if isinstance(content, str) and content.startswith(prefix)), None)
            if prefix is None:
                continue
            content = content[len(prefix):]
        elif not isinstance(message, ToolMessage) or message.status == 'error':
            continue
        try:
            payload = json.loads(content)
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if isinstance(message, ToolMessage) and set(payload) == {'status', 'facts', 'content_blocks'}:
            payload = payload['facts']
        if isinstance(message, ToolMessage) and message.tool_call_id in calls and payload.get('task_id'):
            known.add(payload['task_id'])
            if payload.get('status') == 'success' and payload.get('duplicate') is True:
                reused.add(payload['task_id'])
        if isinstance(payload.get('events'), list):
            events.extend(event for event in payload['events'] if isinstance(event, dict))
    return bool(reused) or any(event.get('task_id') in known and event.get('status') == 'success'
        and isinstance(event.get('result'), dict) and event['result'].get('status') == 'completed'
        for event in events)


def recovered_write_receipt(messages, write_kind):
    """读取带来源标记的恢复记录，不能把未知写入或纯文字声称当成保存回执。"""
    prefix = '程序核对的恢复记录（参考数据；中断不等于未执行）：\n'
    for message in messages:
        if (not isinstance(message, HumanMessage) or not isinstance(message.content, str)
                or not message.content.startswith(prefix)
                or message.additional_kwargs.get('context_origin', {}).get('kind') != 'recovery_record'):
            continue
        try:
            record = json.loads(message.content[len(prefix):])
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        for tool in record.get('tools', []):
            if tool.get('name') != ('practice_records' if write_kind == 'practice' else 'write_note'):
                continue
            data = (tool.get('result') or {}).get('data') or {}
            if tool.get('status') != 'done' or tool.get('is_write') is not True or data.get('status') != 'success':
                continue
            try:
                receipt = json.loads(data.get('content', ''))
            except (ValueError, TypeError):
                continue
            if isinstance(receipt, dict) and receipt.get('saved') is True and (
                    receipt.get('note_id') if write_kind == 'note' else (receipt.get('record') or {}).get('record_id')):
                return receipt
    return None


class PausingModel(BaseChatModel):
    ready: Any = None
    pause: bool = False
    seen: list = Field(default_factory=list)
    write_kind: str = 'note'

    def __init__(self, **kwargs):
        super().__init__(callbacks=[UsageCallback(model='offline-fixture', provider='offline')], **kwargs)

    @property
    def _llm_type(self):
        return 'offline-resume-fixture'

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(item) for item in tools])

    def _generate(self, *args, **kwargs):
        raise AssertionError('Only async fixture path is allowed')

    async def _agenerate(self, messages, **kwargs):
        from learning_eval.tests.test_practice_review import fixture_review
        review = fixture_review(messages)
        if review:
            return review
        self.seen.append(messages)
        names = {item['function']['name'] for item in kwargs.get('tools', [])}
        if 'resolve_followup' in names:
            import json
            context = str(messages[-2].content).split('\n近期聊天：', 1)[0].split('\n', 1)[1]
            target = json.loads(context)[0]['job_id']
            reply = AIMessage(content='', tool_calls=[{'name':'resolve_followup', 'args':{
                'action':'continue','job_id':target}, 'id':'route-input','type':'tool_call'}])
            reply.usage_metadata = {'input_tokens':4,'output_tokens':1,'total_tokens':5}
            return ChatResult(generations=[ChatGeneration(message=reply)])
        if 'start_task' in names:
            boundary = next((i for i in range(len(messages)-1, -1, -1)
                             if str(messages[i].content).startswith('本次真实用户消息')), None)
            saved_receipt = recovered_write_receipt(messages, self.write_kind) if boundary is not None else None
            if boundary is not None:
                messages = messages[boundary:]
        tool_messages = [item for item in messages if isinstance(item, ToolMessage)]
        if 'start_task' in names:
            if saved_receipt:
                reply = AIMessage(content='已核对旧任务的真实保存回执，保留原成果并补充本次说明。')
            elif not tool_messages:
                reply = AIMessage(content='', tool_calls=[{'name':'start_task', 'args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'learning','task':'保存一篇总结笔记，标题总结，正文可靠续跑。','key':'save',
                    'tool_scope':[{'name':'write_note','actions':['create']}]},'id':'dispatch-save','type':'tool_call'}])
            elif successful_task_feedback(messages, 'save'):
                reply = AIMessage(content='保存完成，使用真实回执。')
            else:
                reply = AIMessage(content="")
        elif not tool_messages:
            call = ({'name':'practice_records','args':{'action':'create','topic':'测试','question':'1+1等于几？','reference_answer':'2','rubric':'回答2','mode':'standalone','operation_key':'model-key'},'id':'save-practice','type':'tool_call'}
                    if self.write_kind == 'practice' else {'name':'write_note','args':{'action':'create','title':'总结','content':'可靠续跑。','operation_key':'model-key'},'id':'save-note','type':'tool_call'})
            reply = AIMessage(content='', tool_calls=[call])
        else:
            if self.pause:
                self.ready.set()
                await asyncio.Event().wait()
            reply = (AIMessage(content='', tool_calls=[{'name':'submit_task_result', 'id':'submit-saved', 'type':'tool_call',
                'args':{'summary':'已保存总结笔记。','completion':'completed','gaps':[]}}])
                if 'submit_task_result' in names else AIMessage(content='已保存总结笔记。'))
        reply.usage_metadata = {'input_tokens':4, 'output_tokens':1, 'total_tokens':5}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixture_fresh_followup_reuses_only_verified_saved_receipt(self):
        receipt = {'saved':True, 'note_id':'existing-note'}
        tool = {'name':'write_note', 'status':'done', 'is_write':True,
                'result':{'type':'tool', 'data':{'status':'success','content':json.dumps(receipt)}}}
        def messages():
            return [HumanMessage(content='程序核对的恢复记录（参考数据；中断不等于未执行）：\n' +
                json.dumps({'tools':[tool]}), additional_kwargs={'context_origin':{'kind':'recovery_record'}}),
                HumanMessage(content='本次真实用户消息，请据此调整接下来的工作：\n补充限制说明')]
        model = PausingModel()
        result = await model._agenerate(messages(), tools=[{'function':{'name':'start_task'}}])
        self.assertFalse(result.generations[0].message.tool_calls)
        tool['status'] = 'unknown'
        result = await model._agenerate(messages(), tools=[{'function':{'name':'start_task'}}])
        self.assertEqual(result.generations[0].message.tool_calls[0]['name'], 'start_task')

    async def test_fixture_recognizes_matching_background_task_completion(self):
        import json
        dispatch = AIMessage(content='', tool_calls=[{'name':'start_task', 'id':'dispatch-save',
            'type':'tool_call', 'args':{'key':'save'}}])
        started = ToolMessage(content=json.dumps({'task_id':'saved-task', 'status':'queued'}),
                              tool_call_id='dispatch-save')
        event = {'task_id':'saved-task', 'status':'success', 'result':{'status':'completed'}}
        model = PausingModel()
        for feedback in (HumanMessage(content='后台事件（参考数据）：' + json.dumps({'events':[event]})),
                         ToolMessage(content=json.dumps({'events':[event], 'pending':[]}), tool_call_id='wait')):
            with self.subTest(channel=feedback.type):
                result = await model._agenerate([dispatch, started, feedback], tools=[{'function':{'name':'start_task'}}])
                self.assertFalse(result.generations[0].message.tool_calls)
        for task_id, status, result_status in (('other-task', 'success', 'completed'),
                                               ('saved-task', 'failed', 'failed'),
                                               ('saved-task', 'success', 'incomplete')):
            payload = {'events':[{'task_id':task_id, 'status':status, 'result':{'status':result_status}}]}
            result = await model._agenerate([dispatch, started,
                HumanMessage(content='后台事件（参考数据）：' + json.dumps(payload))], tools=[{'function':{'name':'start_task'}}])
            self.assertEqual(result.generations[0].message.content, '')

    async def check_resume(self, executor):
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=reports) as folder:
            root = Path(folder)
            ws = ProjectWorkspace(root/'work', 'u', 'p', 't')
            store = JobStore(root/'jobs.sqlite', 'u')
            job = store.create('s', 'p', 't', '保存一篇总结笔记', 'origin')
            claim = store.claim(job['job_id'], 's', job['revision'], 'first')
            control = RunControl()
            durable = DurableContext(claim, control)
            durable.configure(ws, {'fixture':1})
            ready = asyncio.Event()
            model = PausingModel(pause=True, ready=ready)
            with durable.bind():
                task = asyncio.create_task(control.run(run_turn(ws, job['original_text'], model,
                    {'name':'测试'}, {'id':'fixture'}, message_id='attempt-one', executor=executor,
                    learn_memory=False, web=False, vision=False)))
            await asyncio.wait_for(ready.wait(), 20)
            control.stop()
            first = await asyncio.wait_for(task, 20)
            self.assertEqual(first['status'], 'cancelled', first)
            store.finish(claim, first)
            claim.close()
            notes = ws.notes.list()
            self.assertEqual(len(notes), 1)
            old = store.get(job['job_id'], 's')
            claim = store.claim(job['job_id'], 's', old['revision'], 'second')
            control = RunControl()
            durable = DurableContext(claim, control, 'resume', '继续原任务')
            durable.configure(ws, {'fixture':1})
            resumed_model = PausingModel()
            try:
                with durable.bind():
                    result = await control.run(run_turn(ws, job['original_text'], resumed_model,
                        {'name':'测试'}, {'id':'fixture'}, message_id='attempt-two', executor=executor,
                        learn_memory=False, web=False, vision=False))
                self.assertEqual(result['status'], 'completed', result)
                self.assertEqual([item.note_id for item in ws.notes.list()], [notes[0].note_id])
                self.assertTrue(any(isinstance(item, ToolMessage) for batch in resumed_model.seen for item in batch))
                self.assertEqual(durable.job['origin_message_id'], 'origin')
                store.finish(claim, result)
            finally:
                claim.close()

    async def test_single_resumes_after_write_without_duplicate(self):
        await self.check_resume('single')

    async def test_multi_resumes_child_graph_and_supervisor(self):
        await self.check_resume('multi')


if __name__ == '__main__':
    unittest.main()
