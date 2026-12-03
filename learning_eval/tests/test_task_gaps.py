"""模型决定补派；运行时只交接与验收。全部为离线合同测试。"""
import tempfile
import unittest
from pathlib import Path
from agent_core.coordination import TaskManager


class TaskGapTests(unittest.IsolatedAsyncioTestCase):
    def test_cross_role_source_needs_the_requested_collection_and_a_positive_read(self):
        from agent_core.context import TurnContext
        from agent_core.task_gaps import requested_source_reads
        def turn(text):
            return TurnContext('u','t','m',text)
        gap={'code':'reported_gap','reported_by':'specialist','request':{'tool':'list_notes','arguments':{}}}
        proof={'request':{'tool':'learning_records','arguments':{'action':'read','record_id':8}},
               'evidence_digest':'digest','query_status':'found','count':1,'saved':False}
        self.assertTrue(requested_source_reads(turn('查我的陶艺学习记录'),gap,[proof]))
        self.assertFalse(requested_source_reads(turn('对照笔记和学习记录'),gap,[proof]))
        self.assertFalse(requested_source_reads(turn('查我的陶艺笔记'),gap,[proof]))
        self.assertFalse(requested_source_reads(turn('不要查学习记录'),gap,[proof]))
        self.assertFalse(requested_source_reads(turn('查学习记录'),gap,[{**proof,'query_status':'empty','count':0}]))
        self.assertFalse(requested_source_reads(turn('查学习记录'),{**gap,'code':'unknown_write_state'},[proof]))

    async def test_partial_report_rejects_invented_requirement_with_actionable_field(self):
        from types import SimpleNamespace
        from agent_core.task_gaps import report_tool
        from companion_harness.document_errors import tool_error
        manager=SimpleNamespace(tasks={'sample':{'expected_output':'保存木工测距笔记，并交回笔记编号。'}})
        scope=SimpleNamespace(manager=manager,task_id='sample',submitted_result=None)
        submit=report_tool(scope)
        gap={'description':'量具资料没有随任务提供','requirement':'到现场测量',
             'impact':'无法核实长度','tool_name':'','arguments':{}}
        args={'summary':'已有笔记编号，现场未复测。','completion':'partial','gaps':[gap]}
        with self.assertRaises(ValueError) as caught:
            await submit.ainvoke(args)
        error=tool_error(caught.exception,tool='submit_task_result')
        self.assertEqual(error['execution_state'],'not_started')
        self.assertEqual(error['error']['code'],'task_gap_validation')
        self.assertEqual(error['error']['field'],'gaps[0].requirement')
        self.assertIsNone(scope.submitted_result)
        good=await submit.ainvoke({'summary':'已保存并附实际笔记编号。','completion':'completed','gaps':[]})
        self.assertTrue(good['submitted'])

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.manager = TaskManager(Path(self.temp.name))
        self.manager.tool_catalog = {'research':['read_note'], 'practice':['practice_records'],
                                     'learning':['learning_records']}

    async def asyncTearDown(self):
        await self.manager.close()
        self.temp.cleanup()

    def origin(self, tool='practice_records', args=None):
        args = args or {'action':'list','record_type':'attempts'}
        m = self.manager
        m.tasks['original'] = {'task_id':'original','request_id':m.request_id,
            'agent':'learning','task':'查学习记录和成绩','status':'running','result':None}
        m._finish('original','incomplete',{'status':'incomplete','summary':'学习记录已查；成绩未查。',
            'receipts':[{'saved':True,'note_id':'existing'}], 'source_checks':[],
            'errors':[{'code':'tool_not_allowed','tool':tool,'request':{'tool':tool,'arguments':args}}]})
        return m.tasks['original']

    async def test_partial_handoff_does_not_start_any_task(self):
        origin = self.origin()
        self.assertEqual(list(self.manager.tasks), ['original'])
        handoff = origin['result']['handoff']
        self.assertEqual(origin['result']['receipts'][0]['note_id'], 'existing')
        self.assertIn('receipts', handoff['completed_fields'])
        self.assertEqual(handoff['gaps'][0]['role_candidates'], ['practice'])
        self.assertEqual(handoff['gaps'][0]['status'], 'open')

    async def test_model_delegation_and_real_evidence_resolve_only_gap(self):
        from agent_core.role_recovery import task_blocks
        origin = self.origin()
        gap = origin['result']['handoff']['gaps'][0]
        async def runner(*args):
            return {'status':'completed','summary':'成绩查到', 'errors':[],
                    'successful_operations':[{'request':gap['request'],'tool_call_id':'real-read','saved':False}]}
        self.manager.runner = runner
        follow = self.manager.start('practice','只查缺少的成绩','repair', resolves=[gap['gap_id']])
        await self.manager.handles[follow['task_id']]
        self.assertEqual(origin['status'], 'incomplete')
        self.assertEqual(gap['status'], 'resolved')
        self.assertFalse(task_blocks(self.manager, origin))

    async def test_summary_without_evidence_cannot_resolve(self):
        from agent_core.role_recovery import task_blocks
        origin = self.origin()
        gap = origin['result']['handoff']['gaps'][0]
        async def runner(*args): return {'status':'completed','summary':'全部完成'}
        self.manager.runner = runner
        follow = self.manager.start('practice','查成绩','repair', resolves=[gap['gap_id']])
        await self.manager.handles[follow['task_id']]
        self.assertTrue(task_blocks(self.manager, origin))
        self.assertEqual(gap['status'], 'open')

    async def test_wrong_role_and_cross_request_are_rejected(self):
        origin = self.origin()
        gap = origin['result']['handoff']['gaps'][0]
        with self.assertRaises(ValueError):
            self.manager.start('learning','再次查成绩','bad', resolves=[gap['gap_id']])
        self.manager.request_id = 'another-request'
        with self.assertRaises(ValueError):
            self.manager.start('practice','查成绩','other', resolves=[gap['gap_id']])

    async def test_other_tool_uses_same_protocol(self):
        origin = self.origin('read_note', {'note_id':'note-2'})
        gap = origin['result']['handoff']['gaps'][0]
        self.assertEqual(gap['role_candidates'], ['research'])
        self.assertEqual(gap['request']['arguments']['note_id'], 'note-2')

    async def test_unknown_failure_cannot_be_waved_away(self):
        from agent_core.role_recovery import task_blocks
        origin = self.origin()
        origin['result']['errors'].append({'code':'unknown_write_state'})
        self.assertTrue(task_blocks(self.manager, origin))

    async def test_alternative_read_requires_explicit_model_assessment(self):
        from agent_core.task_gaps import resolve_with_evidence
        origin = self.origin()
        gap = origin['result']['handoff']['gaps'][0]
        async def runner(*args):
            return {'status':'completed','summary':'按真实编号读到成绩',
                    'successful_operations':[{'request':{'tool':'practice_records',
                        'arguments':{'action':'read','attempt_id':'attempt-1'}},
                        'tool_call_id':'different-read','saved':False}]}
        self.manager.runner = runner
        follow = self.manager.start('practice','读成绩','repair', resolves=[gap['gap_id']])
        await self.manager.handles[follow['task_id']]
        self.assertEqual(gap['status'], 'open')
        with self.assertRaises(ValueError):
            resolve_with_evidence(self.manager, gap['gap_id'], follow['task_id'], ['fake'], '已完成')
        result = resolve_with_evidence(self.manager, gap['gap_id'], follow['task_id'],
                                      ['different-read'], '真实回读了用户指定的那次作答，其分数可回答原问题')
        self.assertEqual(result['resolution']['verification'], 'supervisor_assessment_with_tool_evidence')

    async def test_consecutive_no_evidence_attempts_and_inflight_duplicate(self):
        import asyncio
        origin = self.origin()
        gap = origin['result']['handoff']['gaps'][0]
        gate = asyncio.Event()
        async def runner(*args):
            await gate.wait()
            return {'status':'completed','summary':'没有实际证据'}
        self.manager.runner = runner
        first = self.manager.start('practice','查成绩','one', resolves=[gap['gap_id']])
        with self.assertRaises(ValueError):
            self.manager.start('practice','查成绩','duplicate', resolves=[gap['gap_id']])
        gate.set()
        await self.manager.handles[first['task_id']]
        second = self.manager.start('practice','查成绩','two', resolves=[gap['gap_id']])
        await self.manager.handles[second['task_id']]
        with self.assertRaisesRegex(ValueError, '没有新增'):
            self.manager.start('practice','查成绩','three', resolves=[gap['gap_id']])

    async def test_distinct_verified_read_receipts_can_advance_more_than_twice(self):
        origin = self.origin('read_note', {'note_id':'catalogue'})
        gap = origin['result']['handoff']['gaps'][0]
        ids = iter(['press', 'plates', 'paper', 'catalogue'])
        async def runner(*args):
            note = next(ids)
            return {'status':'completed', 'successful_operations':[{'tool_call_id':'call-' + note,
                'request':{'tool':'read_note','arguments':{'note_id':note}}, 'saved':False, 'query_status':'found'}]}
        self.manager.runner = runner
        for i in range(4):
            task = self.manager.start('research','核对版画来源',str(i),resolves=[gap['gap_id']])
            await self.manager.handles[task['task_id']]
        self.assertEqual(gap['status'], 'resolved')
        self.assertEqual(len(gap['attempt_task_ids']), 4)

    async def test_replaying_same_receipt_with_changed_ids_then_errors_is_not_progress(self):
        from types import SimpleNamespace
        from agent_core.task_gaps import remember_attempt
        origin = self.origin('read_note', {'note_id':'catalogue'})
        gap = origin['result']['handoff']['gaps'][0]
        async def runner(*args):
            i = len(gap['attempt_task_ids'])
            scope = SimpleNamespace(successful_operations={}, gap_attempts={})
            call = {'id':f'new-call-{i}', 'name':'read_note',
                    'args':{'note_id':'press', 'operation_key':str(i)}}
            remember_attempt(scope, call, False, {'query_status':'found','count':1,'content':'同一份索引',
                                                 'tool_call_id':call['id']})
            return {'status':'incomplete','errors':[{'code':'service_timeout','tool_call_id':call['id']}],
                    'successful_operations':list(scope.successful_operations.values())}
        self.manager.runner = runner
        for i in range(3):
            task = self.manager.start('research','重查版画索引',str(i),resolves=[gap['gap_id']])
            await self.manager.handles[task['task_id']]
        with self.assertRaisesRegex(ValueError, '没有新增'):
            self.manager.start('research','换一种说法再查','another-key',resolves=[gap['gap_id']])
        self.assertEqual(gap['status'], 'open')

    def test_same_read_new_body_counts_but_legacy_baseline_and_rotated_write_keys_do_not(self):
        from types import SimpleNamespace
        from agent_core.operation_progress import observe_operations
        from agent_core.task_gaps import remember_attempt
        seen = {}
        def observe(name, args, payload, call_id):
            scope = SimpleNamespace(successful_operations={}, gap_attempts={})
            remember_attempt(scope, {'id':call_id,'name':name,'args':args},False,payload)
            return observe_operations(seen, {'successful_operations':list(scope.successful_operations.values())})
        request = {'tool':'read_note','arguments':{'note_id':'copper'}}
        old = {'tool_call_id':'legacy','request':request,'saved':False,'query_status':'found','count':1}
        self.assertTrue(observe_operations(seen, {'successful_operations':[old]}))
        baseline = {'query_status':'found','count':1,'content':'刻线深度 A'}
        self.assertFalse(observe('read_note', request['arguments'], baseline, 'upgraded'))
        self.assertTrue(observe('read_note', request['arguments'], dict(baseline,content='刻线深度 B'), 'edited'))
        self.assertFalse(observe('read_note', request['arguments'], baseline, 'already-known-version'))
        write = {'action':'create','title':'印刷试样','content':'刻线深度 A','operation_key':'one'}
        self.assertTrue(observe('write_note',write,{'saved':True,'note_id':'sample'},'first-save'))
        self.assertFalse(observe('write_note',dict(write,operation_key='two'),
                                 {'saved':True,'note_id':'duplicate-id'},'another-save-call'))

    async def test_real_child_loop_reports_missing_capability_and_preserves_read(self):
        from agent_core.agents import make_runner
        from agent_core.workspace import Workspace
        from langchain_core.messages import AIMessage
        from learning_eval.tests.test_core_ablation import ScriptModel
        workspace = Workspace(Path(self.temp.name)/'workspace')
        model = ScriptModel(responses=[AIMessage(content='', tool_calls=[
            {'id':'read-learning','type':'tool_call','name':'learning_records','args':{'action':'list'}}]),
            AIMessage(content='',tool_calls=[{'id':'submit-partial','type':'tool_call','name':'submit_task_result','args':{
                'summary':'已查学习记录；成绩部分未查，请补派。','completion':'partial','gaps':[{
                'description':'最近作答成绩需要practice读取', 'tool_name':'practice_records',
                'arguments':{'action':'list','record_type':'attempts'}}]}}])])
        self.manager.runner = make_runner(model, workspace, self.manager)

        task = self.manager.start('learning','查学习记录及练习成绩','mixed')
        await self.manager.handles[task['task_id']]
        item = self.manager.tasks[task['task_id']]
        self.assertEqual(item['status'], 'incomplete', item)
        self.assertEqual(len(self.manager.tasks), 1)
        self.assertEqual(item['result']['handoff']['gaps'][0]['role_candidates'], ['practice'])
        self.assertTrue(item['result']['source_checks'])
        self.assertEqual(len(item['result']['successful_operations']), 1)
        self.assertEqual(len(model.seen), 2)

    async def test_full_supervisor_loop_issues_replacement_itself(self):
        from agent_core.coordination import run_supervisor_result
        from langchain_core.messages import AIMessage
        m = self.manager
        original_ids = []
        async def runner(role, text, task_id):
            if role == 'learning':
                original_ids.append(task_id)
                return {'status':'incomplete','summary':'学习记录已查，成绩未查',
                    'errors':[{'code':'tool_not_allowed','tool':'practice_records',
                        'request':{'tool':'practice_records','arguments':{'action':'list','record_type':'attempts'}}}]}
            gap = m.tasks[original_ids[0]]['result']['handoff']['gaps'][0]
            return {'status':'completed','summary':'读到成绩80',
                    'successful_operations':[{'request':gap['request'],'tool_call_id':'score-read','saved':False}]}
        m.runner = runner
        class MainModel:
            wrong_attempted = False
            def bind_tools(self, tools, **kwargs): return self
            async def ainvoke(self, messages):
                if not m.tasks:
                    name,args = 'start_task', {'agent':'learning','task':'查学习和成绩','key':'initial','expected_output':'返回学习记录及成绩，缺项如实说明'}
                elif m.pending(): return AIMessage(content='')
                else:
                    gap = m.tasks[original_ids[0]]['result']['handoff']['gaps'][0]
                    if gap['status'] == 'open':
                        actor = 'practice' if self.wrong_attempted else 'learning'
                        self.wrong_attempted = True
                        name,args = 'start_task', {'agent':actor,'task':'只补查成绩','key':'model-repair-'+actor,'expected_output':'返回实际查询的成绩及来源',
                                                  'resolves':[gap['gap_id']]}
                    else: return AIMessage(content='学习记录与成绩分别查过，成绩为80。')
                return AIMessage(content='',tool_calls=[{'name':name,'args':args,'id':'main-'+str(len(messages)),'type':'tool_call'}])
        result = await run_supervisor_result(MainModel(),m,'查学习记录和成绩',max_decisions=10)
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(len(m.tasks), 2)
        self.assertEqual([t['agent'] for t in m.tasks.values()], ['learning','practice'])

    async def test_timeout_preserves_committed_partial_result(self):
        import asyncio
        m = self.manager
        m.timeout = 0.03
        async def runner(role, text, task_id):
            m.tasks[task_id]['partial_result'] = {'receipts':[{'saved':True,'note_id':'committed'}],
                                                'source_checks':{'notes':{'status':'queried'}}}
            await asyncio.sleep(1)
        m.runner = runner
        follow = m.start('learning','保存后继续分析','timeout')
        await m.handles[follow['task_id']]
        task = m.tasks[follow['task_id']]
        self.assertEqual(task['status'], 'timeout')
        self.assertEqual(task['result']['receipts'][0]['note_id'], 'committed')
        self.assertEqual(task['result']['handoff']['gaps'][0]['code'], 'subtask_timeout')

    async def test_write_gap_cannot_be_cleared_by_read_or_explanation(self):
        from agent_core.task_gaps import resolve_with_evidence
        self.manager.tool_catalog['learning'].append('write_note')
        origin = self.origin('write_note', {'action':'create','title':'题目','content':'原题','operation_key':'save-1'})
        gap = origin['result']['handoff']['gaps'][0]
        async def runner(*args):
            return {'status':'completed','summary':'笔记目录已有东西',
                    'successful_operations':[{'request':{'tool':'list_notes','arguments':{}},
                        'tool_call_id':'read-list','saved':False}]}
        self.manager.runner = runner
        follow = self.manager.start('learning','补保存','repair', resolves=[gap['gap_id']])
        await self.manager.handles[follow['task_id']]
        with self.assertRaises(ValueError):
            resolve_with_evidence(self.manager, gap['gap_id'], follow['task_id'], ['read-list'], '目录可证明保存')
        self.assertEqual(gap['status'], 'open')

    async def test_matching_request_digest_without_saved_receipt_keeps_write_gap_open(self):
        from agent_core.task_gaps import fingerprint, task_blocks
        self.manager.tool_catalog['learning'].append('write_note')
        gap = self.origin('write_note', {'action':'create','title':'检字格','content':'铅字','operation_key':'one'})['result']['handoff']['gaps'][0]
        async def runner(*args):
            return {'status':'completed','successful_operations':[{'request_digest':fingerprint(gap['request']),
                    'saved':False, 'tool_call_id':'unverified', 'request':gap['request']}]}
        self.manager.runner = runner
        task = self.manager.start('learning','核实保存状态','check',resolves=[gap['gap_id']])
        await self.manager.handles[task['task_id']]
        self.assertEqual(gap['status'],'open')
        self.assertTrue(task_blocks(self.manager,self.manager.tasks['original']))

    async def test_model_can_retry_service_failure_with_same_role(self):
        origin = self.origin('read_note', {'note_id':'note-2'})
        origin['agent'] = 'research'
        gap = origin['result']['handoff']['gaps'][0]
        async def runner(*args):
            return {'status':'completed','summary':'重试读到正文',
                'successful_operations':[{'request':gap['request'],'tool_call_id':'retry-read','saved':False}]}
        self.manager.runner = runner
        follow = self.manager.start('research','服务已恢复，重试读取','retry', resolves=[gap['gap_id']])
        await self.manager.handles[follow['task_id']]
        self.assertEqual(gap['status'], 'resolved')

    async def test_plain_text_cannot_pretend_to_have_submitted(self):
        from agent_core.agents import make_runner
        from agent_core.workspace import Workspace
        from langchain_core.messages import AIMessage
        from langchain_core.outputs import ChatResult, ChatGeneration
        from learning_eval.tests.test_core_ablation import ScriptModel
        class UncooperativeModel(ScriptModel):
            def _generate(model, messages, stop=None, run_manager=None, **kwargs):
                model.seen.append(messages)
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='我已提交报告，全部完成'))])
        workspace = Workspace(Path(self.temp.name)/'workspace')
        model = UncooperativeModel()
        self.manager.runner = make_runner(model, workspace, self.manager)

        task = self.manager.start('research','查资料','no-submit')
        await self.manager.handles[task['task_id']]
        result = self.manager.tasks[task['task_id']]['result']
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('missing_task_report', [e['code'] for e in result['errors']])
        self.assertEqual(len(model.seen), 2)  # 一次原回答、一次纠正机会，不无限重试。

    async def test_restore_does_not_replay_partially_completed_task(self):
        from types import SimpleNamespace
        from copy import deepcopy
        origin = self.origin()
        data = {'tasks':deepcopy(self.manager.tasks), 'keys':{}, 'turns':{}}
        durable = SimpleNamespace(fresh_continuation=False, load=lambda *args:data)
        self.manager.restore_durable(durable)
        self.assertEqual(self.manager.tasks[origin['task_id']]['status'], 'incomplete')
        self.assertFalse(self.manager.handles)
        self.assertFalse(self.manager.pending())

    async def test_partial_success_evidence_is_reusable_without_clearing_other_errors(self):
        from agent_core.task_gaps import resolve_with_evidence, task_blocks
        origin = self.origin('read_note', {'note_id':'missing'})
        gap = origin['result']['handoff']['gaps'][0]
        m = self.manager
        m.tasks['partial'] = {'task_id':'partial','request_id':m.request_id,
            'agent':'research','task':'读取两篇笔记','status':'running','result':None}
        m._finish('partial','incomplete',{'status':'incomplete','summary':'读到其中一篇',
            'errors':[{'code':'tool_failed','tool':'read_note','request':{'tool':'read_note','arguments':{'note_id':'other'}}}],
            'successful_operations':[{'request':{'tool':'read_note','arguments':{'note_id':'missing'}},
                                     'tool_call_id':'partial-read','saved':False}]})
        resolve_with_evidence(m, gap['gap_id'], 'partial', ['partial-read'], '这条真实回读正是原缺少的笔记')
        self.assertFalse(task_blocks(m, origin))
        self.assertTrue(task_blocks(m, m.tasks['partial']))


if __name__ == '__main__': unittest.main()
