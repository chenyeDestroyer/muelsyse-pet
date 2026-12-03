"""错误旁路的协议测试；脚本模型，不调用外部服务。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage


class BypassTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_return_is_also_structured(self):
        from agent_core.agents import ScopedTools
        scope = ScopedTools([SimpleNamespace(name='probe')], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 't')
        handler = AsyncMock(return_value=ToolMessage(content=json.dumps({
            'query_status': 'unavailable', 'available': False, 'scope': 'web'}), tool_call_id='c'))
        response = await scope.awrap_tool_call(SimpleNamespace(tool_call={
            'name': 'probe', 'id': 'c', 'args': {}}), handler)
        payload = json.loads(response.content)
        self.assertEqual(payload['query_status'], 'unavailable')
        self.assertFalse(payload['available'])
        self.assertEqual(payload['scope'], 'web')
        self.assertEqual(response.status, 'success')
        self.assertFalse(scope.tool_errors)
        self.assertEqual(scope.operation_outcomes['c']['outcome'], 'unavailable')

    async def test_write_block_is_structured_and_never_executes(self):
        from agent_core.agents import ScopedTools
        from agent_core.context import TurnContext, bind_turn
        scope = ScopedTools([SimpleNamespace(name='write_note')], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 't')
        handler = AsyncMock()
        with bind_turn(TurnContext('u', 't', 'm', '只读，不要保存笔记')):
            response = await scope.awrap_tool_call(SimpleNamespace(tool_call={
                'name': 'write_note', 'id': 'c', 'args': {'action': 'create'}}), handler)
        payload = json.loads(response.content)
        self.assertEqual(payload['error']['code'], 'write_forbidden')
        self.assertEqual(payload['execution_state'], 'not_started')
        handler.assert_not_called()

    async def test_role_block_uses_common_envelope(self):
        from agent_core.agents import ScopedTools
        scope = ScopedTools([], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 't')
        handler = AsyncMock()
        response = await scope.awrap_tool_call(SimpleNamespace(tool_call={
            'name': 'read_note', 'id': 'c', 'args': {'note_id': 'n'}}), handler)
        payload = json.loads(response.content)
        self.assertIs(payload['ok'], False)
        self.assertEqual(payload['execution_state'], 'not_started')
        self.assertEqual(payload['tool'], 'read_note')
        handler.assert_not_called()

    async def test_dispatch_envelope_preserves_recovery_fields(self):
        from learning_eval.tests.test_identifier_recovery import DispatchIdentifierTests, call
        _, model, _ = await DispatchIdentifierTests().run_script([
            [call('check_task', {'task_id': 'missing'}, 'bad')]])
        message = next(m for m in model.seen[1] if isinstance(m, ToolMessage))
        payload = json.loads(message.content)
        self.assertIs(payload['ok'], False)
        self.assertEqual(payload['error']['code'], payload['code'])
        self.assertEqual(payload['recovery_id'], 'bad')
        self.assertEqual(message.status, 'error')


class SearchTests(unittest.TestCase):
    def test_unknown_backend_error_is_safe_and_state_unknown(self):
        from web_search_service import answer_with_optional_search
        model, backend, callback = Mock(), Mock(), Mock()
        model.bind_tools.return_value.invoke.return_value = AIMessage(content='', tool_calls=[
            {'name': 'web_search', 'id': 'bad', 'args': {'query': 'Python'}}])
        backend.search.side_effect = OSError('SECRET_TOKEN')
        model.invoke.return_value = AIMessage(content='失败')
        answer_with_optional_search(model, [HumanMessage(content='搜索')], backend, callback)
        message = next(m for m in model.invoke.call_args.args[0] if isinstance(m, ToolMessage))
        payload = json.loads(message.content)
        self.assertEqual(payload['execution_state'], 'unknown')
        self.assertNotIn('SECRET_TOKEN', message.content)
        self.assertNotIn('SECRET_TOKEN', str(callback.call_args_list))

    def test_budget_stop_is_not_tool_feedback(self):
        from web_search_service import answer_with_optional_search
        from agent_core.budget import BudgetExceeded
        model, backend = Mock(), Mock()
        model.bind_tools.return_value.invoke.return_value = AIMessage(content='', tool_calls=[
            {'name': 'web_search', 'id': 'bad', 'args': {'query': 'Python'}}])
        backend.search.side_effect = BudgetExceeded('model_calls')
        with self.assertRaises(BudgetExceeded):
            answer_with_optional_search(model, [HumanMessage(content='搜索')], backend)
        model.invoke.assert_not_called()

    def test_search_precheck_is_structured(self):
        from web_search_service import answer_with_optional_search
        model, backend = Mock(), Mock()
        model.bind_tools.return_value.invoke.return_value = AIMessage(content='', tool_calls=[
            {'name': 'web_search', 'id': 'bad', 'args': {'query': ''}}])
        model.invoke.return_value = AIMessage(content='请修正')
        answer_with_optional_search(model, [HumanMessage(content='搜索')], backend)
        message = next(m for m in model.invoke.call_args.args[0] if isinstance(m, ToolMessage))
        payload = json.loads(message.content)
        self.assertIs(payload['ok'], False)
        self.assertEqual(payload['execution_state'], 'not_started')
        self.assertEqual(message.status, 'error')
        backend.search.assert_not_called()

    def test_document_conflict_has_actionable_field(self):
        from companion_harness.tools import build_extra_tools
        from companion_harness.document_errors import tool_error
        # 工厂引用这些服务但不执行；冲突应在访问资产前被拒绝。
        ws = Mock()
        tools = build_extra_tools(ws)
        tool = next(t for t in tools['research'] if t.name == 'document_read')
        try:
            tool.invoke({'filename': 'a', 'file_ref': 'b'})
        except Exception as error:
            payload = tool_error(error, tool=tool.name)
        else:
            self.fail('expected rejection')
        self.assertEqual(payload['error']['code'], 'invalid_parameters')
        self.assertIn('只能', payload['error']['message'])
        self.assertEqual(payload['error']['field'], 'filename')
        self.assertEqual(payload['execution_state'], 'not_started')
