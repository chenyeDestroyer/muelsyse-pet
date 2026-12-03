"""Receipt-backed confirmation and the distinction between turn restrictions and delegation grants."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_core.context import TurnContext, bind_turn
from agent_core.coordination import TaskManager, run_supervisor_result
from agent_core.tool_catalog import task_tools, turn_tools
from agent_core.tools import build_tools
from companion_harness.document_errors import DocumentError
from companion_harness.workspace import ProjectWorkspace
from learning_eval.context_probe import ProbeModel


class ConfirmationProbe(ProbeModel):
    revision: int
    followups: int = 0

    async def _agenerate(self, messages, **kwargs):
        names = {tool['function']['name'] for tool in kwargs.get('tools', [])}
        if 'start_task' in names:
            seen = [m for m in messages if isinstance(m, ToolMessage)]
            if not seen:
                call = {'name': 'start_task', 'id': 'delegate', 'args': {
                    'task': '确认已展示的草案', 'agent': 'learning', 'key': 'activate',
                    'expected_output': '当前计划生效的结果与阶段', 'tool_scope': [{'name':'study_plan','actions':['confirm']}]}}
            else:
                self.followups += 1
                call = None
        elif 'study_plan' in names:
            if not any(isinstance(m, ToolMessage) for m in messages):
                call = {'name': 'study_plan', 'id': 'confirm', 'args': {
                    'action':'confirm','operation_key':'activate','expected_revision':self.revision}}
            else:
                call = {'name':'submit_task_result', 'id':'hand-in',
                        'args':{'summary':'已确认生效。','completion':'completed','gaps':[]}}
        else:
            call = None
        reply = AIMessage('请求已处理。' if call is None else '', tool_calls=[call] if call else [],
                          usage_metadata={'input_tokens':4,'output_tokens':2,'total_tokens':6})
        return ChatResult(generations=[ChatGeneration(message=reply)])


class ConfirmedTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'reader', 'project', 'thread')
        self.groups = build_tools(self.ws)
        self.tools = {t.name:t for group in self.groups.values() for t in group}

    def turn(self, mid, text):
        self.ws.conversation.add_user('thread', text, message_id=mid)
        return TurnContext('reader','thread',mid,text,self.ws.plan_service.context('thread'))

    def draft(self):
        with bind_turn(self.turn('propose','请保存夜间观星学习计划草案。')):
            return self.tools['study_plan'].invoke({'action':'create','goal':'夜间观星',
                'stages':['辨认星座','记录方位'],'operation_key':'draft'})

    async def test_confirmation_receipt_finishes_the_turn_before_any_extra_delegation(self):
        from agent_core.agents import make_runner
        draft = self.draft()
        manager = TaskManager(Path(self.tmp.name) / 'jobs')
        model = ConfirmationProbe(revision=draft['revision'])
        manager.runner = make_runner(model,self.ws,manager)
        result = await run_supervisor_result(model,manager,'我同意这个学习计划，现在按它学习。',message_id='yes')
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(model.followups, 0)
        self.assertIn('已生效', result['answer'])
        self.assertIn('辨认星座', result['answer'])
        self.assertEqual([t['agent'] for t in result['tasks']], ['learning'])
        self.assertIsNone(self.ws.workflow.current('thread'))
        self.assertEqual(self.ws.plan_service.context('thread')['current_stage'], 0)

    async def test_turn_restriction_is_distinct_from_missing_task_grant_for_other_tools(self):
        from agent_core.agents import ScopedTools
        tool = self.tools['learning_records']
        args = {'name': 'learning_records', 'actions': ['record']}
        denied = self.turn('readonly', '只查询学习记录，不要记录新的学习情况。')
        permitted = self.turn('new', '请记录灯光观察为待复习。')
        with self.assertRaises(DocumentError) as caught:
            task_tools(turn_tools([tool],denied), 'learning', [args])
        self.assertEqual(caught.exception.details['restriction'], 'current_user_request')
        self.assertEqual(caught.exception.details['excluded_actions'], ['record'])
        self.assertTrue(task_tools(turn_tools([tool],permitted), 'learning', [args]))
        note = self.tools['write_note']
        manager = TaskManager(Path(self.tmp.name) / 'delegation')
        manager.turn = self.turn('norecords', '本轮只读，不要保存笔记。')
        manager.tool_groups = {'learning': [note]}
        with self.assertRaises(DocumentError) as wholly_blocked:
            manager.start('learning', '保存笔记', 'note', expected_output='保存回执',
                          tool_scope=[{'name': 'write_note', 'actions': ['create']}])
        self.assertEqual(wholly_blocked.exception.details['restriction'], 'current_user_request')
        self.assertFalse(manager.tasks)
        for turn, restriction in ((denied, 'current_user_request'), (permitted, None)):
            worker = task_tools([tool], 'learning', [{'name':'learning_records','actions':['list']}])
            scope = ScopedTools(turn_tools(worker,turn), SimpleNamespace(tasks={},log=lambda *a,**k:None),'task')
            handler = AsyncMock()
            call = {'name':'learning_records','id':'record','args':{'action':'record'}}
            result = json.loads((await scope.awrap_tool_call(SimpleNamespace(tool_call=call),handler)).content)
            handler.assert_not_awaited()
            self.assertEqual(result['error']['code'], 'task_tool_not_granted')
            self.assertEqual(result['error'].get('restriction'), restriction)

    def test_other_message_or_compound_goal_never_closes_after_just_confirmation(self):
        from agent_core.completion import confirmed_plan_delivery
        draft = self.draft()
        turn = self.turn('yes','同意这份计划，现在按它学习。')
        with bind_turn(turn):
            receipt = self.tools['study_plan'].invoke({'action':'confirm','operation_key':'confirm','expected_revision':draft['revision']})
        task = {'request_id':'r','task_id':'t1','status':'success','result':{'receipts':[receipt]}}
        manager = SimpleNamespace(request_id='r', tasks={'t1':task}, workspace=self.ws, turn=turn,
                                  pending=lambda:[], log=lambda *a,**k:None)
        self.assertIn('已生效', confirmed_plan_delivery(manager))
        from dataclasses import replace
        manager.turn = replace(turn, message_id='different')
        self.assertIsNone(confirmed_plan_delivery(manager))
        manager.turn = replace(turn, original_text='同意这份计划，并创建一篇观星笔记。')
        self.assertIsNone(confirmed_plan_delivery(manager))
        manager.turn = turn
        task['result']['receipts'] = [{**receipt, 'revision':receipt['revision']+1}]
        self.assertIsNone(confirmed_plan_delivery(manager))
