"""共用错误反馈：真实校验与执行边界，不调用外部模型。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from companion_harness.document_errors import tool_error


class FeedbackTests(unittest.TestCase):
    def test_nested_types_and_missing_fields_without_input_leak(self):
        class Item(BaseModel):
            ids: list[str]
        class Args(BaseModel):
            items: list[Item]
            title: str
        try:
            Args.model_validate({'items': [{'ids': {'item': ['SECRET']}}]})
        except ValidationError as error:
            result = tool_error(error)
        fields = {f['path']: f for f in result['error']['fields']}
        self.assertEqual(fields['items[0].ids']['received_type'], 'object')
        self.assertEqual(fields['items[0].ids']['expected'], 'array')
        self.assertEqual(fields['title']['received_type'], 'missing')
        self.assertNotIn('SECRET', json.dumps(result))

    def test_custom_validator_secret_is_never_feedback(self):
        class Args(BaseModel):
            token: str
            @field_validator('token')
            @classmethod
            def reject(cls, value):
                raise ValueError('SECRET:' + value)
        try:
            Args(token='PRIVATE')
        except ValidationError as error:
            result = tool_error(error)
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(result['error']['fields'][0]['received_type'], 'string')

    def test_unknown_failure_is_not_claimed_unexecuted(self):
        result = tool_error(RuntimeError('SECRET'))
        self.assertFalse(result['ok'])
        self.assertEqual(result['execution_state'], 'unknown')
        self.assertEqual(result['error']['code'], 'tool_execution_failed')
        self.assertNotIn('SECRET', json.dumps(result))


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_menu_and_delegation_share_current_turn_actions(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from typing import Literal
        from agent_core.context import TurnContext
        from agent_core.coordination import TaskManager,manager_tools
        from agent_core.tool_catalog import turn_tools
        from langchain_core.tools import tool
        @tool
        def practice_records(action: Literal['create','list']) -> dict:
            """Create or list an exercise."""
            return {}
        turn=TurnContext('u','t','m','确认刚才这份计划',{'plan_id':'p','status':'draft','revision':2})
        with TemporaryDirectory() as temp:
            manager=TaskManager(Path(temp))
            manager.turn=turn
            manager.tool_groups={'practice':[practice_records]}
            dispatch=next(t for t in manager_tools(manager) if t.name=='start_task')
            self.assertTrue(dispatch.description.endswith('"actions": ["list"]}]}'))
            with self.assertRaisesRegex(ValueError,'action'):
                manager.start('practice','保存新题','w',expected_output='新题',tool_scope=[{'name':'practice_records','actions':['create']}])
            self.assertFalse(manager.tasks)
        joint=TurnContext('u','t','m','确认这份计划，并给我出一道阶段练习',turn.plan_context)
        self.assertIn('create',turn_tools([practice_records],joint)[0].get_input_schema().model_json_schema()['properties']['action']['enum'])

    async def test_known_action_outside_delegation_reports_granted_actions_without_running(self):
        from typing import Literal
        from agent_core.agents import ScopedTools
        from agent_core.tool_contracts import tool
        from agent_core.tool_catalog import task_tools
        @tool
        def scoped_record(action: Literal['profile','record']) -> dict:
            """Read a profile or save a record."""
            return {}
        tools=task_tools([scoped_record],'learning',[{'name':'scoped_record','actions':['record']}])
        manager=SimpleNamespace(tasks={}, log=lambda *a,**k:None)
        scope=ScopedTools(tools,manager,'t')
        handler=AsyncMock()
        request=SimpleNamespace(tool_call={'name':'scoped_record','id':'c','args':{'action':'profile'}})
        res=json.loads((await scope.awrap_tool_call(request,handler)).content)
        handler.assert_not_awaited()
        self.assertEqual(res['execution_state'],'not_started')
        self.assertEqual(res['error']['code'],'task_tool_not_granted')
        self.assertEqual(res['error']['allowed_actions'],['record'])

    async def test_invalid_tool_input_returns_details_without_execution(self):
        from agent_core.agents import ScopedTools
        from agent_core.tool_contracts import tool
        @tool
        def feedback_probe(ids: list[str]) -> dict:
            """Probe a generic tool contract."""
            return {'ok': True}
        scope = ScopedTools([feedback_probe], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 'task')
        handler = AsyncMock()
        request = SimpleNamespace(tool_call={'name': 'feedback_probe', 'id': 'call', 'args': {'ids': {'item': ['SECRET']}}})
        result = await scope.awrap_tool_call(request, handler)
        handler.assert_not_awaited()
        payload = json.loads(result.content)
        self.assertEqual(result.tool_call_id, 'call')
        self.assertEqual(payload['execution_state'], 'not_started')
        self.assertEqual(payload['tool'], 'feedback_probe')
        self.assertEqual(payload['error']['fields'][0]['expected'], 'array')

    async def test_validation_inside_handler_has_unknown_execution_state(self):
        from agent_core.agents import ScopedTools
        class Internal(BaseModel):
            model_config = ConfigDict(strict=True)
            count: int
        async def handler(request):
            Internal(count='bad')
        scope = ScopedTools([SimpleNamespace(name='probe')], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 'task')
        request = SimpleNamespace(tool_call={'name': 'probe', 'id': 'call', 'args': {}})
        result = await scope.awrap_tool_call(request, handler)
        self.assertEqual(json.loads(result.content)['execution_state'], 'unknown')
