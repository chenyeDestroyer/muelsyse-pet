"""Measure scheduler-only turns while forcing the child to finish after the dispatch receipt."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.messages import messages_to_dict
from agent_core.coordination import TaskManager, _run_supervisor, manager_tools, run_supervisor_result
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from companion_harness.jobs import JobStore
from learning_eval.tests.test_supervisor_turn_history import ScriptedModel, live_deliveries


def start(key, **options):
    return {'name': 'start_task', 'args': {'agent': 'research', 'task': '读取记录 ' + key,
            'key': key, 'expected_output': '返回观测值', **options}, 'id': key}


class GatedManager(TaskManager):
    def __init__(self, root):
        super().__init__(root)
        self.release = asyncio.Event()
        self.runner = self.read
        self.reads = []
        self.wait_sizes = []

    async def read(self, agent, task, task_id):
        await self.release.wait()
        self.reads.append(task_id)
        return {'summary': '实测 17°C', 'status': 'completed'}

    async def wait(self):
        self.wait_sizes.append(len(self.tasks))
        self.release.set()
        return await super().wait()


class SupervisorWaitTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, choose, manager_type=GatedManager):
        with TemporaryDirectory() as root:
            manager = manager_type(Path(root))
            decisions = []
            def decide(messages):
                reply = choose(messages)
                decisions.append([c['name'] for c in reply.tool_calls])
                return reply
            result = await asyncio.wait_for(run_supervisor_result(ScriptedModel(decide), manager,
                                            '读取观测值', max_decisions=6), timeout=10)
            return result, manager, decisions

    async def test_slow_result(self):
        def choose(messages):
            if not any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage('', tool_calls=[start('read')])
            event, = live_deliveries(messages)
            self.assertEqual(messages[-1].type, 'human')
            return AIMessage(event['result']['summary'])

        result, manager, decisions = await self.run_case(choose)
        self.assertEqual((result['status'], result['answer']), ('completed', '实测 17°C'))
        self.assertNotIn('wait_tasks', [tool.name for tool in manager_tools(manager)])
        self.assertEqual(len(manager.reads), 1)
        self.assertEqual(decisions, [['start_task'], []])

    async def test_new_call_to_retired_tool_is_rejected(self):
        def choose(messages):
            if not isinstance(messages[-1], ToolMessage):
                return AIMessage('', tool_calls=[{'name':'wait_tasks','args':{},'id':'new-wait'}])
            self.assertEqual(messages[-1].status, 'error')
            self.assertEqual(json.loads(messages[-1].content)['error']['code'], 'tool_unavailable')
            return AIMessage('没有派发任务。')
        _, manager, decisions = await self.run_case(choose)
        self.assertEqual(manager.wait_sizes, [])
        self.assertEqual(decisions, [['wait_tasks'], []])

    async def test_resume_saved_dispatch_with_retired_wait(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = JobStore(root / 'jobs.sqlite', 'u')
            job = store.create('session', 'project', 'thread', '读取记录', 'message')
            claim = store.claim(job['job_id'], 'session', job['revision'], 'resume')
            try:
                durable = DurableContext(claim, RunControl(), 'resume')
                batch = AIMessage('', tool_calls=[start('read'), {'name':'wait_tasks','args':{},'id':'old-wait'}])
                manager = GatedManager(root / 'tasks')
                def answer(messages):
                    ack, = [m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id == 'old-wait']
                    self.assertEqual(json.loads(ack.content)['status'], 'scheduler_managed')
                    delivery, = live_deliveries(messages)
                    return AIMessage(delivery['result']['summary'])
                with durable.bind():
                    durable.save('supervisor', {'phase':'model_done','step':0,'messages':messages_to_dict([batch])})
                    result = await asyncio.wait_for(_run_supervisor(ScriptedModel(answer), manager, '读取记录'), 10)
                self.assertEqual((result['status'], result['answer']), ('completed', '实测 17°C'))
                self.assertEqual(len(manager.reads), 1)
            finally:
                claim.close()

    async def test_first_result_wakes_supervisor_while_sibling_is_still_running(self):
        allow_slow = asyncio.Event()

        class TwoReaders(GatedManager):
            async def read(self, agent, task, task_id):
                if task == '读取记录 slow':
                    await allow_slow.wait()
                return await super().read(agent, task, task_id)

        def choose(messages):
            completed = list(live_deliveries(messages))
            if not completed:
                return AIMessage('', tool_calls=[start('slow'), start('fast')])
            if len(completed) == 1:
                receipts = {m.tool_call_id: json.loads(m.content) for m in messages if isinstance(m, ToolMessage)}
                self.assertEqual(completed[0]['task_id'], receipts['fast']['task_id'])
                allow_slow.set()
                return AIMessage('')
            return AIMessage('快慢两项均已交付。')

        result, manager, decisions = await self.run_case(choose, TwoReaders)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(len(set(manager.reads)), 2)
        self.assertEqual(decisions, [['start_task', 'start_task'], [], []])

    async def test_continue_can_register_dependency_before_parent_finishes(self):
        def choose(messages):
            calls = [c for m in messages if isinstance(m, AIMessage) for c in m.tool_calls]
            if not calls:
                return AIMessage('', tool_calls=[start('parent', after_dispatch='continue')])
            completed = list(live_deliveries(messages))
            if len(calls) == 1:
                self.assertFalse(completed)
                parent = json.loads(messages[-1].content)['task_id']
                return AIMessage('', tool_calls=[start('child', depends_on=[parent])])
            if len(completed) < 2:
                return AIMessage('')
            return AIMessage('两项交付均已收到。')
        result, manager, _ = await self.run_case(choose)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(manager.wait_sizes[0], 2)
        parent, child = manager.reads
        self.assertEqual(manager.tasks[child]['depends_on'], [parent])

    async def test_mixed_rejection_returns_before_waiting_for_successful_sibling(self):
        def choose(messages):
            past = [m for m in messages if isinstance(m, AIMessage)]
            if not past:
                return AIMessage('', tool_calls=[start('accepted'), start('fix', after_dispatch='typo')])
            completed = list(live_deliveries(messages))
            if len(past) == 1:
                self.assertFalse(completed)
                self.assertEqual(messages[-1].status, 'error')
                return AIMessage('', tool_calls=[{**start('fix'), 'id': 'corrected'}])
            if len(completed) < 2:
                return AIMessage('')
            return AIMessage('两项交付均已收到。')
        result, manager, _ = await self.run_case(choose)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(manager.wait_sizes[0], 2)
        self.assertEqual(len(set(manager.reads)), 2)
