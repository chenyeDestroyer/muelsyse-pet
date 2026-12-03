"""编号恢复的真实工具、SQLite重建、崩溃窗口及全循环故障注入；无远程模型。"""
from dataclasses import dataclass, replace
import json
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest

from langchain_core.messages import AIMessage, ToolMessage, SystemMessage, HumanMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_core.agents import ScopedTools, make_runner
from agent_core.completion import unresolved_errors
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from agent_core.coordination import TaskManager, _run_supervisor, manager_tools
from agent_core.tools import build_tools
from companion_harness.request_pipeline import run_turn
from companion_harness.jobs import JobStore
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.test_identifier_recovery import temporary
from learning_eval.tests.test_tool_protocol import ScriptedModel, call


@dataclass
class Request:
    tool_call: dict

    def override(self, **kwargs):
        return replace(self, **kwargs)


class ReaderRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = temporary(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = ProjectWorkspace(self.root/'workspace', 'u', 'p', 't')
        self.asset = self.ws.import_attachment('统计.csv', b'a,b\n1,2\n')
        self.events = []
        self.manager = SimpleNamespace(workspace=self.ws, tasks={},
            log=lambda event, **data: self.events.append({'event': event, **data}))
        self.tools = build_tools(self.ws)['research']
        from companion_harness.tools import build_extra_tools
        self.tools += [t for t in build_extra_tools(self.ws)['research'] if t.name == 'document_read']
        self.scope = ScopedTools(self.tools, self.manager, 'lane')

    async def execute(self, name, identifier, scope=None, tool='read_attachment', file_ref=False):
        request = Request(call(tool, {'file_ref' if file_ref else 'filename': name}, identifier))
        async def handler(request):
            selected = next(t for t in self.tools if t.name == tool)
            payload = await selected.ainvoke(request.tool_call['args'])
            return ToolMessage(content=json.dumps(payload, ensure_ascii=False), tool_call_id=identifier)
        return await (scope or self.scope).awrap_tool_call(request, handler)

    def durable(self):
        store = JobStore(self.root/'jobs.sqlite', 'u')
        job = store.create('s', 'p', 't', '读取附件', 'origin')
        claim = store.claim(job['job_id'], 's', job['revision'], 'attempt')
        self.addCleanup(claim.close)
        durable = DurableContext(claim, RunControl()); durable.configure(self.ws, {'fixture': 'read'})
        with durable.bind(): scope = ScopedTools(self.tools, self.manager, 'lane')
        return durable, scope


    async def test_real_wrong_name_then_actual_read_preserves_both_outcomes(self):
        empty=await self.execute('缺失数据.csv','wrong')
        self.assertEqual(empty.status,'success')
        self.assertEqual(json.loads(empty.content)['count'],0)
        # An unambiguous registered display name now resolves to the physical attachment.
        actual=await self.execute('统计.csv','actual')
        self.assertEqual(json.loads(actual.content)['content'],'a,b\n1,2\n')
        self.assertFalse(unresolved_errors(self.scope,'实际正文已读；第一次未命中仍留日志'))
        self.assertEqual(self.scope.operation_outcomes['wrong']['outcome'],'empty')
        self.assertEqual(self.scope.operation_outcomes['actual']['outcome'],'found')
        self.assertFalse(self.scope.recovered_errors)

    async def test_invalid_file_ref_field_is_observation(self):
        await self.execute(self.asset['filename'],'bad-field',tool='document_read',file_ref=True)
        self.assertFalse(self.scope.tool_errors)
        self.assertEqual(self.scope.operation_outcomes['bad-field']['outcome'],'invalid_reference')

    async def test_same_original_name_does_not_automatically_open_any_file(self):
        self.ws.import_attachment('统计.csv',b'other')
        failed=await self.execute('统计.csv','ambiguous')
        self.assertEqual(failed.status,'error')
        self.assertFalse(self.scope.receipts)
        self.assertEqual(self.scope.operation_outcomes['ambiguous']['outcome'],'invalid_reference')
        self.assertNotIn('other',failed.content)

    async def test_durable_expected_rejection_remains_nonblocking(self):
        durable, scope=self.durable()
        await self.execute('缺失数据.csv','z-rejected',scope)
        with durable.bind(): restored=ScopedTools(self.tools,self.manager,'lane')
        self.assertFalse(restored.tool_errors)
        self.assertEqual(restored.operation_outcomes['z-rejected']['outcome'],'empty')
        self.assertIsNone(durable.load('read-recovery:lane'))

    async def test_old_read_recovery_snapshot_cannot_hide_real_fault(self):
        durable, scope=self.durable()
        request=Request(call('read_attachment',{'filename':self.asset['filename']},'fault'))
        async def broken(_): raise RuntimeError('storage unavailable')
        await scope.awrap_tool_call(request,broken)
        durable.save('read-recovery:lane',{'version':2,'errors':{},'failures':{},'calls':{},'recovered':[]})
        with durable.bind(): restored=ScopedTools(self.tools,self.manager,'lane')
        self.assertTrue(restored.tool_errors)

    async def test_new_failure_after_success_survives_restart_in_actual_order(self):
        durable, scope=self.durable()
        await self.execute(self.asset['filename'],'z-success',scope)
        request=Request(call('read_attachment',{'filename':self.asset['filename']},'a-fault'))
        async def broken(_): raise RuntimeError('storage unavailable')
        await scope.awrap_tool_call(request,broken)
        with durable.bind(): restored=ScopedTools(self.tools,self.manager,'lane')
        self.assertTrue(restored.tool_errors)
        self.assertEqual(restored.operation_outcomes['a-fault']['outcome'],'fault')

    async def test_fresh_same_target_success_can_complete_after_fault(self):
        durable, scope=self.durable()
        request=Request(call('read_attachment',{'filename':self.asset['filename']},'z-fault'))
        async def broken(_): raise RuntimeError('storage unavailable')
        await scope.awrap_tool_call(request,broken)
        await self.execute(self.asset['filename'],'a-success',scope)
        self.assertFalse(scope.tool_errors)
        with durable.bind(): restored=ScopedTools(self.tools,self.manager,'lane')
        self.assertFalse(restored.tool_errors)
        self.assertEqual(restored.operation_outcomes['z-fault']['outcome'],'fault')


if __name__ == "__main__": unittest.main()
