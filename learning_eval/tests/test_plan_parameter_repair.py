"""计划参数修复合同：真实工具、临时数据库；脚本模型不代表真实模型质量。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from agent_core.context import TurnContext, bind_turn
from agent_core.plan_intent import PLAN_INTERPRETER
from agent_core.tools import build_tools
from companion_harness.document_errors import tool_error
from companion_harness.workspace import ProjectWorkspace


BAD = {'title': '对象', 'source_note_ids': {'item': ['py-self', 'py-attr']}}


class ParameterTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path('learning_eval/reports').resolve())
        self.addCleanup(self.temp.cleanup)
        self.ws = ProjectWorkspace(Path(self.temp.name), 'u', 'p', 't')
        self.turn = TurnContext('u', 't', 'm', '请制定Python学习计划，基础和时间允许你暂定。')
        self.tool = next(t for group in build_tools(self.ws).values() for t in group if t.name == 'study_plan')

    def test_bad_stage_rejected_before_intent_model_or_database_write(self):
        resolver = Mock()
        token = PLAN_INTERPRETER.set(resolver)
        try:
            with self.assertRaises(ValueError) as caught:
                self.ws.plan_service.operate('create', turn=self.turn, goal='Python', stages=[BAD], operation_key='a')
            resolver.assert_not_called()
            feedback = json.dumps(tool_error(caught.exception), ensure_ascii=False)
            self.assertIn('stages[0].source_note_ids', feedback)
            self.assertIn('字符串列表', feedback)
            self.assertIsNone(self.ws.plan_service.snapshot('t')['plan'])
        finally:
            PLAN_INTERPRETER.reset(token)

    def test_tool_schema_has_no_untyped_stage_object_and_rejects_bad_shape(self):
        schema = self.tool.args_schema.model_json_schema()
        items = schema['properties']['stages']['anyOf'][0]['items']
        self.assertNotIn({'additionalProperties': True, 'type': 'object'}, items.get('anyOf', []))
        with bind_turn(self.turn), self.assertRaises(ValueError) as caught:
            self.tool.invoke({'action': 'create', 'goal': 'Python', 'stages': [BAD], 'operation_key': 'a'})
        self.assertIn('stages[0].source_note_ids', json.dumps(tool_error(caught.exception), ensure_ascii=False))

    def test_stage_patch_and_element_errors_keep_exact_path(self):
        for arguments, path in [({'stage': BAD}, 'stage.source_note_ids'),
                                ({'stages': [{'title': '对象', 'source_note_ids': ['ok', 12]}]}, 'stages[0].source_note_ids[1]')]:
            with self.subTest(path=path), bind_turn(self.turn), self.assertRaises(ValueError) as caught:
                self.tool.invoke({'action': 'create', 'goal': 'Python', 'operation_key': 'a', **arguments})
            self.assertIn(path, json.dumps(tool_error(caught.exception), ensure_ascii=False))

    def test_object_error_does_not_also_tell_model_to_replace_stage_with_string(self):
        with self.assertRaises(ValueError) as caught:
            self.tool.args_schema.model_validate({'action': 'create', 'stages': [BAD]})
        fields = tool_error(caught.exception)['error']['fields']
        self.assertEqual([f['path'] for f in fields], ['stages[0].source_note_ids'])

    def test_every_invalid_list_element_reaches_model_feedback(self):
        stage = {'title': '材料核对', 'source_note_ids': list(range(23))}
        with self.assertRaises(ValueError) as caught:
            self.tool.args_schema.model_validate({'action': 'create', 'stages': [stage]})
        fields = tool_error(caught.exception)['error']['fields']
        self.assertEqual([f['path'] for f in fields], [f'stages[0].source_note_ids[{i}]' for i in range(23)])
        self.assertTrue(all(f['expected'] == 'string' and 'input' not in f for f in fields))

    def test_long_legacy_stage_rejected_before_intent(self):
        resolver = Mock()
        token = PLAN_INTERPRETER.set(resolver)
        try:
            with self.assertRaises(ValueError):
                self.ws.plan_service.operate('create', turn=self.turn, goal='Python',
                    stages=['长' * 201], operation_key='x')
            resolver.assert_not_called()
        finally:
            PLAN_INTERPRETER.reset(token)

    def test_feedback_does_not_echo_custom_validator_message_or_input(self):
        from pydantic import BaseModel, field_validator, ValidationError
        class SecretModel(BaseModel):
            value: str
            @field_validator('value')
            @classmethod
            def reject(cls, value):
                raise ValueError('SECRET_FROM_PROVIDER:' + value)
        with self.assertRaises(ValidationError) as caught:
            SecretModel(value='SECRET_INPUT')
        self.assertNotIn('SECRET', json.dumps(tool_error(caught.exception)))

    def test_valid_legacy_and_structured_stages_still_save(self):
        source = self.ws.notes.save('作用域与实例', '本项目已登记的笔记。').note_id
        with bind_turn(self.turn):
            result = self.tool.invoke({'action': 'create', 'goal': 'Python', 'stages': ['基础',
                {'title': '对象', 'source_note_ids': [source]}], 'operation_key': 'a'})
        self.assertTrue(result['saved'])
        self.assertEqual(self.ws.plan_service.snapshot('t')['plan']['stages'][1]['source_note_ids'], [source])


class RetryFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_intent_model_uses_async_budget_path_from_tool_worker(self):
        import asyncio
        from types import SimpleNamespace
        from agent_core.plan_intent import model_interpreter
        from langchain_core.messages import AIMessage
        called = []
        async def ainvoke(*args, **kwargs):
            called.append('async')
            return AIMessage(content='{"allowed":true,"reason":"ok","target_stage_id":"","intake":{}}')
        model = SimpleNamespace(ainvoke=ainvoke, invoke=Mock(side_effect=AssertionError('sync model bypass')))
        resolver = model_interpreter(model)
        result = await asyncio.to_thread(resolver, {'proposed_action': 'create'})
        self.assertTrue(result['allowed'])
        self.assertEqual(called, ['async'])

    async def test_budget_exhaustion_from_tool_is_not_parameter_feedback(self):
        from types import SimpleNamespace
        from agent_core.agents import ScopedTools
        from agent_core.budget import BudgetExceeded
        manager = SimpleNamespace(request_id='r', tasks={}, log=lambda *a, **k: None)
        scope = ScopedTools([SimpleNamespace(name='read_note')], manager, 't')
        request = SimpleNamespace(tool_call={'name': 'read_note', 'id': 'c', 'args': {}})
        async def handler(request):
            raise BudgetExceeded('model_calls')
        with self.assertRaises(BudgetExceeded):
            await scope.awrap_tool_call(request, handler)

    async def run_flow(self, actions, executor='multi'):
        from .test_plan_agent_flow import PlanFlowModel
        from companion_harness.request_pipeline import run_turn
        with TemporaryDirectory(dir=Path('learning_eval/reports').resolve()) as root:
            ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
            ws.notes.root.mkdir(parents=True,exist_ok=True)
            (ws.notes.root/'py-self.md').write_text('# 对象属性\n本题的真实来源。',encoding='utf-8')
            model = PlanFlowModel(ws=ws, prefix='repair', actions=actions)
            result = await run_turn(ws, '请制定Python学习计划，零基础，每天半小时。', model,
                {'name': '测试', 'persona': '清晰'}, {'id': 'test'}, executor=executor,
                message_id='m', learn_memory=False, web=False, vision=False,
                max_decisions=10, specialist_max_decisions=10)
            calls = [e for e in result['events'] if e.get('event') == 'tool_started' and e.get('tool') == 'study_plan']
            return result, ws.plan_service.snapshot('t')['plan'], len(calls)

    async def test_changed_keys_and_interleaved_reads_cannot_evade_stop(self):
        actions = [{'action': 'create', 'goal': 'Python', 'stages': [BAD]}, {'action': 'current'}] * 4
        for executor in ('single', 'multi'):
            result, plan, steps = await self.run_flow(actions, executor)
            self.assertEqual(result['stop_reason'], 'tool_repair_exhausted', result['errors'])
            self.assertEqual(result['status'], 'incomplete')
            self.assertIsNone(plan)
            self.assertEqual(steps, 5)

    async def test_correction_with_new_key_recovers_rejected_attempt(self):
        result, plan, _ = await self.run_flow([
            {'action': 'create', 'goal': 'Python', 'stages': [BAD]},
            {'action': 'create', 'goal': 'Python', 'stages': [{'title': '对象', 'source_note_ids': ['py-self']}]}])
        self.assertIsNotNone(plan)
        self.assertEqual(result['status'], 'completed', result['errors'])


class GuardTests(unittest.TestCase):
    def test_success_on_different_stage_cannot_clear_real_execution_fault(self):
        from types import SimpleNamespace
        from agent_core.agents import ScopedTools
        scope = ScopedTools([], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 't')
        old = {'name': 'study_plan', 'args': {'action': 'edit_stage', 'plan_id': 'p',
               'stage_id': 'first', 'operation_key': 'old'}}
        scope._tool_outcome(old, True)
        scope._write_outcome(old, True)
        changed = {'name': 'study_plan', 'args': {**old['args'], 'stage_id': 'second', 'operation_key': 'new'}}
        scope._tool_outcome(changed, False, {'saved':True,'plan_id':'p'})
        scope._write_outcome(changed, False)
        self.assertTrue(scope.tool_errors)
        self.assertTrue(scope.write_errors)

    def test_request_shared_across_lanes_and_reset_only_for_new_request(self):
        from types import SimpleNamespace
        from agent_core.tool_repair import repair_guard, ToolRepairLimit
        manager = SimpleNamespace(request_id='r1')
        for n in range(3):
            guard = repair_guard(manager)
            guard.observe({'name': 'study_plan', 'args': {'operation_key': str(n)}},
                {'ok': False, 'error': {'code': 'invalid_parameters', 'fields': []}}, True)
            guard.observe({'name': 'study_plan'}, {'query_status': 'success'}, False)
            guard.observe({'name': 'write_note'}, {'saved': True, 'note_id': str(n)}, False)
        with self.assertRaises(ToolRepairLimit):
            repair_guard(manager).check()
        self.assertEqual(len(guard.result()['receipts']), 3)
        manager.request_id = 'r2'
        repair_guard(manager).check()
        self.assertEqual(repair_guard(manager).failures, 0)

    def test_successful_plan_save_resets_nonterminal_streak(self):
        from agent_core.tool_repair import PlanRepairGuard
        guard = PlanRepairGuard()
        guard.observe({'name': 'study_plan'}, {'error': {'code': 'invalid_parameters'}}, True)
        guard.observe({'name': 'study_plan', 'args': {'action': 'begin'}}, {'saved': True, 'plan_id': 'p'}, False)
        self.assertEqual(guard.failures, 1)
        guard.observe({'name': 'study_plan', 'args': {'action': 'create'}}, {'saved': True, 'plan_id': 'p'}, False)
        self.assertEqual(guard.failures, 0)


if __name__ == '__main__':
    unittest.main()
