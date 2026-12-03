"""Offline supervisor replays for preflight rejections and reviewed replacement reads."""
from copy import deepcopy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage

from agent_core.coordination import TaskManager, run_supervisor_result
from agent_core.skill_registry import SkillRegistry
from agent_core.skill_runtime import SkillRuntime
from learning_eval.tests.test_skill_task_binding import PROJECT_ROOT, read_note


class ChoiceModel:
    def __init__(self, decide):
        self.decide = decide

    def bind_tools(self, tools, **kwargs):
        return self

    async def ainvoke(self, messages):
        choice = self.decide(messages)
        if not choice:
            return AIMessage(content='按检查结果结束。')
        name, args = choice
        return AIMessage(content='', tool_calls=[{'id': f'choice-{len(messages)}',
            'name': name, 'args': args, 'type': 'tool_call'}])


class CorrectableDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.events = []
        self.m = TaskManager(Path(self.temp.name), on_event=self.events.append)
        self.m.tool_groups = {'research': [read_note]}
        self.job = {'agent': 'research', 'task': '读取手工装订记录', 'key': 'binding',
                    'expected_output': '给出实际装订记录的查询结果和来源',
                    'tool_scope': [{'name': 'read_note', 'actions': []}]}
        self.proof = {'request': {'tool': 'read_note', 'arguments': {'note_id': 'sewing'}},
                      'saved': False, 'query_status': 'found', 'tool_call_id': 'verified-read'}

    async def asyncTearDown(self):
        await self.m.close()
        self.temp.cleanup()

    async def test_wrong_skill_rejected_before_registration_then_corrected_with_new_key(self):
        self.m.skill_runtime = SkillRuntime(SkillRegistry(PROJECT_ROOT / 'skills'))
        self.m.skill_runtime.activate('learning-plan', '查明装订计划')
        seen = []
        async def runner(*args):
            seen.append(args[2])
            return {'status': 'completed', 'summary': '装订记录已查', 'successful_operations': [self.proof]}
        self.m.runner = runner
        starts = iter([('start_task', dict(self.job, skill_id='learning-plan')),
                       ('start_task', dict(self.job, key='binding-corrected'))])
        def decide(messages):
            choice = next(starts, None)
            return choice
        result = await run_supervisor_result(ChoiceModel(decide), self.m, '查手工装订记录')
        rejected = [e for e in self.events if e['event'] == 'dispatch_rejected']
        self.assertEqual(len(rejected), 1, result)
        self.assertEqual((rejected[0]['reason_code'], rejected[0]['execution_state']),
                         ('skill_binding_invalid', 'not_started'))
        self.assertEqual(rejected[0]['error']['field'], 'tool_scope')
        self.assertEqual(len(self.m.tasks), 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(result['status'], 'completed')

    async def test_unclassified_failure_after_registration_still_blocks_completion(self):
        async def runner(*args):
            return {'status': 'completed', 'successful_operations': [self.proof]}
        self.m.runner = runner
        start = self.m.start
        def fail_after_registration(*args, **kwargs):
            started = start(*args, **kwargs)
            if args[2] == 'binding':
                raise RuntimeError('private internal details')
            return started
        starts = iter([('start_task', self.job), ('start_task', dict(self.job, key='retry'))])
        def decide(messages):
            return next(starts, None)
        with patch.object(self.m, 'start', side_effect=fail_after_registration):
            result = await run_supervisor_result(ChoiceModel(decide), self.m, '查手工装订记录')
        self.assertEqual(result['stop_reason'], 'dispatch_error')
        failed = next(e for e in self.events if e['event'] == 'dispatch_failed')
        self.assertEqual(failed['execution_state'], 'unknown')
        self.assertNotIn('private internal details', json.dumps(failed))

    async def test_model_can_activate_previously_unbound_skill_and_redispatch(self):
        self.m.skill_runtime = SkillRuntime(SkillRegistry(PROJECT_ROOT/'skills'))
        from agent_core.tool_contracts import tool
        @tool
        def read_attachment(filename: str) -> dict:
            """Read the synthetic binding source."""
            return {'filename':filename, 'content':'装订顺序', 'query_status':'found','count':1}
        self.m.tool_groups = {'research':[read_attachment]}
        async def runner(*args):
            receipt = await read_attachment.ainvoke({'filename':'press.txt'})
            return {'status':'completed','successful_operations':[{'tool_call_id':'bindery-read',
                    'request':{'tool':'read_attachment','arguments':{'filename':'press.txt'}},
                    'saved':False,'query_status':receipt['query_status'],'count':receipt['count']}]}
        self.m.runner = runner
        request = dict(self.job, skill_id='material-ingestion', tool_scope=[{'name':'read_attachment','actions':[]}])
        choices = iter([('start_task',request),
                        ('activate_skill',{'skill_id':'material-ingestion','reason':'核对装订资料来源'}),
                        ('start_task',dict(request,key='after-activation'))])
        def decide(messages):
            return next(choices,None)
        result = await run_supervisor_result(ChoiceModel(decide),self.m,'核对装订资料来源')
        self.assertEqual(result['status'],'completed',result['errors'])
        rejection = next(e for e in self.events if e['event']=='dispatch_rejected')
        self.assertEqual((rejection['reason_code'],rejection['execution_state']),('skill_not_active','not_started'))
        self.assertEqual(len(self.m.tasks),1)

    def test_missing_package_and_unexpected_registry_io_are_distinct(self):
        from companion_harness.document_errors import tool_error
        runtime = SkillRuntime(SkillRegistry(PROJECT_ROOT/'skills'))
        with self.assertRaises(ValueError) as missing:
            runtime.activate('not-installed-fixture')
        missing = tool_error(missing.exception)
        self.assertEqual((missing['error']['code'],missing['execution_state']),('skill_not_found','not_started'))
        with patch.object(runtime.registry,'get',side_effect=OSError('private path')):
            with self.assertRaises(OSError) as fault:
                runtime.activate('material-ingestion')
        error = tool_error(fault.exception)
        self.assertEqual((error['error']['code'],error['execution_state']),('tool_execution_failed','unknown'))
        self.assertNotIn('private path',json.dumps(error))
        self.assertEqual(runtime.active_ids(),[])

    async def run_replacement(self, *, decide_with_evidence):
        async def runner(role, text, identifier):
            if not self.m.tasks[identifier]['resolves']:
                return {'status': 'incomplete', 'errors': [{'code': 'tool_no_progress'}],
                        'stop_reason': 'tool_no_progress', 'summary': '查询重复，未确认交付'}
            return {'status': 'completed', 'summary': '装订记录已查', 'successful_operations': [self.proof]}
        self.m.runner = runner
        def decide(messages):
            if not self.m.tasks:
                return 'start_task', self.job
            if self.m.pending():
                return None
            origin = next(iter(self.m.tasks.values()))
            gap = origin['result']['handoff']['gaps'][0]
            if gap['status'] == 'resolved':
                return None
            if not self.m.gap_feedback_offered:
                return None
            if len(self.m.tasks) == 1:
                return 'start_task', dict(self.job, key='sewing-record', resolves=[gap['gap_id']])
            if decide_with_evidence and 'replacement_read_evidence' in messages[-1].content:
                replacement = list(self.m.tasks)[1]
                assert replacement in messages[-1].content and self.proof['tool_call_id'] in messages[-1].content
            return None
        result = await run_supervisor_result(ChoiceModel(decide), self.m, '核对手工装订记录')
        reviews = [e for e in self.events if e['event'] == 'task_gap_review_requested']
        self.assertEqual(len(reviews), 2)
        return result

    async def test_new_explicitly_linked_read_can_receive_a_second_evidence_review(self):
        result = await self.run_replacement(decide_with_evidence=True)
        self.assertEqual(result['status'], 'completed', result)

    async def test_verified_replacement_needs_no_separate_review_tool(self):
        result = await self.run_replacement(decide_with_evidence=False)
        self.assertEqual(result['status'], 'completed')

    async def test_unrelated_reads_foreign_tasks_and_possible_writes_are_ineligible(self):
        from agent_core.dispatch_recovery import replacement_read_reviews
        await self.run_replacement(decide_with_evidence=False)
        origin_id, child_id = self.m.tasks
        baseline = deepcopy(self.m.tasks)
        for name, modify in (
            ('no explicit link', lambda origin, child: child.update(resolves=[])),
            ('another request', lambda origin, child: child.update(request_id='other')),
            ('missing permission snapshot', lambda origin, child: origin.pop('tool_scope')),
            ('write-enabled origin', lambda origin, child: origin['tool_scope'].append({'name': 'write_note'})),
            ('observation of unknown write', lambda origin, child:
                origin['result'].update(operation_outcomes=[{'outcome': 'unknown_write'}])),
            ('unverified save', lambda origin, child: child['result'].update(write_errors=[{'tool': 'write_note'}])),
            ('missing read', lambda origin, child: child['result'].update(successful_operations=[])),
        ):
            with self.subTest(name=name):
                self.m.tasks = deepcopy(baseline)
                origin, child = self.m.tasks[origin_id], self.m.tasks[child_id]
                modify(origin, child)
                self.assertEqual(replacement_read_reviews(self.m, [origin], set()), [])

