"""真实练习仓库与持久化回执的错误恢复；不调用模型、不使用正式用户数据。"""
import copy
from dataclasses import dataclass, replace
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from langchain_core.messages import ToolMessage

from agent_core.agents import ScopedTools
from agent_core.completion import unresolved_errors
from agent_core.context import TurnContext, bind_turn
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from agent_core.tools import build_tools
from companion_harness.jobs import JobStore
from companion_harness.workspace import ProjectWorkspace


@dataclass
class Request:
    tool_call: dict

    def override(self, **kwargs):
        return replace(self, **kwargs)


class WriteRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = ProjectWorkspace(self.root / 'workspace', 'test-user', 'test-project', 'test-thread')
        self.text = '保存一道摄影曝光的独立练习，不要创建学习计划。'
        self.ws.conversation.add_user(self.ws.thread_id, self.text, 'origin')
        self.turn = TurnContext(self.ws.user_id, self.ws.thread_id, 'origin', self.text)
        self.tool = next(t for t in build_tools(self.ws)['practice'] if t.name == 'practice_records')
        self.events = []
        self.manager = SimpleNamespace(workspace=self.ws, tasks={},
            log=lambda event, **data: self.events.append({'event': event, **data}))
        self.scope = ScopedTools([self.tool], self.manager, 'T', actor='practice')

    def request(self, identifier='first', **changes):
        return Request({'name': 'practice_records', 'id': identifier, 'type': 'tool_call', 'args': {
            'action': 'create', 'operation_key': 'exposure-one', 'mode': 'standalone',
            'question': '快门从1/100秒改成1/50秒，进光量如何变化？', **changes}})

    async def handler(self, request):
        result = self.tool.invoke(request.tool_call['args'])
        return ToolMessage(content=json.dumps(result, ensure_ascii=False), tool_call_id=request.tool_call['id'])

    async def execute(self, request, scope=None, handler=None):
        with bind_turn(self.turn):
            return await (scope or self.scope).awrap_tool_call(request, handler or self.handler)

    def count(self):
        with self.ws.practice._connect() as db:
            return db.execute('SELECT COUNT(*) FROM practice_archives WHERE user_id=?', (self.ws.user_id,)).fetchone()[0]

    def durable(self):
        store = JobStore(self.root / 'jobs.sqlite', self.ws.user_id)
        job = store.create('session', self.ws.project_id, self.ws.thread_id, self.text, 'origin')
        claim = store.claim(job['job_id'], 'session', job['revision'], 'attempt')
        self.addCleanup(claim.close)
        context = DurableContext(claim, RunControl())
        context.configure(self.ws, {'fixture': 'write-repair'})
        with context.bind():
            scope = ScopedTools([self.tool], self.manager, 'T', actor='practice')
        return context, scope

    async def test_missing_topic_then_real_saved_receipt_completes(self):
        failed = await self.execute(self.request())
        self.assertEqual(failed.status, 'error')
        self.assertEqual(self.count(), 0)
        fixed = await self.execute(self.request('second', topic='摄影曝光', reference_answer='进光量约为原来的两倍。'))
        self.assertTrue(json.loads(fixed.content)['saved'])
        self.assertEqual(self.count(), 1)
        self.assertEqual(unresolved_errors(self.scope, '已保存'), [])
        repaired = [e for e in self.events if e['event'] == 'tool_recovered']
        self.assertEqual(repaired, [])
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')
        self.assertEqual(self.scope.operation_outcomes['second']['outcome'], 'saved')
        self.assertTrue(any(e['event'] == 'tool_rejected' for e in self.events))

    async def test_whitespace_topic_is_repaired(self):
        await self.execute(self.request(topic='   '))
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(unresolved_errors(self.scope, '已保存'))

    async def test_topic_rejection_identifies_field_and_preserves_logical_operation(self):
        result = await self.execute(self.request())
        error = json.loads(result.content)['error']
        self.assertEqual(error['field'], 'topic')
        self.assertIn('尚未写入', error['message'])
        self.assertIn('保留原 operation_key', error['message'])
        self.assertIn('question', error['message'])

    async def test_overlong_topic_is_repaired(self):
        await self.execute(self.request(topic='摄' * 201))
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(unresolved_errors(self.scope, '已保存'))

    async def test_other_operation_cannot_repair(self):
        await self.execute(self.request())
        await self.execute(self.request('other', topic='摄影曝光', operation_key='different'))
        self.assertFalse(unresolved_errors(self.scope, '已保存另一项；第一次写前拒绝仍留在事实记录。'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')

    async def test_other_question_with_same_key_cannot_repair(self):
        await self.execute(self.request())
        await self.execute(self.request('other', topic='摄影曝光', question='什么是白平衡？'))
        self.assertFalse(unresolved_errors(self.scope, '已保存另一题'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')

    async def test_other_question_cannot_clear_existing_same_topic_failure(self):
        await self.execute(self.request(topic='摄影曝光', reference_answer=['非文本参数']))
        await self.execute(self.request('other', topic='摄影曝光', question='什么是白平衡？'))
        self.assertFalse(unresolved_errors(self.scope, '已保存另一题'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')

    async def test_same_question_can_still_repair_invalid_reference_type(self):
        await self.execute(self.request(topic='摄影曝光', reference_answer=['非文本参数']))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')
        await self.execute(self.request('fixed', topic='摄影曝光', reference_answer='进光量翻倍。'))
        self.assertEqual(self.count(), 1)
        self.assertFalse(unresolved_errors(self.scope, '同一道题的评分依据已修正并保存'))

    async def test_uncertain_exception_cannot_be_disguised_as_parameter_repair(self):
        async def timeout(_):
            raise TimeoutError('模拟未知写入结果')
        await self.execute(self.request(), handler=timeout)
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertTrue(unresolved_errors(self.scope, '已保存'))
        self.assertFalse(self.scope.recovered_errors)

    async def test_summary_alone_cannot_clear_failed_write(self):
        await self.execute(self.request())
        self.assertFalse(unresolved_errors(self.scope, '全部保存成功了'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')
        self.assertFalse(self.scope.receipts)  # 正文不能把写前拒绝改成已保存成果。
        self.assertEqual(self.count(), 0)

    async def test_other_task_cannot_clear_failure(self):
        await self.execute(self.request())
        other = ScopedTools([self.tool], self.manager, 'other-T', actor='practice')
        await self.execute(self.request('fixed', topic='摄影曝光'), scope=other)
        self.assertFalse(unresolved_errors(self.scope, '旧任务'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')
        self.assertFalse(self.scope.receipts)
        self.assertFalse(unresolved_errors(other, '新任务'))

    async def test_repeated_rejections_repair_without_duplicate_save(self):
        for index in range(30):
            await self.execute(self.request('rejected-' + str(index)))
        for index in range(3):
            await self.execute(self.request('saved-' + str(index), topic='摄影曝光'))
        self.assertEqual(self.count(), 1)
        self.assertFalse(unresolved_errors(self.scope, '已保存'))

    async def test_one_repair_does_not_clear_second_obligation(self):
        await self.execute(self.request())
        await self.execute(self.request('second-error', operation_key='second-operation', question='什么是白平衡？'))
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(self.scope.write_errors)
        self.assertEqual(self.scope.operation_outcomes['second-error']['outcome'], 'rejected')
        self.assertEqual(self.count(), 1)

    async def test_malformed_or_mismatched_receipt_does_not_repair(self):
        for payload in ({'saved': True}, {'saved': 'true', 'archive_id': 'fake'},
                        {'saved': True, 'archive_id': 'fake', 'question': '另一题'}):
            with self.subTest(payload=payload):
                scope = ScopedTools([self.tool], self.manager, 'isolated-T', actor='practice')
                await self.execute(self.request(), scope=scope)
                async def reply(request):
                    return ToolMessage(content=json.dumps(payload), tool_call_id=request.tool_call['id'])
                await self.execute(self.request('fixed', topic='摄影曝光'), scope=scope, handler=reply)
                self.assertTrue(unresolved_errors(scope, '已保存'))

    async def test_durable_reopen_preserves_repair_and_failure_history(self):
        context, scope = self.durable()
        # JobStore按key排序，故意让成功编号排在失败编号前面。
        await self.execute(self.request('z-failed'), scope=scope)
        await self.execute(self.request('a-success', topic='摄影曝光'), scope=scope)
        self.assertFalse(unresolved_errors(scope, '已保存'))
        records = context.lane_receipts('T')
        self.assertEqual(len(records), 2)
        self.assertNotEqual(records[0]['operation_id'], records[1]['operation_id'])
        self.assertEqual({r['original_args']['operation_key'] for r in records}, {'exposure-one'})
        self.assertEqual({r['message']['data']['status'] for r in records}, {'error', 'success'})
        with context.bind():
            restored = ScopedTools([self.tool], self.manager, 'T', actor='practice')
        self.assertFalse(unresolved_errors(restored, '已保存'))
        self.assertFalse(restored.recovered_errors)
        self.assertEqual(restored.operation_outcomes['z-failed']['outcome'], 'rejected')
        self.assertEqual(self.count(), 1)

    async def test_durable_reopen_failure_only_stays_incomplete(self):
        context, scope = self.durable()
        await self.execute(self.request('z-failed'), scope=scope)
        with context.bind():
            restored = ScopedTools([self.tool], self.manager, 'T', actor='practice')
        self.assertFalse(unresolved_errors(restored, '本次创建被拒绝，没有保存成果'))
        self.assertEqual(restored.operation_outcomes['z-failed']['outcome'], 'rejected')
        self.assertEqual(self.count(), 0)

    async def test_structured_rejection_is_recoverable_without_python_exception(self):
        async def rejected(request):
            return ToolMessage(content=json.dumps({'ok': False, 'error': {'code': 'invalid_question'}}),
                               tool_call_id=request.tool_call['id'])
        await self.execute(self.request(), handler=rejected)
        self.assertFalse(unresolved_errors(self.scope, '尚未保存'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(unresolved_errors(self.scope, '已保存'))

    async def test_contradictory_error_receipt_cannot_clear_failure(self):
        await self.execute(self.request())
        async def contradictory(request):
            return ToolMessage(content=json.dumps({'saved': True, 'ok': False, 'archive_id': 'fake',
                'question': request.tool_call['args']['question'], 'mode': 'standalone'}),
                tool_call_id=request.tool_call['id'])
        await self.execute(self.request('fixed', topic='摄影曝光'), handler=contradictory)
        self.assertTrue(unresolved_errors(self.scope, '已保存'))
        self.assertFalse(self.scope.receipts)
        self.assertFalse(self.scope.recovered_errors)

    async def test_long_question_can_repair_topic(self):
        question = '曝' * 12001
        await self.execute(self.request(question=question, topic='题' * 201))
        await self.execute(self.request('fixed', question=question, topic='题' * 200))
        self.assertEqual(self.count(), 1)
        self.assertFalse(unresolved_errors(self.scope, '已保存'))

    async def test_changed_long_question_after_missing_topic_is_not_same_operation(self):
        await self.execute(self.request(question='曝' * 12001))
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(unresolved_errors(self.scope, '已保存另一题'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')

    async def test_empty_original_question_does_not_match_new_question(self):
        await self.execute(self.request(question=''))
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(unresolved_errors(self.scope, '已保存'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')

    async def test_changed_mode_does_not_repair_topic_failure(self):
        await self.execute(self.request(mode='stage'))
        await self.execute(self.request('fixed', topic='摄影曝光'))
        self.assertFalse(unresolved_errors(self.scope, '已保存'))
        self.assertEqual(self.scope.operation_outcomes['first']['outcome'], 'rejected')

    async def test_no_database_schema_change_and_success_replay_is_single_row(self):
        with self.ws.practice._connect() as db:
            before = [tuple(row) for row in db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name')]
        context, scope = self.durable()
        await self.execute(self.request('failed'), scope=scope)
        for index in range(5):
            await self.execute(self.request('save-' + str(index), topic='摄影曝光'), scope=scope)
        with self.ws.practice._connect() as db:
            after = [tuple(row) for row in db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name')]
            count = db.execute('SELECT COUNT(*) FROM lab_workflow_receipts').fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(count, 1)
        self.assertEqual(self.count(), 1)

    async def test_new_job_same_lane_does_not_inherit_old_failure(self):
        context, scope = self.durable()
        await self.execute(self.request('failed'), scope=scope)
        store = context.store
        context.claim.close()  # 模拟旧执行者已退出；同一用户不允许两个执行者同时持锁。
        job = store.create('session', self.ws.project_id, self.ws.thread_id, self.text, 'other-origin')
        claim = store.claim(job['job_id'], 'session', job['revision'], 'other-attempt')
        self.addCleanup(claim.close)
        other = DurableContext(claim, RunControl())
        other.configure(self.ws, {'fixture': 'write-repair'})
        with other.bind():
            clean = ScopedTools([self.tool], self.manager, 'T', actor='practice')
        self.assertFalse(unresolved_errors(clean, '新任务'))
        self.assertFalse(unresolved_errors(scope, '旧任务'))
        self.assertEqual(scope.operation_outcomes['failed']['outcome'], 'rejected')

    async def test_other_user_cannot_read_job_error_records(self):
        context, scope = self.durable()
        await self.execute(self.request('failed'), scope=scope)
        foreign = JobStore(context.store.path, 'different-user')
        self.assertEqual(foreign.items(context.job_id, 'tool:'), [])

    async def test_new_python_process_reconstructs_recovery_from_sqlite(self):
        context, scope = self.durable()
        await self.execute(self.request('z-failure'), scope=scope)
        await self.execute(self.request('a-success', topic='摄影曝光'), scope=scope)
        source = '''import json,sys
from types import SimpleNamespace
from companion_harness.jobs import JobStore
from agent_core.durable import CURRENT_JOB
from agent_core.agents import ScopedTools
from agent_core.completion import unresolved_errors
store=JobStore(sys.argv[1],sys.argv[2])
job_id=sys.argv[3]
durable=SimpleNamespace(lane_receipts=lambda lane:[r for _,r in store.items(job_id,'tool:'+lane+':')])
token=CURRENT_JOB.set(durable)
try:
    scope=ScopedTools([],SimpleNamespace(log=lambda *a,**k:None,tasks={}), 'T', actor='practice')
    print(json.dumps({'errors':unresolved_errors(scope,'saved'),'recovered':scope.recovered_errors}))
finally:CURRENT_JOB.reset(token)
'''
        result = subprocess.run([sys.executable, '-c', source, str(context.store.path),
            self.ws.user_id, context.job_id], text=True, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        restored = json.loads(result.stdout)
        self.assertFalse(restored['errors'])
        self.assertEqual(restored['recovered'], [])


if __name__ == '__main__':
    unittest.main()
