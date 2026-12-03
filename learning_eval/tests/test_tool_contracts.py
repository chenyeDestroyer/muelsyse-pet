"""真实工具入口的契约测试；不调用模型或外部服务。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from pydantic import ValidationError
from agent_core.tools import build_tools
from companion_harness.tools import build_extra_tools
from companion_harness.workspace import ProjectWorkspace
from companion_harness.document_errors import tool_error


class ModelArgumentRepairTests(unittest.TestCase):
    def test_only_plain_finite_assessment_score_is_normalized(self):
        from agent_core.tool_contracts import normalize_model_tool_call
        original={'name':'practice_records','id':'c1','args':{'action':'assess','score':'10.0','feedback':'原文'}}
        fixed=normalize_model_tool_call(original)
        self.assertEqual(fixed['args']['score'],10.0)
        self.assertEqual(original['args']['score'],'10.0')
        for value in ('10/100','NaN','101','-1','',True):
            call={'name':'practice_records','id':'c','args':{'action':'assess','score':value}}
            self.assertEqual(normalize_model_tool_call(call),call)
        other={'name':'practice_records','id':'c','args':{'action':'create','score':'10'}}
        self.assertEqual(normalize_model_tool_call(other),other)


class ToolContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path('learning_eval/reports').resolve())
        self.addCleanup(self.temp.cleanup)
        workspace = ProjectWorkspace(Path(self.temp.name), 'u', 'p', 't')
        items = [t for group in build_tools(workspace).values() for t in group]
        extra = build_extra_tools(workspace)
        items += [t for group in extra.values() for t in group] if isinstance(extra, dict) else extra
        self.tools = {t.name: t for t in items}
        from agent_core.coordination import manager_tools
        from agent_core.task_gaps import report_tool
        self.tools.update({t.name: t for t in manager_tools(SimpleNamespace(task_threads=None))})
        submission = report_tool(SimpleNamespace(manager=SimpleNamespace(tasks={}), task_id='fixture'))
        self.tools[submission.name] = submission

    def test_every_business_tool_forbids_unknown_fields_and_coercion(self):
        self.assertIn('practice_records', self.tools)
        self.assertIn('submit_task_result', self.tools)
        self.assertNotIn('check_task', self.tools)
        for name, tool in self.tools.items():
            with self.subTest(tool=name):
                schema = tool.get_input_schema()
                self.assertIs(schema.model_config.get('strict'), True)
                self.assertEqual(schema.model_json_schema().get('additionalProperties'), False)

    def test_invalid_arguments_never_reach_tool_body(self):
        cases = [
            ('list_notes', {'surprise': True}, 'surprise'),
            ('read_note', {'note_id': ''}, 'note_id'),
            ('search_notes', {'query': '   '}, 'query'),
            ('study_plan', {'action': 'read', 'expected_revision': '1'}, 'expected_revision'),
            ('study_plan', {'action': 'read', 'stage_index': -1}, 'stage_index'),
            ('practice_records', {'action': 'list', 'limit': 0}, 'limit'),
            ('learning_records', {'action': 'list', 'latest_only': 'false'}, 'latest_only'),
            ('learning_records', {'action': 'list', 'offset': -1}, 'offset'),
            ('document_read', {'filename': 'a.txt', 'start': '0'}, 'start'),
            ('record_search', {'resource_type': 'learning_record', 'query': 'x', 'limit': 11}, 'limit'),
            ('document_formula_read', {'document_id': 'x', 'page': 1, 'bbox': [0, 0, 1]}, 'bbox'),
            ('practice_records', {'action': 'list', 'score': float('nan')}, 'score'),
            ('practice_records', {'action': 'list', 'topics_exact': ['']}, 'topics_exact[0]'),
            ('practice_records', {'action': 'list', 'topics_exact': []}, 'topics_exact'),
            ('document_formula_read', {'document_id': 'x', 'page': 1, 'bbox': [3, 0, 1, 20]}, 'bbox'),
            ('document_formula_read', {'document_id': 'x', 'page': 1, 'bbox': [False, 0, 1, 20]}, 'bbox[0]'),
        ]
        for name, args, path in cases:
            with self.subTest(tool=name, args=args):
                with self.assertRaises(ValidationError) as caught:
                    self.tools[name].invoke(args)
                fields = tool_error(caught.exception)['error']['fields']
                self.assertIn(path, [f['path'] for f in fields])

    def test_legal_shapes_survive_validation(self):
        cases = [
            ('list_notes', {}),
            ('write_note', {'action': 'update', 'title': '', 'content': '新正文', 'operation_key': 'update'}),
            ('practice_records', {'action': 'list', 'limit': 20, 'offset': 0}),
            ('study_plan', {'action': 'create', 'stages': [{'title': '对象', 'source_note_ids': ['a', 'b']}]}),
            ('document_formula_read', {'document_id': 'x', 'page': 1, 'bbox': [0, 0, 12.5, 20]}),
        ]
        for name, args in cases:
            with self.subTest(tool=name):
                self.tools[name].get_input_schema().model_validate(args)

    def test_nested_document_and_gap_objects_are_closed(self):
        cases = [
            ('document_analysis_submit', {'document_id': 'd', 'version': 'v', 'findings': [
                {'topic': 't', 'summary': 's', 'section_ids': {'item': ['s1']}}]}, 'findings[0].section_ids'),
            ('document_analysis_submit', {'document_id': 'd', 'version': 'v', 'findings': [
                {'topic': 't', 'summary': 's', 'section_ids': ['s1'], 'invented': True}]}, 'findings[0].invented'),
            ('submit_task_result', {'summary': 's', 'completion': 'partial', 'gaps': [
                {'description': 'd', 'arguments': [], 'owner': 'fake'}]}, 'gaps[0].arguments'),
            ('submit_task_result', {'summary': 's', 'completion': 'partial', 'gaps': [
                {'description': 'd', 'arguments': {'x': object()}}]}, 'gaps[0].arguments.x'),
        ]
        for name, args, path in cases:
            with self.subTest(tool=name, path=path):
                with self.assertRaises(ValidationError) as caught:
                    self.tools[name].get_input_schema().model_validate(args)
                self.assertIn(path, [f['path'] for f in tool_error(caught.exception)['error']['fields']])

    def test_model_receives_bounds_and_nested_shape(self):
        from langchain_core.utils.function_calling import convert_to_openai_tool
        schema = convert_to_openai_tool(self.tools['practice_records'])['function']['parameters']
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(schema['properties']['limit']['maximum'], 100)
        self.assertEqual(schema['properties']['topic']['maxLength'], 200)
        from agent_core.tool_catalog import specialist_tools
        tool = specialist_tools([self.tools['record_search']], 'learning')[0]
        self.assertTrue(tool.args_schema.model_config['strict'])
        with self.assertRaises(ValidationError):
            tool.args_schema.model_validate({'resource_type': 'practice_archive'})

    def test_direct_invalid_write_does_not_call_repository(self):
        from agent_core.tool_contracts import tool
        save = Mock()
        @tool
        def write_example(count: int) -> dict:
            """Test a write boundary."""
            save(count)
            return {'saved': True}
        for value in ('1', True, 1.5):
            with self.assertRaises(ValidationError):
                write_example.invoke({'count': value})
        save.assert_not_called()
        write_example.invoke({'count': 1})
        save.assert_called_once_with(1)

    def test_legacy_search_uses_full_arguments_and_safe_feedback(self):
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from web_search_service import answer_with_optional_search
        backend = Mock()
        model = Mock()
        model.bind_tools.return_value.invoke.return_value = AIMessage(content='', tool_calls=[{
            'name': 'web_search', 'id': 'legacy', 'args': {'query': 'Python', 'unknown': 'SECRET'}}])
        model.invoke.return_value = AIMessage(content='输入有误')
        answer_with_optional_search(model, [HumanMessage(content='搜索Python')], backend)
        backend.search.assert_not_called()
        feedback = next(m.content for m in model.invoke.call_args.args[0] if isinstance(m, ToolMessage))
        self.assertIn('unknown', feedback)
        self.assertNotIn('SECRET', feedback)


class AsyncContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_loop_returns_field_paths(self):
        import json
        from langchain_core.messages import ToolMessage
        from learning_eval.tests.test_identifier_recovery import DispatchIdentifierTests, call
        case = DispatchIdentifierTests()
        _, model, events = await case.run_script([[call('cancel_task', {'task_id': {'item': 'SECRET'}}, 'bad')]])
        feedback = json.loads(next(m.content for m in model.seen[1] if isinstance(m, ToolMessage)))
        self.assertEqual(feedback['code'], 'invalid_parameters')
        self.assertEqual(feedback['fields'][0]['path'], 'task_id')
        self.assertNotIn('SECRET', json.dumps(feedback))

    async def test_supervisor_invalid_parameters_do_not_dispatch(self):
        from agent_core.coordination import manager_tools
        manager = SimpleNamespace(start=Mock(), task_threads=None)
        tool = next(t for t in manager_tools(manager) if t.name == 'start_task')
        with self.assertRaises(ValidationError):
            await tool.ainvoke({'agent': 'learning', 'task': 'x', 'key': {'item': 'x'}})
        manager.start.assert_not_called()

    async def test_subagent_gets_safe_field_feedback_before_handler(self):
        from agent_core.agents import ScopedTools
        from agent_core.tool_contracts import tool
        from unittest.mock import AsyncMock
        @tool
        def probe(count: int) -> dict:
            """Test contract feedback."""
            raise AssertionError('must not execute')
        scope = ScopedTools([probe], SimpleNamespace(tasks={}, log=lambda *a, **k: None), 't')
        handler = AsyncMock()
        request = SimpleNamespace(tool_call={'name': 'probe', 'id': 'x', 'args': {'count': 'SECRET'}})
        result = await scope.awrap_tool_call(request, handler)
        handler.assert_not_awaited()
        self.assertEqual(result.status, 'error')
        self.assertIn('count', result.content)
        self.assertNotIn('SECRET', result.content)


if __name__ == '__main__':
    unittest.main()
