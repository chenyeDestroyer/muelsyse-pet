"""预期否定结果与真实故障分离；实际工具、临时仓库，模型为离线脚本。"""
import inspect
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage

from agent_core.agents import ScopedTools
from agent_core.completion import unresolved_errors
from agent_core.coordination import TaskManager, manager_tools, _run_supervisor
from agent_core.tools import build_tools
from agent_core.tool_policy import result_failure
from companion_harness.document_errors import DocumentError
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.test_tool_protocol import ScriptedModel, call

REPORTS = Path(__file__).resolve().parents[1] / 'reports'


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=REPORTS); self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')
        self.ws.notes.root.mkdir(exist_ok=True)
        self.events = []
        self.scope = ScopedTools([], SimpleNamespace(workspace=self.ws, tasks={},
            log=lambda event, **data: self.events.append({'event': event, **data})), 'lane')

    def test_missing_note_is_scoped_empty_result(self):
        tool = next(t for t in build_tools(self.ws)['research'] if t.name == 'read_note')
        result = tool.invoke({'note_id': 'missing'})
        self.assertEqual(result['query_status'], 'empty')
        self.assertEqual(result['reason_code'], 'note_not_found')
        self.assertNotIn('content', result)

    def test_invalid_reference_does_not_become_repair_obligation(self):
        self.scope._tool_outcome(call('read_note', {'note_id': 'bad'}, 'invalid'), True,
            DocumentError('invalid_reference', '编号无效', execution_state='not_started').as_tool_error())
        self.assertFalse(unresolved_errors(self.scope, '该编号无效，当前未读取正文。'))

    def test_access_denial_is_observation_not_system_fault(self):
        self.scope._tool_outcome(call('record_search', {'resource_type': 'practice_attempt'}, 'denied'), True,
            DocumentError('record_role_mismatch', '当前角色不允许', required_owner='practice',
                          execution_state='not_started').as_tool_error())
        self.assertFalse(unresolved_errors(self.scope, '本次角色无权查询，已说明限制。'))

    def test_real_execution_fault_remains_blocking(self):
        self.scope._tool_outcome(call('read_note', {'note_id': 'real'}, 'broken'), True,
            {'ok': False, 'error': {'code': 'tool_execution_failed'}, 'execution_state': 'unknown'})
        self.assertTrue(unresolved_errors(self.scope, '无法查询，不能说不存在。'))

    def test_unavailable_service_is_not_execution_failure(self):
        message = ToolMessage(content=json.dumps({'query_status': 'unavailable', 'available': False,
            'reason_code': 'service_not_configured'}), tool_call_id='off')
        self.assertFalse(result_failure(message)[0])

    def test_unknown_write_still_blocks(self):
        self.scope._tool_outcome(call('write_note', {'action': 'create', 'operation_key': 'k'}, 'unknown'), True,
            {'ok': False, 'execution_state': 'unknown', 'error': {'code': 'tool_execution_failed'}})
        self.scope._write_outcome(call('write_note', {'action': 'create', 'operation_key': 'k'}, 'unknown'), True)
        self.assertTrue(unresolved_errors(self.scope, '写入结果无法确认。'))

    def test_not_found_does_not_reclassify_disk_failure_as_empty(self):
        tool = next(t for t in build_tools(self.ws)['research'] if t.name == 'read_note')
        with patch.object(self.ws, 'read_note', side_effect=PermissionError('disk failure')):
            with self.assertRaises(PermissionError): tool.invoke({'note_id': 'real'})


class MenuTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=REPORTS); self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')

    def test_main_does_not_expose_check_task(self):
        self.assertNotIn('check_task', [t.name for t in manager_tools(TaskManager(Path(self.tmp.name)/'events'))])

    def test_unconfigured_network_and_vision_hidden(self):
        from agent_core.tool_catalog import build_tool_catalog
        groups = build_tool_catalog(self.ws, web=False, vision=False)
        names = {t.name for ts in groups.values() for t in ts}
        self.assertNotIn('web_search', names)
        self.assertNotIn('inspect_image', names)

    def test_task_scope_filters_names_and_action_schema(self):
        import agent_core.tool_catalog as catalog
        selector = getattr(catalog, 'task_tools', None)
        self.assertTrue(callable(selector), '需要任务级工具选择器')
        tools = build_tools(self.ws)['learning']
        narrowed = selector(tools, 'learning', [{'name': 'learning_records', 'actions': ['list', 'read']}])
        self.assertEqual([t.name for t in narrowed], ['learning_records'])
        schema = narrowed[0].get_input_schema()
        self.assertEqual(set(schema.model_json_schema()['properties']['action']['enum']), {'list', 'read'})
        with self.assertRaises(ValueError): schema.model_validate({'action': 'record', 'topic': 'x'})

    def test_scope_cannot_grant_another_roles_tool(self):
        import agent_core.tool_catalog as catalog
        selector = getattr(catalog, 'task_tools', None)
        self.assertTrue(callable(selector))
        with self.assertRaises(ValueError):
            selector(build_tools(self.ws)['practice'], 'practice', [{'name': 'write_note', 'actions': ['create']}])


class SupervisorOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_hallucinated_lookup_does_not_require_repair_call(self):
        with TemporaryDirectory(dir=REPORTS) as folder:
            manager = TaskManager(Path(folder)); events = []; manager.on_event = events.append
            model = ScriptedModel(replies=[AIMessage(content='', tool_calls=[
                call('check_task', {'task_id': 'old-note-id'}, 'old-lookup')]),
                AIMessage(content='当前接口不提供该查询，不能据此声称旧任务已完成。')])
            result = await _run_supervisor(model, manager, '解释当前可用的任务信息。')
            self.assertEqual(result['status'], 'completed', result)
            self.assertFalse(any(e['event'] == 'dispatch_repair_requested' for e in events))


class ReceiptOrderTests(unittest.TestCase):
    def test_receipts_use_execution_order_not_call_id_sort(self):
        from agent_core.durable import DurableContext
        records=[('a', {'name':'read_note','receipt_order':2,'message':{'data':{'status':'error'}}}),
                 ('z', {'name':'read_note','receipt_order':1,'message':{'data':{'status':'success'}}})]
        context=SimpleNamespace(store=SimpleNamespace(items=lambda *args: records),job_id='job')
        self.assertEqual([r['receipt_order'] for r in DurableContext.lane_receipts(context,'lane')], [1,2])

    def test_legacy_unknown_order_does_not_let_success_hide_failure(self):
        from agent_core.durable import DurableContext
        from langchain_core.messages import messages_to_dict
        bad={'name':'read_note','message':messages_to_dict([ToolMessage(content='error',tool_call_id='bad',status='error')])[0]}
        good={'name':'read_note','message':messages_to_dict([ToolMessage(content='ok',tool_call_id='good')])[0]}
        context=SimpleNamespace(store=SimpleNamespace(items=lambda *args:[('a',bad),('z',good)]),job_id='job')
        self.assertEqual(DurableContext.lane_receipts(context,'lane'), [good,bad])


class ResourceOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_numeric_score_string_is_repaired_before_real_assessment(self):
        from agent_core.context import TurnContext, bind_turn
        with TemporaryDirectory(dir=REPORTS) as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t')
            ws.conversation.add_user('t','请出题','q')
            receipt=ws.workflow.create(TurnContext('u','t','q','请出题'),topic='self',question='self 指谁？',
                reference_answer='当前实例',operation_key='q',mode='standalone')
            ws.conversation.add_user('t','指类本身','a')
            events=[]; tools=build_tools(ws)['practice']; lookup={t.name:t for t in tools}
            scope=ScopedTools(tools,SimpleNamespace(tasks={},workspace=ws,log=lambda event,**kw:events.append(event)),'test',actor='practice')
            class Request:
                def __init__(self,c): self.tool_call=c
                def override(self,**kw): return Request(kw['tool_call'])
            async def handler(req):
                value=await lookup['practice_records'].ainvoke(req.tool_call['args'])
                return ToolMessage(content=json.dumps(value),tool_call_id=req.tool_call['id'])
            args={'action':'assess','archive_id':receipt['archive_id'],'score':'10',
                  'feedback':'self 指当前实例','verdict':'incorrect'}
            with bind_turn(TurnContext('u','t','a','指类本身')):
                result=await scope.awrap_tool_call(Request(call('practice_records',args,'assess')),handler)
            self.assertEqual(json.loads(result.content)['assessment']['score'],10.0)
            self.assertEqual(len(ws.workflow.read(receipt['archive_id'])['attempts']),1)
            self.assertIn('tool_argument_normalized',events)

    async def test_missing_business_records_are_factual_negatives(self):
        from agent_core.tool_catalog import union_tools
        with TemporaryDirectory(dir=REPORTS) as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t')
            tools=union_tools(build_tools(ws));lookup={t.name:t for t in tools}
            manager=SimpleNamespace(tasks={},workspace=ws,log=lambda *a,**k:None)
            scope=ScopedTools(tools,manager,'records')
            for i,(name,args) in enumerate([
                ('practice_records',{'action':'read','archive_id':'absent'}),
                ('practice_records',{'action':'read','record_type':'attempts','attempt_id':'absent'}),
                ('learning_records',{'action':'read','record_id':999}),
                ('study_plan',{'action':'read','plan_id':'absent'}),
                ('learning_progress',{'action':'read','event_id':'absent'})]):
                with self.subTest(tool=name,args=args):
                    async def handler(req):
                        value=await lookup[req.tool_call['name']].ainvoke(req.tool_call['args'])
                        return ToolMessage(content=json.dumps(value),tool_call_id=req.tool_call['id'])
                    request=SimpleNamespace(tool_call=call(name,args,str(i)))
                    await scope.awrap_tool_call(request,handler)
                    self.assertIn(scope.operation_outcomes[str(i)]['outcome'],('not_found','invalid_reference'))
                    self.assertFalse(unresolved_errors(scope,'当前范围没有读取到指定记录。'))

    async def test_arbitrary_keyerror_and_sqlite_failure_remain_real_faults(self):
        import sqlite3
        for error in (KeyError('programming bug'),sqlite3.OperationalError('database failed')):
            with self.subTest(error=type(error).__name__), TemporaryDirectory(dir=REPORTS) as folder:
                ws=ProjectWorkspace(Path(folder),'u','p','t')
                tools=build_tools(ws)['practice'];lookup={t.name:t for t in tools}
                scope=ScopedTools(tools,SimpleNamespace(tasks={},workspace=ws,log=lambda *a,**k:None),'fault')
                async def handler(req):
                    return await lookup[req.tool_call['name']].ainvoke(req.tool_call['args'])
                with patch.object(ws.workflow,'read',side_effect=error):
                    await scope.awrap_tool_call(SimpleNamespace(tool_call=call('practice_records',
                        {'action':'read','archive_id':'real'},'broken')),handler)
                self.assertTrue(unresolved_errors(scope,'读取故障。'))
                self.assertEqual(scope.operation_outcomes['broken']['outcome'],'fault')

    async def test_missing_reference_does_not_prove_no_write_side_effects(self):
        from agent_core.tool_outcomes import classify
        from resource_errors import MissingRecordError
        outcome=classify(call('write_note',{'action':'create'},'write'),
                         MissingRecordError('引用未命中').as_tool_error(),True)
        self.assertEqual(outcome['outcome'],'unknown_write')
        self.assertTrue(outcome['blocks_completion'])


