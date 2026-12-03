"""缺口审核和依赖恢复：使用真实调度器、合成证据，不调用付费模型。"""
import asyncio
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from agent_core.coordination import TaskManager
from agent_core.task_gaps import attach_handoff, task_blocks, report_tool


class GapReviewTests(unittest.IsolatedAsyncioTestCase):
    def test_capabilities_follow_role_tools_and_current_skill_registry(self):
        from agent_core.coordination import role_capabilities
        from agent_core.tool_contracts import tool
        import json

        @tool
        def mcp_r_lookup(query: str) -> str:
            """查询测试资料。"""
            return query

        catalog = []
        self.m.skill_runtime = SimpleNamespace(registry=SimpleNamespace(catalog=lambda: catalog))
        self.m.tool_groups = {'research': [mcp_r_lookup], 'learning': []}
        def roles():
            return json.loads(role_capabilities(self.m).split('）：', 1)[1])
        self.assertEqual(roles()['research']['可授权工具'], [{'名称':'mcp_r_lookup','说明':'查询测试资料。'}])
        self.assertEqual(roles()['learning']['可授权工具'], [])
        catalog.append({'name':'lookup-guide', 'description':'定位资料', 'roles':['research']})
        self.assertEqual(roles()['research']['可用技能'][0]['id'], 'lookup-guide')
        self.assertEqual(roles()['learning']['可用技能'], [])

    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.m = TaskManager(Path(self.temp.name))
        self.calls = []
        async def runner(role, task, identifier):
            self.calls.append(identifier)
            return {'status': 'completed', 'summary': '后续交付完成'}
        self.m.runner = runner
        self.m.tool_catalog = {'research': ['read_note'], 'learning': ['write_note']}

    async def asyncTearDown(self):
        await self.m.close()
        self.temp.cleanup()

    def origin(self, errors=None):
        task = {'task_id': 'origin', 'request_id': self.m.request_id, 'agent': 'research',
                'task': '读取笔记', 'expected_output': '返回笔记正文和来源', 'status': 'incomplete',
                'result': {'status': 'incomplete', 'summary': '正文已读取，不能保存计划',
                           'errors': errors or [{'code': 'reported_gap', 'reported_by': 'specialist',
                               'message': '我不能保存计划', 'requirement': '返回笔记正文和来源',
                               'impact': '误以为还需要保存计划'}],
                           'successful_operations': [{'tool_call_id': 'read-1', 'saved': False,
                               'query_status': 'found', 'count': 1,
                               'request': {'tool': 'read_note', 'arguments': {'note_id': 'N1'}}}]}}
        self.m.tasks['origin'] = task
        attach_handoff(self.m, 'origin', task['result'])
        return task

    def review(self, task, **overrides):
        from agent_core.task_gaps import dismiss_irrelevant_gap
        args = dict(gap_id=task['result']['handoff']['gaps'][0]['gap_id'],
                    requirement='返回笔记正文和来源', tool_call_ids=['read-1'],
                    explanation='本次只交付正文和来源，读取已成功；保存计划不在当前委派内。')
        args.update(overrides)
        return dismiss_irrelevant_gap(self.m, **args)

    async def test_review_retains_report_and_unblocks_dependency(self):
        task = self.origin()
        original = copy.deepcopy(task['result']['errors'])
        child = self.m.start('learning', '依据正文继续', 'child', depends_on=['origin'])['task_id']
        await self.m.handles[child]
        self.assertEqual(self.calls, [])
        result = self.review(task)
        await self.m.handles[child]
        self.assertEqual(result['status'], 'not_applicable')
        self.assertEqual(task['status'], 'incomplete')
        self.assertEqual(task['result']['errors'], original)
        self.assertFalse(task_blocks(self.m, task))
        self.assertEqual(self.calls, [child])
        self.assertTrue(self.m.tasks[child]['dependency_history'])

    async def test_unresolved_real_gap_still_blocks(self):
        task = self.origin()
        task['result']['errors'].append({'code': 'tool_failed', 'message': '另一正文未取得'})
        attach_handoff(self.m, 'origin', task['result'])
        self.review(task)
        self.assertTrue(task_blocks(self.m, task))
        with self.assertRaises(ValueError):
            self.m.dependency('origin')

    async def test_scoped_missing_read_is_offered_once_and_does_not_complete_the_task(self):
        from agent_core.dispatch_recovery import replacement_read_reviews
        requested = {'tool':'read_note', 'arguments':{'note_id':'missing-inventory'}}
        origin = self.origin([{'code':'reported_gap', 'reported_by':'specialist',
                               'request':requested, 'message':'未找到库存附页'}])
        exact = {'tool_call_id':'lookup-inventory', 'saved':False, 'request':requested,
                 'query_status':'empty', 'count':0}
        origin['result']['successful_operations'].append(exact)
        gap = origin['result']['handoff']['gaps'][0]
        reviews = replacement_read_reviews(self.m, [origin], set())
        self.assertEqual(reviews, [{'gap_id':gap['gap_id'], 'task_id':'origin',
                                    'basis':'scoped_empty_query', 'successful_operations':[exact]}])
        self.assertTrue(task_blocks(self.m, origin))
        self.assertEqual(replacement_read_reviews(self.m, [origin], {(gap['gap_id'],'origin')}), [])
        for updates in ({'query_status':'unavailable'}, {'count':None}, {'tool_call_id':''},
                        {'request':{'tool':'read_note','arguments':{'note_id':'different'}}}):
            with self.subTest(updates=updates):
                origin['result']['successful_operations'] = [{**exact, **updates}]
                self.assertEqual(replacement_read_reviews(self.m,[origin],set()), [])
        origin['result']['successful_operations'] = [exact]
        origin['result']['write_errors'] = [{'code':'unknown_write_state'}]
        self.assertEqual(replacement_read_reviews(self.m,[origin],set()), [])

    async def test_actual_errors_and_missing_report_cannot_be_dismissed(self):
        for code in ('write_failed', 'unknown_write_state', 'permission_denied', 'tool_failed',
                     'missing_task_report', 'subtask_timeout', 'dependency_not_succeeded'):
            with self.subTest(code=code):
                task = self.origin([{'code': code, 'message': '真实程序错误'}])
                with self.assertRaises(ValueError):
                    self.review(task)

    async def test_wrong_requirement_fake_evidence_empty_and_foreign_rejected(self):
        task = self.origin()
        for values in ({'requirement': '保存计划'}, {'tool_call_ids': ['fake']}, {'explanation': ' '}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.review(task, **values)
        task['result']['successful_operations'][0]['query_status'] = 'empty'
        with self.assertRaises(ValueError):
            self.review(task)
        task['request_id'] = 'foreign'
        with self.assertRaises(ValueError):
            self.review(task)

    async def test_duplicate_review_does_not_repeat_consumer(self):
        task = self.origin()
        child = self.m.start('learning', '继续', 'child', depends_on=['origin'])['task_id']
        await self.m.handles[child]
        self.review(task)
        self.review(task)
        await self.m.handles[child]
        self.assertEqual(self.calls, [child])

    async def test_join_waits_for_other_parent_and_cancel_is_preserved(self):
        task = self.origin()
        self.m.tasks['other'] = {**copy.deepcopy(task), 'task_id': 'other'}
        attach_handoff(self.m, 'other', self.m.tasks['other']['result'])
        child = self.m.start('learning', '继续', 'join', depends_on=['origin', 'other'])['task_id']
        await self.m.handles[child]
        self.review(task)
        self.assertEqual(self.calls, [])
        self.m.cancel(child)
        self.review(self.m.tasks['other'])
        await asyncio.sleep(0)
        self.assertEqual(self.calls, [])

    async def test_explicit_report_requires_requirement_and_impact(self):
        task = self.origin()
        scope = SimpleNamespace(manager=self.m, task_id='origin', submit_allowed=True)
        tool = report_tool(scope)
        common = {'summary': '部分完成', 'completion': 'partial'}
        with self.assertRaises(ValueError):
            tool.invoke({**common, 'gaps': [{'description': '正文缺失'}]})
        result = tool.invoke({**common, 'gaps': [{'description': '另一篇正文缺失',
            'requirement': '返回笔记正文和来源', 'impact': '缺正文无法分析'}]})
        self.assertEqual(result['gaps'][0]['requirement'], task['expected_output'])

    async def test_closed_gap_cannot_be_redelegated(self):
        task = self.origin()
        self.review(task)
        from agent_core.task_gaps import validate_delegation
        with self.assertRaises(ValueError):
            validate_delegation(self.m, 'learning', [task['result']['handoff']['gaps'][0]['gap_id']])

    async def test_real_gap_resolved_with_other_task_evidence_resumes_child(self):
        from agent_core.task_gaps import resolve_with_evidence
        origin = self.origin([{'code': 'reported_gap', 'reported_by': 'specialist',
                              'message': '缺少另一篇正文'}])
        child = self.m.start('learning', '继续', 'child', depends_on=['origin'])['task_id']
        await self.m.handles[child]
        proof = copy.deepcopy(origin['result']['successful_operations'])
        self.m.tasks['provider'] = {'task_id': 'provider', 'request_id': self.m.request_id,
            'agent': 'research', 'status': 'success', 'result': {'successful_operations': proof}}
        resolve_with_evidence(self.m, origin['result']['handoff']['gaps'][0]['gap_id'],
                              'provider', ['read-1'], '另一任务提供所需正文')
        await self.m.handles[child]
        self.assertEqual(self.calls, [child])

    async def test_chain_resumes_once_after_each_parent_finishes(self):
        task = self.origin()
        child = self.m.start('learning', '继续', 'child', depends_on=['origin'])['task_id']
        grandchild = self.m.start('learning', '下一步', 'grandchild', depends_on=[child])['task_id']
        await asyncio.gather(*self.m.handles.values())
        self.review(task)
        await self.m.handles[child]
        await self.m.handles[grandchild]
        self.assertEqual(self.calls, [child, grandchild])

    async def test_saved_side_effect_or_started_task_never_replayed(self):
        for marker in ('execution_started', 'receipt', 'partial'):
            self.m.tasks.clear()
            task = self.origin()
            child = self.m.start('learning', '继续', marker, depends_on=['origin'])['task_id']
            await self.m.handles[child]
            item = self.m.tasks[child]
            if marker == 'execution_started':
                item['execution_started'] = True
            elif marker == 'receipt':
                item['result']['receipts'] = [{'saved': True, 'note_id': 'saved'}]
            else:
                item['partial_result'] = {'summary': '可能已经执行过'}
            self.review(task)
            await asyncio.sleep(0)
        self.assertEqual(self.calls, [])

    async def test_closing_does_not_resume_and_audit_survives_restore(self):
        task = self.origin()
        child = self.m.start('learning', '继续', 'child', depends_on=['origin'])['task_id']
        await self.m.handles[child]
        self.m._closing = True
        self.review(task)
        self.assertEqual(self.calls, [])
        snapshot = {'request_id': self.m.request_id, 'tasks': copy.deepcopy(self.m.tasks), 'keys': {}, 'turns': {}}
        self.m._closing = False
        self.m.restore_durable(SimpleNamespace(fresh_continuation=False, load=lambda *a: snapshot))
        await self.m.handles[child]
        self.assertEqual(self.calls, [child])
        self.assertEqual(self.m.tasks['origin']['status'], 'incomplete')
        self.assertEqual(self.m.tasks['origin']['result']['handoff']['gaps'][0]['status'], 'not_applicable')

    async def test_success_with_actual_errors_and_cross_request_never_ready(self):
        from agent_core.task_dependencies import dependency_ready
        task = self.origin([{'code': 'write_failed'}])
        task['status'] = 'success'
        self.assertFalse(dependency_ready(self.m, task))
        task['result'] = {'status': 'completed', 'errors': []}
        task['request_id'] = 'foreign'
        self.assertFalse(dependency_ready(self.m, task))

    async def test_review_schema_and_old_after_task_id_use_same_gate(self):
        from agent_core.coordination import manager_tools
        task = self.origin()
        self.assertFalse({'resolve_task_gap','dismiss_task_gap'} & {t.name for t in manager_tools(self.m)})
        with self.assertRaises(ValueError):
            self.m.start('learning', '继续', 'old', after_task_id='origin')
        self.m.consumed = {'origin'}  # The supervisor has received the partial handoff.
        child = self.m.start('learning', '继续', 'old', after_task_id='origin')['task_id']
        await self.m.handles[child]
        self.assertEqual(self.calls, [child])

    async def test_tampered_review_or_changed_contract_stays_blocked(self):
        task = self.origin()
        gap = task['result']['handoff']['gaps'][0]
        gap['status'] = 'not_applicable'
        self.assertTrue(task_blocks(self.m, task))
        gap['status'] = 'open'
        self.review(task)
        task['expected_output'] = '另一项交付要求'
        self.assertTrue(task_blocks(self.m, task))

    async def test_supervisor_reviews_and_resumes_predeclared_child(self):
        from agent_core.coordination import run_supervisor_result
        from langchain_core.messages import AIMessage
        m = self.m
        steps = 0
        async def runner(role, text, identifier):
            self.calls.append(identifier)
            if role == 'research':
                return {'status':'incomplete', 'summary':'正文已取得，不会保存计划',
                    'errors':[{'code':'reported_gap', 'reported_by':'specialist',
                               'message':'无法保存计划', 'requirement':'返回正文和来源', 'impact':'误判后续工作'}],
                    'successful_operations':[{'tool_call_id':'actual-read', 'saved':False, 'query_status':'found',
                        'request':{'tool':'read_note', 'arguments':{'note_id':'N1'}}}]}
            return {'status':'completed', 'summary':'根据正文完成后续分析'}
        m.runner = runner
        class Model:
            def bind_tools(self, tools, **kwargs): return self
            async def ainvoke(self, messages):
                nonlocal steps
                steps += 1
                if steps == 1:
                    name, args = 'start_task', {'agent':'research','task':'读取正文','key':'r','expected_output':'返回正文和来源'}
                elif steps == 2:
                    name, args = 'start_task', {'agent':'learning','task':'根据正文分析','key':'l',
                        'expected_output':'给出分析','depends_on':[m.keys[m.request_id + ':r']]}
                elif m.pending():
                    return AIMessage(content='')
                else:
                    origin = m.tasks[m.keys[m.request_id + ':r']]
                    gap = origin['result']['handoff']['gaps'][0]
                    if m.tasks[m.keys[m.request_id + ':l']]['status'] == 'incomplete':
                        name, args = 'start_task', {'agent':'learning','task':'根据正文分析','key':'l',
                            'expected_output':'给出分析','depends_on':[origin['task_id']]}
                    else:
                        return AIMessage(content='已读取正文并完成后续分析。')
                return AIMessage(content='', tool_calls=[{'name':name, 'args':args,'id':str(steps),'type':'tool_call'}])
        result = await run_supervisor_result(Model(), m, '读取资料后给出分析', max_decisions=12)
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(m.tasks[m.keys[m.request_id + ':r']]['status'], 'incomplete')
        self.assertEqual(m.tasks[m.keys[m.request_id + ':l']]['status'], 'success')


if __name__ == '__main__':
    unittest.main()
