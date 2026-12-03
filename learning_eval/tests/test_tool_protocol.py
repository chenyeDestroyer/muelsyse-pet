"""主循环故障注入：真实协议与业务副作用检查，模型回复是可重复的脚本。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from typing import Any

import httpx
from pydantic import Field
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI

from agent_core.coordination import TaskManager, _run_supervisor as run_supervisor, manager_tools
from agent_core.usage import CURRENT_USAGE, UsageLedger, UsageCallback


from agent_core.tool_contracts import tool


@tool
def protocol_probe() -> dict:
    """Return a successful receipt for the offline protocol fixture."""
    return {'ok': True}


async def _run_supervisor(*args, **kwargs):
    with patch('agent_core.coordination.manager_tools', lambda manager: [*manager_tools(manager), protocol_probe]):
        return await run_supervisor(*args, **kwargs)


def invalid(content='', valid=()):
    return AIMessage(content=content, tool_calls=list(valid), invalid_tool_calls=[{
        'name': 'start_task', 'args': '{"agent": broken-json',
        'id': 'broken', 'error': 'fixture parse failure', 'type': 'invalid_tool_call'}])


def call(name='protocol_probe', args=None, identifier='check'):
    return {'name': name, 'args': args or {}, 'id': identifier, 'type': 'tool_call'}


class ScriptedModel(BaseChatModel):
    replies: list[Any] = Field(default_factory=list)
    seen: list[Any] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return 'tool-protocol-fixture'

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, *args, **kwargs):
        raise AssertionError('async only')

    async def _agenerate(self, messages, **kwargs):
        self.seen.append(list(messages))
        if len(self.seen) > len(self.replies):
            raise AssertionError('unexpected extra model call')
        reply = self.replies[len(self.seen) - 1].model_copy(deep=True)
        reply.usage_metadata = {'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class ToolRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_mixed_batch_repair_executes_only_corrected_task_once_and_keeps_public_text(self):
        start = call('start_task', {'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent': 'learning', 'task': '保存一份笔记', 'key': 'save'}, 'save')
        broken = invalid('我先整理内容。', [start])
        # Emulate the raw provider representation too: both forms must be removed.
        broken.additional_kwargs['tool_calls'] = [{'id': 'broken', 'function': {
            'name': 'start_task', 'arguments': '{"agent": broken-json'}}]
        model = ScriptedModel(replies=[broken, AIMessage(content='', tool_calls=[start]),
            AIMessage(content='', tool_calls=[call()]), AIMessage(content='已保存。')],
            callbacks=[UsageCallback()])
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        events, writes = [], []
        try:
            with TemporaryDirectory() as folder:
                manager = TaskManager(Path(folder), on_event=events.append)

                async def runner(agent, task, task_id):
                    # The valid call in the rejected batch must not have executed.
                    self.assertGreaterEqual(len(model.seen), 2)
                    writes.append(task_id)
                    Path(folder, 'note.md').write_text('正文', encoding='utf-8')
                    return {'status': 'completed', 'receipts': [{'saved': True}], 'write_errors': []}

                manager.runner = runner
                result = await _run_supervisor(model, manager, '保存一份笔记')
                self.assertEqual(result['status'], 'completed', result)
                self.assertEqual(len(writes), 1)
                self.assertEqual(Path(folder, 'note.md').read_text(encoding='utf-8'), '正文')
                self.assertTrue(any(e['event'] == 'tool_call_repair_requested' for e in events))
                self.assertEqual(''.join(e.get('text', '') for e in events
                    if e['event'] == 'response_delta'), '我先整理内容。\n\n已保存。')
            second = model.seen[1]
            self.assertNotIn('broken-json', json.dumps(messages_to_dict(second), ensure_ascii=False))
            self.assertFalse(any(m.tool_calls or m.invalid_tool_calls for m in second if isinstance(m, AIMessage)))
            self.assertFalse(any(isinstance(m, ToolMessage) for m in second))
            self.assertIn('本批', second[-1].content)
            self.assertEqual(ledger.snapshot()['calls'], 4)
            self.assertEqual(ledger.snapshot()['total_tokens'], 48)
        finally:
            CURRENT_USAGE.reset(token)

    async def test_repeated_invalid_calls_stop_after_one_repair_without_dispatch(self):
        model = ScriptedModel(replies=[invalid(), invalid(), AIMessage(content='不应执行')])
        with TemporaryDirectory() as folder:
            manager = TaskManager(Path(folder))
            result = await _run_supervisor(model, manager, '保存笔记')
            self.assertEqual(result['stop_reason'], 'tool_call_format_error', result)
            self.assertEqual(result['status'], 'incomplete')
            self.assertEqual(len(model.seen), 2)
            self.assertFalse(manager.tasks)

    async def test_plain_success_claim_cannot_clear_unrepaired_call(self):
        model = ScriptedModel(replies=[invalid(), AIMessage(content='已经全部保存了。')])
        with TemporaryDirectory() as folder:
            manager = TaskManager(Path(folder))
            result = await _run_supervisor(model, manager, '保存笔记')
            self.assertEqual(result['status'], 'incomplete', result)
            self.assertEqual(result['stop_reason'], 'tool_call_format_error')
            self.assertFalse(manager.tasks)

    async def test_duplicate_call_ids_reject_entire_batch_then_allow_correction(self):
        model = ScriptedModel(replies=[AIMessage(content='', tool_calls=[call(), call()]),
            AIMessage(content='', tool_calls=[call(identifier='fixed')]), AIMessage(content='完成')])
        with TemporaryDirectory() as folder:
            result = await _run_supervisor(model, TaskManager(Path(folder)), '查看状态')
            self.assertEqual(result['status'], 'completed', result)
            self.assertFalse(any(isinstance(m, ToolMessage) for m in model.seen[1]))

    async def test_missing_required_field_still_uses_existing_dispatch_feedback(self):
        model = ScriptedModel(replies=[AIMessage(content='', tool_calls=[call('start_task',
            {'agent': 'learning', 'task': '保存笔记'}, 'missing-key')]), AIMessage(content='不能保存。')])
        events = []
        with TemporaryDirectory() as folder:
            manager = TaskManager(Path(folder), on_event=events.append)
            result = await _run_supervisor(model, manager, '保存笔记')
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(any(e['event'] == 'dispatch_rejected' for e in events))
        self.assertFalse(manager.tasks)
        self.assertFalse(any(e['event'] == 'tool_call_repair_requested' for e in events))
        self.assertTrue(any(isinstance(m, ToolMessage) for m in model.seen[1]))

    async def test_repair_consumes_existing_decision_budget(self):
        model = ScriptedModel(replies=[invalid(), AIMessage(content='不应生成')])
        with TemporaryDirectory() as folder:
            result = await _run_supervisor(model, TaskManager(Path(folder)), '保存笔记', max_decisions=1)
        self.assertEqual(len(model.seen), 1)
        self.assertEqual(result['stop_reason'], 'decision_limit')

    async def test_completed_write_is_not_repeated_when_model_reuses_task_key_after_repair(self):
        start = call('start_task', {'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent': 'learning', 'task': '保存笔记', 'key': 'save'}, 'save')
        model = ScriptedModel(replies=[AIMessage(content='', tool_calls=[start]),
            AIMessage(content='', tool_calls=[call(identifier='first-wait')]), invalid(),
            AIMessage(content='', tool_calls=[{**start, 'id': 'corrected-save'}]),
            AIMessage(content='', tool_calls=[call(identifier='second-wait')]), AIMessage(content='完成')])
        writes = []
        with TemporaryDirectory() as folder:
            manager = TaskManager(Path(folder))
            async def runner(agent, task, task_id):
                writes.append(task_id)
                return {'status': 'completed', 'receipts': [{'saved': True}], 'write_errors': []}
            manager.runner = runner
            result = await _run_supervisor(model, manager, '保存笔记')
            self.assertEqual(result['status'], 'completed', result)
            self.assertEqual(len(writes), 1)
            self.assertEqual(len(manager.tasks), 1)

    async def test_missing_ids_are_repaired_before_any_dispatch(self):
        for calls in ([call(identifier=None)],):
            with self.subTest(calls=len(calls)), TemporaryDirectory() as folder:
                events = []
                model = ScriptedModel(replies=[AIMessage(content='', tool_calls=calls),
                    AIMessage(content='', tool_calls=[call(identifier='fixed')]), AIMessage(content='完成')])
                result = await _run_supervisor(model, TaskManager(Path(folder), on_event=events.append), '查看状态')
                self.assertEqual(result['status'], 'completed', result)
                self.assertTrue(any(e['event'] == 'tool_call_repair_requested' for e in events))
                self.assertFalse(any(isinstance(m, ToolMessage) for m in model.seen[1]))

    async def test_sqlite_resume_keeps_repair_limit_and_sanitized_history(self):
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        for corrected in (True, False):
            with self.subTest(corrected=corrected), TemporaryDirectory() as folder:
                root = Path(folder)
                store = JobStore(root / 'jobs.sqlite', 'u')
                job = store.create('s', 'p', 't', '查看状态', 'origin')
                claim = store.claim(job['job_id'], 's', job['revision'], 'first')
                control = RunControl()
                durable = DurableContext(claim, control)
                first = ScriptedModel(replies=[invalid()])
                def stop_after_repair(event):
                    if event['event'] == 'tool_call_repair_requested':
                        control.stop()
                try:
                    with durable.bind():
                        result = await _run_supervisor(first, TaskManager(root / 'tasks', on_event=stop_after_repair), '查看状态')
                    self.assertEqual(result['status'], 'cancelled')
                    saved = durable.load('supervisor')
                    self.assertEqual(saved.get('tool_format_repairs'), 1)
                    self.assertTrue(saved.get('tool_format_pending'))
                    self.assertNotIn('broken-json', json.dumps(saved, ensure_ascii=False))
                    store.finish(claim, result)
                finally:
                    claim.close()
                old = store.get(job['job_id'], 's')
                claim = store.claim(job['job_id'], 's', old['revision'], 'resume')
                durable = DurableContext(claim, RunControl(), 'resume')
                replies = ([AIMessage(content='', tool_calls=[call()]), AIMessage(content='完成')]
                           if corrected else [invalid()])
                resumed = ScriptedModel(replies=replies)
                try:
                    with durable.bind():
                        result = await _run_supervisor(resumed, TaskManager(root / 'tasks'), '查看状态')
                    self.assertEqual(result['status'], 'completed' if corrected else 'incomplete', result)
                    if not corrected:
                        self.assertEqual(len(resumed.seen), 1)
                        self.assertEqual(result['stop_reason'], 'tool_call_format_error')
                    store.finish(claim, result)
                finally:
                    claim.close()


class ScopedProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_and_worker_only_execute_repaired_batch(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        from learning_eval.tests.test_resume_execution import PausingModel

        class Reader(PausingModel):
            note_id: str
            correct: bool

            async def _agenerate(self, messages, **kwargs):
                names = {s['function']['name'] for s in kwargs.get('tools', [])}
                observed = [m for m in messages if isinstance(m, ToolMessage)]
                reply = AIMessage(content='查询已结束。')
                if 'start_task' in names and not observed:
                    reply = AIMessage(content='', tool_calls=[call('start_task', {
                        'agent':'research','task':'核对笔记','key':'read','expected_output':'笔记里的实验号',
                        'tool_scope':[{'name':'read_note','actions':[]}]}, 'delegate')])
                elif 'read_note' in names and not observed:
                    saw_feedback = any('程序工具协议反馈' in str(m.content) for m in messages)
                    read = call('read_note', {'note_id':self.note_id}, 'corrected' if saw_feedback else 'premature')
                    reply = AIMessage(content='', tool_calls=[read]) if saw_feedback and self.correct else invalid(valid=[read])
                elif 'submit_task_result' in names:
                    reply = AIMessage(content='', tool_calls=[call('submit_task_result',{
                        'summary':'实验号 AB19。','completion':'completed','gaps':[]}, 'report')])
                reply.usage_metadata={'input_tokens':4,'output_tokens':1,'total_tokens':5}
                return ChatResult(generations=[ChatGeneration(message=reply)])

        for mode in ('single', 'multi'):
            for correct in (True, False):
                with self.subTest(mode=mode, correct=correct), TemporaryDirectory() as tmp:
                    ws=ProjectWorkspace(Path(tmp),'u','p','t')
                    note=ws.notes.save('实验卡','实验号 AB19。')
                    result=await run_turn(ws,'请读取实验卡中的编号',Reader(note_id=note.note_id,correct=correct),
                        {'name':'测试'},{'id':'protocol'},executor=mode,
                        learn_memory=False,web=False,vision=False)
                    events=result['events']
                    reads=[e.get('tool_call_id') for e in events if e['event']=='tool_started' and e.get('tool')=='read_note']
                    self.assertEqual(reads, ['corrected'] if correct else [])
                    self.assertEqual(sum(e['event']=='tool_call_repair_requested' for e in events), 1)
                    self.assertEqual(sum(e['event']=='tool_call_repair_exhausted' for e in events), 0 if correct else 1)
                    self.assertEqual(result['status'], 'completed' if correct else 'incomplete')


class StrictBindingTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_setting_roundtrip_and_invalid_selection_rejected(self):
        from settings_store import SettingsStore, load_settings_environment
        with TemporaryDirectory() as folder, patch.dict('os.environ'):
            store = SettingsStore(folder)
            store.save({'values': {'PET_SUPERVISOR_STRICT_TOOLS': 'on'}})
            field = next(f for f in store.public()['fields'] if f['key'] == 'PET_SUPERVISOR_STRICT_TOOLS')
            self.assertEqual(field['value'], 'on')
            self.assertTrue(field['restart'])
            load_settings_environment(folder)
            import os
            self.assertEqual(os.environ['PET_SUPERVISOR_STRICT_TOOLS'], 'on')
            with self.assertRaises(ValueError):
                store.save({'values': {'PET_SUPERVISOR_STRICT_TOOLS': 'guess'}})

    async def test_unsupported_strict_is_not_silently_retried_without_constraints(self):
        requests = []
        async def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(400, json={'error': {'message': 'strict unsupported fixture',
                'type': 'invalid_request_error'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            model = ChatOpenAI(model='fixture', api_key='fixture', base_url='https://fixture.invalid/v1',
                http_async_client=client, max_retries=0)
            with TemporaryDirectory() as folder, patch.dict('os.environ', {'PET_SUPERVISOR_STRICT_TOOLS': 'on'}):
                result = await _run_supervisor(model, TaskManager(Path(folder)), '你好')
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual(len(requests), 1)
        self.assertTrue(all(t['function']['strict'] for t in requests[0]['tools']))

    async def test_actual_sdk_serializes_repair_without_orphan_tool_calls(self):
        requests = []
        async def handle(request):
            body = json.loads(request.content)
            index = len(requests)
            requests.append(body)
            if index == 0:
                delta = {'tool_calls': [{'index': 0, 'id': 'broken', 'type': 'function',
                    'function': {'name': 'start_task', 'arguments': '{]'}}]}
            elif index == 1:
                self.assertNotIn('tool_calls', body['messages'][-1])
                self.assertNotIn('broken', json.dumps(body['messages']))
                delta = {'tool_calls': [{'index': 0, 'id': 'fixed', 'type': 'function',
                    'function': {'name': 'protocol_probe', 'arguments': '{}'}}]}
            else:
                delta = {'content': '完成。'}
            packet = {'id': 'x', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'fixture',
                'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                content='data: ' + json.dumps(packet) + '\n\ndata: [DONE]\n\n')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            model = ChatOpenAI(model='fixture', api_key='fixture', base_url='https://fixture.invalid/v1',
                http_async_client=client, max_retries=0)
            with TemporaryDirectory() as folder:
                result = await _run_supervisor(model, TaskManager(Path(folder)), '查看状态')
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(len(requests), 3)

    async def test_real_sdk_request_has_strict_schemas_and_normal_text_still_streams(self):
        requests = []

        async def handle(request):
            requests.append(json.loads(request.content))
            packet = {'id': 'x', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'fixture',
                'choices': [{'index': 0, 'delta': {'content': '普通回复。'}, 'finish_reason': None}]}
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                content='data: ' + json.dumps(packet) + '\n\ndata: [DONE]\n\n')

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            model = ChatOpenAI(model='fixture', api_key='fixture', base_url='https://fixture.invalid/v1',
                http_async_client=client, max_retries=0)
            with TemporaryDirectory() as folder, patch.dict('os.environ', {'PET_SUPERVISOR_STRICT_TOOLS': 'on'}):
                result = await _run_supervisor(model, TaskManager(Path(folder)), '你好')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['answer'], '普通回复。')
        for tool in requests[0]['tools']:
            function = tool['function']
            self.assertIs(function.get('strict'), True)
            schema = function['parameters']
            self.assertIs(schema['additionalProperties'], False)
            self.assertEqual(set(schema.get('required', [])), set(schema.get('properties', {})))
        self.assertNotEqual(requests[0].get('tool_choice'), 'required')
        self.assertNotIn('response_format', requests[0])

    async def test_strict_auto_only_recognizes_known_endpoints_and_off_omits_flag(self):
        from agent_core.tool_protocol import bind_supervisor_tools
        cases = [('https://api.openai.com/v1', 'auto', True),
                 ('https://api.deepseek.com/beta', 'auto', True),
                 ('https://api.deepseek.com/v1', 'auto', None),
                 ('https://api.openai.com.proxy.invalid/v1', 'auto', None),
                 ('https://fixture.invalid/v1', 'auto', None),
                 ('https://api.openai.com/v1', 'off', None)]
        with TemporaryDirectory() as folder:
            tools = manager_tools(TaskManager(Path(folder)))
            for address, mode, expected in cases:
                with self.subTest(address=address, mode=mode), patch.dict('os.environ', {'PET_SUPERVISOR_STRICT_TOOLS': mode}):
                    model = ChatOpenAI(model='fixture', api_key='fixture', base_url=address)
                    bound = bind_supervisor_tools(model, tools)
                    self.assertIs(bound.kwargs['tools'][0]['function'].get('strict'), expected)


if __name__ == '__main__':
    unittest.main()
