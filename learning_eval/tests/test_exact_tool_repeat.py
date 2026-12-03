"""精确重复限制：子任务隔离与真实中间件边界。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock


class RepeatTests(unittest.TestCase):
    def test_sorted_keys_share_count_but_list_order_does_not(self):
        from agent_core.tool_repeat import ExactReadRepeatGuard
        guard = ExactReadRepeatGuard()
        for args in ({'a': 1, 'b': [1, 2]}, {'b': [1, 2], 'a': 1}, {'a': 1, 'b': [1, 2]}):
            self.assertIsNone(guard.admit('read_note', args))
        self.assertEqual(guard.admit('read_note', args)['error']['code'], 'exact_tool_repeat_limit')
        self.assertIsNone(guard.admit('read_note', {'a': 1, 'b': [2, 1]}))

    def test_polling_writes_and_unknown_tools_are_exempt(self):
        from agent_core.tool_repeat import ExactReadRepeatGuard
        guard = ExactReadRepeatGuard()
        for name, args in [('check_task', {'task_id': 't'}), ('wait_tasks', {}),
                           ('study_plan', {'action': 'current'}), ('study_plan', {'action': 'create'}),
                           ('write_note', {}), ('task_board', {'action': 'list'}), ('custom_tool', {})]:
            for _ in range(5):
                self.assertIsNone(guard.admit(name, args))


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_requests_reserve_slots_and_invalid_input_does_not_count(self):
        import asyncio
        from agent_core.agents import ScopedTools
        from agent_core.tool_contracts import tool
        from langchain_core.messages import ToolMessage
        @tool
        def read_note(note_id: str) -> dict:
            """Read a note."""
            return {'note_id': note_id}
        scope = ScopedTools([read_note], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 't')
        async def execute(request):
            await asyncio.sleep(0)
            return ToolMessage(content='{}', tool_call_id=request.tool_call['id'])
        handler = AsyncMock(side_effect=execute)
        invalid = SimpleNamespace(tool_call={'name': 'read_note', 'id': 'bad', 'args': {'note_id': []}})
        await scope.awrap_tool_call(invalid, handler)
        self.assertEqual(scope.repeat_guard.counts, {})
        requests = [SimpleNamespace(tool_call={'name': 'read_note', 'id': str(i), 'args': {'note_id': 'A'}})
                    for i in range(8)]
        results = await asyncio.gather(*(scope.awrap_tool_call(r, handler) for r in requests))
        self.assertEqual(handler.await_count, 3)
        self.assertEqual(sum(r.status == 'error' for r in results), 5)

    async def test_fourth_read_blocked_other_target_and_task_continue(self):
        from agent_core.agents import ScopedTools
        from agent_core.tool_contracts import tool
        from langchain_core.messages import ToolMessage
        @tool
        def read_note(note_id: str) -> dict:
            """Read a note."""
            return {'note_id': note_id}
        manager = SimpleNamespace(tasks={}, log=lambda *a, **k: None)
        first, second = [ScopedTools([read_note], manager, task) for task in ('t1', 't2')]
        async def execute(request):
            return ToolMessage(content=json.dumps({'note_id': request.tool_call['args']['note_id']}),
                               tool_call_id=request.tool_call['id'])
        handler = AsyncMock(side_effect=execute)
        def request(note, identity):
            return SimpleNamespace(tool_call={'name': 'read_note', 'id': identity, 'args': {'note_id': note}})
        for i in range(3):
            self.assertEqual((await first.awrap_tool_call(request('A', str(i)), handler)).status, 'success')
        blocked = await first.awrap_tool_call(request('A', 'blocked'), handler)
        self.assertEqual(handler.await_count, 3)
        self.assertEqual(blocked.status, 'error')
        self.assertEqual(blocked.tool_call_id, 'blocked')
        payload = json.loads(blocked.content)
        self.assertEqual(payload['execution_state'], 'not_started')
        self.assertEqual(payload['error']['code'], 'exact_tool_repeat_limit')
        self.assertEqual((await first.awrap_tool_call(request('B', 'other'), handler)).status, 'success')
        self.assertEqual((await second.awrap_tool_call(request('A', 'second'), handler)).status, 'success')
        await first.awrap_tool_call(request('A', 'still-blocked'), handler)
        self.assertEqual(handler.await_count, 5)
