"""调度限制与排队超时的隔离验证；不调用服务商。"""
import asyncio
import json
import random
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_read_model_timeout_keeps_task_identity_and_single_tool_effect(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        from langchain_core.messages import AIMessage, ToolMessage, messages_to_dict
        from langchain_core.outputs import ChatGeneration, ChatResult
        from learning_eval.tests.test_resume_execution import PausingModel
        from learning_eval.trajectory_metrics import trace_metrics
        from openai import APITimeoutError
        import httpx

        class TimedReader(PausingModel):
            note_id: str = ''
            async def _agenerate(self, messages, **kwargs):
                tools = [tool['function']['name'] for tool in kwargs.get('tools', [])]
                returned = [msg for msg in messages if isinstance(msg, ToolMessage)]
                call = None
                if 'start_task' in tools:
                    if not returned:
                        call = ('start_task', {'agent':'research','key':'read','task':'读取温度计观测笔记',
                            'expected_output':'返回实际温度', 'tool_scope':[{'name':'read_note'}]})
                else:
                    self.seen.append((messages_to_dict(messages), tools))
                    if len(self.seen) == 1:
                        raise APITimeoutError(request=httpx.Request('POST','https://fixture.invalid'))
                    if not returned:
                        call = ('read_note', {'note_id':self.note_id})
                    else:
                        assert '17°C' in str(returned[-1].content)
                        call = ('submit_task_result', {'summary':'温度为17°C','completion':'completed','gaps':[]})
                reply = AIMessage(content='' if call else '温度为17°C', tool_calls=[
                    {'name':call[0], 'args':call[1], 'id':call[0]+str(len(messages))}] if call else [])
                reply.usage_metadata = {'input_tokens':4,'output_tokens':1,'total_tokens':5}
                return ChatResult(generations=[ChatGeneration(message=reply)])

        with TemporaryDirectory() as root:
            ws = ProjectWorkspace(Path(root),'u','weather','t')
            model = TimedReader(note_id=ws.notes.save('温度计','上午实测17°C。').note_id)
            result = await run_turn(ws,'读取温度计笔记并告诉我观测值。',model,{'name':'测试'},{'id':'fixture'},
                                    web=False,vision=False,learn_memory=False)
        self.assertEqual(result['status'], 'completed', result['errors'])
        self.assertEqual(len(model.seen),3)
        self.assertEqual(model.seen[0],model.seen[1])
        events=result['events']
        tasks=[e['task_id'] for e in events if e.get('event')=='task_started']
        self.assertEqual(len(tasks),1)
        self.assertEqual([e['task_id'] for e in events if e.get('event')=='model_inference_retry'],tasks)
        self.assertEqual([e['tool'] for e in events if e.get('event')=='tool_started' and e['tool']=='read_note'],['read_note'])
        self.assertEqual(trace_metrics(events)['model_inference_retries'],1)
        self.assertEqual(trace_metrics(events)['repeated_calls'],0)
        usage=[row for row in result['usage']['details'] if row['task_id']==tasks[0]]
        self.assertEqual([row['status'] for row in usage],['failed','completed','completed'])
        self.assertEqual(len({row['call_id'] for row in usage}),3)
        self.assertFalse(usage[0]['usage_complete'])

    async def test_initial_read_model_retry_stops_on_second_timeout_and_respects_boundaries(self):
        from types import SimpleNamespace
        from langchain.agents.middleware.types import ModelRequest
        from langchain_core.messages import HumanMessage
        from learning_eval.tests.test_resume_execution import PausingModel
        from agent_core.agents import ScopedTools

        for name, grant, step, error, attempts in (
                ('read twice','read_note',0,TimeoutError,2), ('later decision','read_note',1,TimeoutError,1),
                ('write grant','write_note',0,TimeoutError,1), ('unknown grant',None,0,TimeoutError,1),
                ('bad request','read_note',0,ValueError,1), ('cancelled','read_note',0,asyncio.CancelledError,1)):
            with self.subTest(name=name):
                manager=SimpleNamespace(tasks={'child':{'agent':'research','tool_scope':[{'name':grant}] if grant else []}},
                                        log=lambda *args,**kwargs:None)
                scope=ScopedTools([],manager,'child')
                scope.model_step=step
                calls=[]
                async def handler(prepared):
                    calls.append(prepared)
                    raise error()
                request=ModelRequest(model=PausingModel(),messages=[HumanMessage(content='读观测值')])
                with self.assertRaises(error):
                    await scope.awrap_model_call(request,handler)
                self.assertEqual(len(calls),attempts)

    async def test_restored_tasks_do_not_consume_new_task_allowance(self):
        from agent_core.coordination import TaskManager
        from types import SimpleNamespace
        with TemporaryDirectory() as root:
            manager = TaskManager(Path(root), max_tasks=1)
            saved = {'tasks': {'old': {'task_id': 'old', 'request_id': 'previous-request',
                'agent': 'research', 'task': '旧任务', 'status': 'success', 'result': {'status': 'completed'}}},
                'keys': {}, 'turns': {}}
            durable = SimpleNamespace(fresh_continuation=False, load=lambda key, default: saved,
                                      save=lambda *args: None)
            manager.restore_durable(durable)
            self.assertEqual(manager.tasks['old']['created_request_id'], 'previous-request')
            manager.runner = lambda *args: asyncio.sleep(0, result={'status': 'completed'})
            manager.start('learning', '新任务', 'new')
            with self.assertRaises(ValueError):
                manager.start('practice', '超过本轮额度的新任务', 'too-many')
            await asyncio.gather(*manager.handles.values())
            await manager.close()

    async def test_distinct_tool_results_continue_past_previous_default(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        from learning_eval.tests.test_resume_execution import PausingModel, successful_task_feedback
        from langchain_core.messages import AIMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        class LongChild(PausingModel):
            child_steps: int = 0
            async def _agenerate(self, messages, **kwargs):
                if any(t['function']['name'] == 'start_task' for t in kwargs.get('tools', [])):
                    if not any(isinstance(m,ToolMessage) for m in messages):
                        reply=AIMessage(content='',tool_calls=[{'name':'start_task','id':'read-child',
                            'args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'research','task':'多步只读核对笔记','key':'read',
                                    'tool_scope':[{'name':'search_notes','actions':[]}]}}])
                        reply.usage_metadata={'input_tokens':4,'output_tokens':1,'total_tokens':5}
                        return ChatResult(generations=[ChatGeneration(message=reply)])
                    reply=(AIMessage(content='多步核对完成。') if successful_task_feedback(messages,'read')
                           else AIMessage(content=''))
                    reply.usage_metadata={'input_tokens':4,'output_tokens':1,'total_tokens':5}
                    return ChatResult(generations=[ChatGeneration(message=reply)])
                self.child_steps += 1
                self.seen.append(self.child_steps)
                reply = (AIMessage(content='', tool_calls=[{'name': 'search_notes',
                    'id': 'read-' + str(self.child_steps), 'args': {'query':'核对项目'+str(self.child_steps)}}]) if self.child_steps <= 26
                    else AIMessage(content='',tool_calls=[{'name':'submit_task_result','id':'report',
                        'args':{'summary':'多步只读核对完成，没有写入。','completion':'completed','gaps':[]}}]))
                reply.usage_metadata = {'input_tokens': 4, 'output_tokens': 1, 'total_tokens': 5}
                return ChatResult(generations=[ChatGeneration(message=reply)])
        with TemporaryDirectory() as root:
            ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
            model = LongChild()
            result = await run_turn(ws, '只读核对笔记，不要保存。', model, {'name': '测试'}, {'id': 'fixture'},
                learn_memory=False,
                web=False, vision=False)
            self.assertEqual(model.seen, list(range(1, 28)))
            self.assertEqual(result['status'], 'completed', result)
            self.assertEqual(ws.notes.list(), [])

    async def test_child_limit_preserves_a_write_that_already_succeeded(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        from learning_eval.tests.test_resume_execution import PausingModel
        with TemporaryDirectory() as root:
            ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
            result = await run_turn(ws, '保存一篇总结笔记。', PausingModel(), {'name': '测试'}, {'id': 'fixture'},
                message_id='save', specialist_max_decisions=1, max_decisions=4,
                learn_memory=False, web=False, vision=False)
            self.assertEqual(len(ws.notes.list()), 1)
            self.assertEqual(result['status'], 'incomplete')
            events = [e for e in result['events'] if e['event'] == 'task_completed']
            self.assertTrue(any(r.get('saved') for e in events for r in e['result']['receipts']))
            self.assertTrue(any(err['code'] == 'decision_limit' for e in events for err in e['result']['errors']))

    async def test_queue_wait_does_not_consume_execution_timeout(self):
        from agent_core.coordination import TaskManager
        with TemporaryDirectory() as root:
            events = []
            manager = TaskManager(Path(root), concurrency=1, timeout=.2, on_event=events.append)
            async def runner(*args):
                await asyncio.sleep(.13)
                return {'status': 'completed', 'summary': '完成'}
            manager.runner = runner
            manager.start('research', '任务一', 'a')
            manager.start('learning', '任务二', 'b')
            await asyncio.gather(*manager.handles.values())
            await manager.close()
            self.assertEqual([t['status'] for t in manager.tasks.values()], ['success', 'success'])
            running = [e for e in events if e['event'] == 'task_running']
            self.assertGreater(running[1]['queue_wait_ms'], 80)
            self.assertTrue(all('execution_ms' in e for e in events if e['event'] == 'task_completed'))

    async def test_real_entry_uses_settings_and_explicit_experiment_override(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        from learning_eval.context_probe import ProbeModel
        for override, expected in (({}, 3), ({'concurrency': 1, 'max_decisions': 5}, 1)):
            with TemporaryDirectory() as root, patch.dict('os.environ', {
                    'PET_AGENT_CONCURRENCY': '3', 'PET_AGENT_MAX_TASKS': '18',
                    'PET_AGENT_MAX_DECISIONS': '32', 'PET_SPECIALIST_MAX_DECISIONS': '20'}):
                ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
                result = await run_turn(ws, '根据self复习偏好给建议，不要保存。', ProbeModel(),
                    {'name': '测试'}, {'id': 'fixture'}, learn_memory=False,
                    web=False, vision=False, **override)
                config = next(e for e in result['events'] if e['event'] == 'execution_config')
                self.assertEqual(config['concurrency'], expected)
                self.assertIsNone(config['max_tasks'])
                self.assertIsNone(config['specialist_max_decisions'])
                self.assertEqual(config['max_decisions'], override.get('max_decisions'))


class TransmissionTests(unittest.IsolatedAsyncioTestCase):
    def test_sparse_spreadsheet_reads_last_physical_cell(self):
        from io import BytesIO
        from openpyxl import Workbook
        from companion_harness.documents import extract_document
        book = Workbook()
        book.active['A1'] = '开始'
        book.active['XFD1048576'] = '=1+2'
        raw = BytesIO()
        book.save(raw)
        book.close()
        result = extract_document('远端单元格.xlsx', raw.getvalue())
        self.assertIn('XFD1048576: =1+2', result['text'])
        self.assertLess(len(result['text']), 200)
        self.assertFalse(result['truncated'])

    def test_note_catalog_can_read_through_last_page(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.tools import build_tools
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'u', 'p', 't')
            identifiers = {ws.notes.save(f'主题{i}', '正文').note_id for i in range(23)}
            listing = next(t for t in build_tools(ws)['research'] if t.name == 'list_notes')
            first = listing.invoke({})
            self.assertTrue(first['has_more'])
            second = listing.invoke({'offset': first['next_offset']})
            self.assertFalse(second['has_more'])
            self.assertIsNone(second['next_offset'])
            self.assertEqual(identifiers, {n['id'] for n in first['notes'] + second['notes']})

    def test_keyword_result_keeps_the_matching_tail(self):
        from note_retrieval import KeywordRetriever
        from notes_repository import NotesRepository
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            notes=NotesRepository(Path(folder))
            note=notes.save('振动实验', '长篇观测。'*1900+'检索尾标')
            hits=KeywordRetriever(notes).search('检索尾标')
            self.assertEqual(len(hits),1)
            self.assertEqual(hits[0].excerpt,note.content)

    async def test_graph_delivers_long_material_and_stops_repeated_errors(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        from learning_eval.tests.test_resume_execution import PausingModel
        from learning_eval.tests.test_supervisor_turn_history import live_deliveries
        from langchain_core.messages import AIMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult

        class Reader(PausingModel):
            note_id: str = ''
            large_report: str = ''
            repeat_error: bool = False

            async def _agenerate(self, messages, **kwargs):
                self.seen.append(messages)
                names = {t['function']['name'] for t in kwargs.get('tools', [])}
                results = [m for m in messages if isinstance(m, ToolMessage)]
                call = None
                if 'start_task' in names:
                    if not results:
                        call = ('start_task', {'agent':'research', 'task':'核对笔记正文', 'key':'read',
                            'expected_output':'返回笔记依据', 'tool_scope':[{'name':'read_note','actions':[]}]})
                elif not results or self.repeat_error:
                    call = ('read_note', {'note_id': '../outside' if self.repeat_error else self.note_id})
                elif 'submit_task_result' in names:
                    call = ('submit_task_result', {'summary':self.large_report,'gaps':[], 'completion':'completed'})
                reply = AIMessage(content='读完' if call is None else '', tool_calls=[
                    {'name':call[0], 'args':call[1], 'id':'call-'+str(len(self.seen))}] if call else [])
                reply.usage_metadata = {'input_tokens':8,'output_tokens':4,'total_tokens':12}
                return ChatResult(generations=[ChatGeneration(message=reply)])

        rng = random.Random(20261127)
        original_request = '请只读核对资料。以下是本轮附带的原文。' + rng.randbytes(110000).hex()
        original_note = rng.randbytes(55000).hex()
        for executor in ('single', 'multi'):
            for repeat in (False, True):
                with self.subTest(executor=executor, repeat=repeat), TemporaryDirectory() as root:
                    ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
                    body = original_note
                    note = ws.notes.save('资料', body)
                    model = Reader(note_id=note.note_id, repeat_error=repeat,
                                   large_report='委派成果。' * 2300 + 'REPORT-END')
                    request = '请只读核对资料' if repeat else original_request
                    result = await run_turn(ws, request, model, {'name':'测试'}, {'id':'fixture'},
                        executor=executor, learn_memory=False, web=False, vision=False)
                    if repeat:
                        self.assertEqual(result['status'], 'incomplete')
                        self.assertTrue(any(e.get('event') == 'tool_no_progress' for e in result['events']))
                        self.assertLess(len(model.seen), 12)
                    else:
                        self.assertEqual(result['status'], 'completed')
                        self.assertTrue(any(original_request in str(m.content) for messages in model.seen for m in messages))
                        self.assertTrue(any(isinstance(m, ToolMessage) and original_note in str(m.content)
                                            for messages in model.seen for m in messages))
                        if executor == 'multi':
                            supervisor_deliveries = [
                                event for messages in model.seen
                                if any(isinstance(m, AIMessage) and any(c['name'] == 'start_task' for c in m.tool_calls)
                                       for m in messages)
                                for event in live_deliveries(messages)]
                            self.assertTrue(any(event['result'].get('summary') == model.large_report
                                                for event in supervisor_deliveries))


class LimitConfigTests(unittest.TestCase):
    def test_config_rejects_invalid_values_and_honors_explicit_values(self):
        from agent_core.execution_limits import execution_limits
        with patch.dict('os.environ', {'PET_AGENT_CONCURRENCY': '0'}):
            with self.assertRaises(ValueError):
                execution_limits()
            self.assertEqual(execution_limits(concurrency=2).concurrency, 2)
        for value in (True, -1, 1.5, 10001):
            with self.subTest(value=value), self.assertRaises(ValueError):
                execution_limits(concurrency=value)


if __name__ == '__main__':
    unittest.main()