class DeclaredRejectionTests(unittest.IsolatedAsyncioTestCase):
    async def check_error(self,error,name='study_plan',args=None):
        scope=ScopedTools([SimpleNamespace(name=name)],
            SimpleNamespace(tasks={},log=lambda *a,**k:None),'plan')
        async def handler(request):raise error
        await scope.awrap_tool_call(SimpleNamespace(tool_call=call(name,
            args or {'action':'confirm','plan_id':'p','operation_key':'confirm'},'rejected')),handler)
        return scope

    async def test_typed_plan_precondition_does_not_require_compensation(self):
        from agent_core.plan_schema import PlanValidationError
        for code in ('stale_plan','question_pending','plan_not_requested'):
            with self.subTest(code=code):
                scope=await self.check_error(PlanValidationError(code,'明确写前拒绝','plan_id'))
                self.assertFalse(unresolved_errors(scope,'当前前提不足，未保存。'))
                self.assertEqual(scope.operation_outcomes['rejected']['outcome'],'rejected')
        from agent_core.practice_errors import PracticeValidationError
        from agent_core.tool_outcomes import classify
        for code in ('invalid_mode','plan_changed','operation_key_conflict'):
            with self.subTest(practice_code=code):
                self.assertEqual(classify(call('practice_records',{'action':'create'},'structured'),
                    {'ok':False,'error':{'code':code}},True)['outcome'],'rejected')
                scope=await self.check_error(PracticeValidationError(code,'原子事务写入前拒绝'),
                    'practice_records',{'action':'create','operation_key':'k'})
                self.assertFalse(unresolved_errors(scope,'条件不足，尚未保存。'))
                self.assertEqual(scope.operation_outcomes['rejected']['outcome'],'rejected')

    async def test_arbitrary_valueerror_is_not_a_declared_precondition(self):
        scope=await self.check_error(ValueError('unexpected programming error'))
        self.assertTrue(unresolved_errors(scope,'执行异常，需要核对写入。'))
        self.assertEqual(scope.operation_outcomes['rejected']['outcome'],'unknown_write')


class ExecutionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_internal_validation_is_fault_for_read_and_unknown_for_write(self):
        from pydantic import BaseModel,ConfigDict
        class Internal(BaseModel):
            model_config=ConfigDict(strict=True)
            count:int
        for name,args,expected in [('read_note',{'note_id':'real'},'fault'),
                                   ('document_write',{'filename':'x.md','content':'body','operation_key':'k'},'unknown_write')]:
            with self.subTest(tool=name):
                scope=ScopedTools([SimpleNamespace(name=name)],SimpleNamespace(tasks={},log=lambda *a,**k:None),'boundary')
                async def handler(request):Internal(count='internal-invalid-data')
                result=await scope.awrap_tool_call(SimpleNamespace(tool_call=call(name,args,'inside')),handler)
                self.assertEqual(json.loads(result.content)['execution_state'],'unknown')
                self.assertEqual(scope.operation_outcomes['inside']['outcome'],expected)
                self.assertTrue(unresolved_errors(scope,'执行故障，尚未确认。'))

    async def test_invalid_parameters_without_execution_proof_does_not_waive_write(self):
        from agent_core.tool_outcomes import classify
        from agent_core.tool_policy import known_rejection
        payload={'ok':False,'error':{'code':'invalid_parameters'},'execution_state':'unknown'}
        self.assertFalse(known_rejection('document_write',payload=payload))
        self.assertEqual(classify(call('document_write',{},'inside'),payload,True)['outcome'],'unknown_write')


if __name__ == '__main__': unittest.main()
