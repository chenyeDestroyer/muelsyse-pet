"""编号命名空间及读取目标恢复：脚本模型，真实工具/临时存储，不调用远端模型。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from langchain_core.messages import AIMessage, ToolMessage

from agent_core.agents import ScopedTools
from agent_core.completion import unresolved_errors
from agent_core.coordination import TaskManager, _run_supervisor, manager_tools
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.test_tool_protocol import ScriptedModel, call

TEST_ROOT = Path(__file__).resolve().parents[1] / 'reports'


def temporary():
    TEST_ROOT.mkdir(exist_ok=True)
    return TemporaryDirectory(dir=TEST_ROOT)


class DispatchIdentifierTests(unittest.IsolatedAsyncioTestCase):
    async def run_script(self, calls):
        with temporary() as folder:
            events = []
            manager = TaskManager(Path(folder), on_event=events.append)
            manager.tasks = {
                'current-task': {'task_id': 'current-task', 'request_id': 'current-request',
                    'agent': 'research', 'task': '读取当前资料', 'status': 'success',
                    'result': {'status': 'completed', 'write_errors': []}},
                'old-task': {'task_id': 'old-task', 'request_id': 'previous-request',
                    'agent': 'learning', 'task': 'OLD-PRIVATE', 'status': 'success',
                    'result': {'status': 'completed', 'write_errors': []}},
            }
            model = ScriptedModel(replies=[*[AIMessage(content='', tool_calls=batch) for batch in calls],
                                            AIMessage(content='已按真实回执核对。'),
                                            AIMessage(content='已按真实回执核对。')])
            result = await _run_supervisor(model, manager, '核对当前任务', request_id='current-request')
            return result, model, events


    async def test_lookup_is_hidden_and_rejection_does_not_block(self):
        result, model, events = await self.run_script([[call('check_task', {'task_id':'note-id'}, 'bad')]])
        payload=json.loads(next(m.content for m in model.seen[1] if isinstance(m,ToolMessage)))
        self.assertEqual(payload['code'],'tool_unavailable')
        self.assertEqual(result['status'],'completed')
        self.assertNotIn('OLD-PRIVATE',json.dumps(payload))
        self.assertFalse(any(e['event']=='dispatch_repair_requested' for e in events))

    async def test_current_task_lookup_still_checks_request_ownership(self):
        from agent_core.dispatch_recovery import current_task, TaskReferenceError
        manager=SimpleNamespace(request_id='now',tasks={'old':{'task_id':'old','request_id':'before'}})
        with self.assertRaises(TaskReferenceError): current_task(manager,'old')
        self.assertEqual(TaskReferenceError().feedback(manager)['current_task_ids'],[])

    async def test_invalid_cancel_does_not_modify_historical_task(self):
        with temporary() as folder:
            manager=TaskManager(Path(folder)); manager.tasks['old']={'task_id':'old','request_id':'previous','status':'success'}
            tool=next(t for t in manager_tools(manager) if t.name=='cancel_task')
            with self.assertRaises(ValueError): await tool.ainvoke({'task_id':'old'})
            self.assertNotIn('explicit_cancel',manager.tasks['old'])

    async def test_multiple_wrong_lookups_remain_diagnostic_not_obligations(self):
        result, _, events=await self.run_script([[call('check_task',{'task_id':'note-a'},'a'),call('check_task',{'task_id':'job-b'},'b')]])
        self.assertEqual(result['status'],'completed')
        self.assertEqual(sum(e['event']=='dispatch_rejected' for e in events),2)

    async def test_retry_of_cannot_reenable_hidden_lookup(self):
        result, _, events=await self.run_script([[call('check_task',{'task_id':'current-task','retry_of':['old']},'guess')]])
        self.assertEqual(result['status'],'completed')
        self.assertFalse(any(e['event']=='dispatch_recovered' for e in events))


if __name__ == "__main__": unittest.main()
