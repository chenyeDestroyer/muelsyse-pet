"""真实调度器的确定性依赖测试；runner 为离线替身，不调用付费模型。"""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from agent_core.coordination import TaskManager, manager_tools


class DependencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.events = []
        self.manager = TaskManager(Path(self.temp.name), concurrency=2, on_event=self.events.append)
        self.calls = []
        self.gates = {}

        async def runner(agent, text, identifier):
            key = text.split('\n')[0]
            self.calls.append(key)
            if key in self.gates:
                await self.gates[key].wait()
            return {'status': 'completed', 'summary': '摘要：' + key,
                    'receipts': [{'saved': True, 'archive_id': 'archive-' + key}]}
        self.manager.runner = runner

    async def asyncTearDown(self):
        await self.manager.close()
        self.temp.cleanup()

    def start(self, name, parents=None):
        return self.manager.start('research', name, name, depends_on=parents)['task_id']

    async def test_rejected_reuse_keeps_existing_task_and_no_phantom_dispatch_fault(self):
        from agent_core.dispatch_recovery import TaskKeyConflict
        from agent_core.tool_outcomes import classify
        from companion_harness.document_errors import tool_error
        source=self.start('查看房间目录')
        with self.assertRaises(TaskKeyConflict) as caught:
            self.manager.start('research','读取另一张清单','查看房间目录')
        feedback=tool_error(caught.exception,tool='start_task')
        self.assertEqual(feedback['error']['existing_task_id'],source)
        self.assertEqual(feedback['execution_state'],'not_started')
        self.assertEqual(set(self.manager.tasks),{source})
        receipt=classify({'name':'start_task','args':{}},feedback,True)
        self.assertEqual(receipt['outcome'],'rejected')
        self.assertFalse(receipt['blocks_completion'])

    async def drain(self):
        await asyncio.wait_for(asyncio.gather(*self.manager.handles.values()), 2)

    async def test_join_waits_for_all_and_independent_work_runs(self):
        self.gates = {'a': asyncio.Event(), 'b': asyncio.Event()}
        a, b = self.start('a'), self.start('b')
        child = self.start('join', [a, b])
        independent = self.start('independent')
        await asyncio.sleep(0)
        self.assertNotIn('join', self.calls)
        self.gates['a'].set()
        await self.manager.handles[a]
        await self.manager.handles[independent]
        self.assertNotIn('join', self.calls)
        self.gates['b'].set()
        await self.drain()
        self.assertEqual(self.manager.tasks[child]['status'], 'success')
        self.assertTrue(any(e['event'] == 'task_waiting_dependencies' for e in self.events))

    async def test_waiting_consumes_no_slot_even_child_restored_first(self):
        self.manager.semaphore = asyncio.Semaphore(1)
        a = self.start('a')
        child = self.start('join', [a])
        snapshot = {'request_id': self.manager.request_id,
                    'tasks': json.loads(json.dumps(self.manager.tasks)), 'keys': {}, 'turns': {}}
        await self.drain()
        snapshot['tasks'] = {child: snapshot['tasks'][child], a: snapshot['tasks'][a]}
        self.calls.clear()
        self.manager.restore_durable(SimpleNamespace(fresh_continuation=False,
            load=lambda *args: snapshot, save=lambda *args: None))
        await self.drain()
        self.assertEqual(self.calls, ['a', 'join'])

    async def test_failed_parent_blocks_child_without_model_call(self):
        async def runner(*args):
            self.calls.append(args[1].split('\n')[0])
            return {'status': 'failed', 'errors': [{'code': 'fixture_failure'}]}
        self.manager.runner = runner
        a = self.start('a')
        child = self.start('join', [a])
        grandchild = self.start('end', [child])
        await self.drain()
        self.assertEqual(self.calls, ['a'])
        for identifier in (child, grandchild):
            result = self.manager.tasks[identifier]['result']
            self.assertEqual(result['status'], 'incomplete')
            self.assertEqual(result['errors'][0]['code'], 'dependency_not_succeeded')
            self.assertEqual(result['errors'][0]['dependencies'][0]['task_id'], a if identifier == child else child)

    async def test_cancelling_waiter_does_not_cancel_parent(self):
        self.gates['a'] = asyncio.Event()
        a = self.start('a')
        child = self.start('join', [a])
        await asyncio.sleep(0)
        self.manager.cancel(child)
        await self.manager.handles[child]
        self.assertEqual(self.manager.tasks[a]['status'], 'running')
        self.gates['a'].set()
        await self.drain()
        self.assertEqual(self.calls, ['a'])
        self.assertEqual(self.manager.tasks[a]['status'], 'success')

    async def test_cancelled_parent_blocks_child(self):
        self.gates['a'] = asyncio.Event()
        a = self.start('a')
        child = self.start('join', [a])
        await asyncio.sleep(0)
        self.manager.cancel(a)
        await self.drain()
        self.assertNotIn('join', self.calls)
        self.assertEqual(self.manager.tasks[child]['result']['errors'][0]['dependencies'][0]['status'], 'cancelled')

    async def test_invalid_edges_and_identity(self):
        with self.assertRaises(ValueError):
            self.start('missing', ['made-up'])
        a, b = self.start('a'), self.start('b')
        child = self.start('join', [b, a, a])
        self.assertEqual(child, self.start('join', [a, b]))
        with self.assertRaises(ValueError):
            self.start('join', [a])
        with self.assertRaises(ValueError):
            self.start('a', [child])  # 不允许改旧任务形成环。
        self.manager.tasks[b]['request_id'] = 'foreign'
        with self.assertRaises(ValueError):
            self.start('foreign-child', [b])
        await self.drain()

    async def test_corrupt_restored_cycle_fails_without_hanging(self):
        a, b = self.start('a'), self.start('b')
        self.manager.tasks[a]['depends_on'] = [b]
        self.manager.tasks[b]['depends_on'] = [a]
        await self.drain()
        self.assertFalse(self.calls)
        self.assertTrue(all(t['status'] == 'incomplete' for t in self.manager.tasks.values()))

    async def test_results_include_read_summary_and_artifact_ids(self):
        received = []
        async def runner(agent, text, identifier):
            received.append(text)
            return {'status': 'completed', 'summary': '查询到两个要点',
                    'receipts': [{'saved': True, 'note_id': 'N001', 'content': '不转抄正文'}]}
        self.manager.runner = runner
        a = self.start('a')
        self.start('join', [a])
        await self.drain()
        self.assertIn('查询到两个要点', received[-1])
        self.assertIn('N001', received[-1])
        self.assertNotIn('不转抄正文', received[-1])
        self.assertIn('summary_is_model_generated', received[-1])

    async def test_plan_snapshot_bound_after_dependency_once(self):
        from agent_core.context import TurnContext
        state = {'phase': 'old'}
        self.manager.workspace = SimpleNamespace(plan_service=SimpleNamespace(context=lambda tid: dict(state)))
        self.manager.turn = TurnContext('u', 't', 'm', '修改计划后执行')
        a = self.start('a')
        child = self.start('join', [a])
        state['phase'] = 'new'
        await self.drain()
        self.assertEqual(self.manager.task_turns[child].plan_context, {'phase': 'new'})
        self.assertEqual(self.manager.task_turns[a].plan_context, {'phase': 'old'})
        self.assertTrue(self.manager.tasks[child]['dependency_context_bound'])

    async def test_schema_exposes_optional_multi_dependencies(self):
        schema = next(t for t in manager_tools(self.manager) if t.name == 'start_task').get_input_schema()
        self.assertIn('depends_on', schema.model_fields)
        self.assertFalse(schema.model_fields['depends_on'].is_required())

    async def test_multiple_practice_sources_allow_only_declared_receipts(self):
        ids = [self.manager.start('practice', name, name)['task_id'] for name in ('a', 'b', 'unrelated')]
        await self.drain()
        child = self.start('copy', ids[:2])
        self.assertEqual(self.manager.resolve_copy_dependency(child, 'archive-a'), ids[0])
        self.assertEqual(self.manager.resolve_copy_dependency(child, 'archive-b'), ids[1])
        with self.assertRaises(ValueError):
            self.manager.resolve_copy_dependency(child, 'archive-unrelated')
        await self.drain()

    async def test_handoff_retains_every_parent_summary(self):
        from agent_core.task_dependencies import dependency_context
        parents = [self.start(str(i)) for i in range(9)]
        await self.drain()
        for key in parents:
            self.manager.tasks[key]['result']['summary'] = '正文' * 4000
        child = self.start('join', parents)
        value = dependency_context(self.manager, child)
        self.assertGreater(len(value), 12000)
        packets = json.loads(value)
        self.assertEqual(len(packets), 9)
        self.assertTrue(all(p['summary'] == '正文' * 4000 for p in packets))
        self.assertFalse(any(p.get('summary_truncated') for p in packets))
        await self.drain()

    async def test_tool_message_registration_waits_and_hands_off(self):
        tool = next(t for t in manager_tools(self.manager) if t.name == 'start_task')
        self.gates['a'] = asyncio.Event()
        async def invoke(args, cid):
            reply = await tool.ainvoke({'name': 'start_task', 'type': 'tool_call', 'id': cid, 'args': args})
            self.assertEqual(reply.tool_call_id, cid)
            self.assertEqual(reply.status, 'success')
            return json.loads(reply.content)['task_id']
        a = await invoke({'agent': 'research', 'task': 'a', 'key': 'a', 'expected_output':'返回a的成果'}, 'call-a')
        child = await invoke({'agent': 'learning', 'task': 'join', 'key': 'join', 'expected_output':'返回合并成果', 'depends_on': [a]}, 'call-child')
        await asyncio.sleep(0)
        self.assertEqual(self.manager.tasks[child]['status'], 'queued')
        self.assertNotIn('join', self.calls)
        self.gates['a'].set()
        await self.drain()
        self.assertEqual(self.calls, ['a', 'join'])

    async def test_reused_success_needs_no_historical_ancestor_replay(self):
        a = self.start('a')
        await self.drain()
        self.manager.tasks[a]['depends_on'] = ['old-history-not-in-this-request']
        child = self.start('join', [a])
        await self.drain()
        self.assertEqual(self.manager.tasks[child]['status'], 'success')


if __name__ == '__main__':
    unittest.main()
