"""真实引擎、专业图和SQLite上的v2结果及菜单测试；模型决策为离线脚本。"""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch

from pydantic import Field
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_core.agents import make_runner
from agent_core.context import TurnContext
from agent_core.coordination import TaskManager, manager_tools
from agent_core.tool_catalog import turn_tools, task_tools
from agent_core.tools import build_tools
from companion_harness.request_pipeline import run_turn
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.outcomes_contract import verify
from learning_eval.tests.test_tool_protocol import ScriptedModel, call

REPORTS = Path(__file__).resolve().parents[1]/'reports'


class OutcomeModel(ScriptedModel):
    """真实工具链的可重复决策，不作真实模型能力声明。"""
    names: tuple[str, ...] = ()
    counts: dict = Field(default_factory=dict)
    note_id: str = ''
    expected_exists: bool = False

    def bind_tools(self, tools, **kwargs):
        return self.model_copy(update={'names':tuple(tool.name for tool in tools)})

    async def _agenerate(self, messages, **kwargs):
        self.seen.append(list(messages))
        main = 'start_task' in self.names
        lane = 'main' if main else 'reader'
        number = self.counts.get(lane, 0)+1; self.counts[lane] = number
        summary = '已读取指定编号的实际正文。' if self.expected_exists else '当前项目没有该编号的笔记，本轮没有读取到正文。'
        if main and number == 1:
            reply = AIMessage(content='', tool_calls=[call('start_task', {'expected_output': '按本次委派交付实际结果、依据和未完成部分', 
                'agent':'research','task':'按指定编号读取笔记；没有则说明未找到，不创建资料。', 'key':'read',
                'tool_scope':[{'name':'read_note','actions':[]}]}, 'delegate')])
        elif not main and number == 1:
            reply = AIMessage(content='', tool_calls=[call('read_note', {'note_id':self.note_id}, 'read')])
        elif not main and 'submit_task_result' in self.names:
            reply = AIMessage(content='', tool_calls=[call('submit_task_result',
                {'summary':summary, 'completion':'completed', 'gaps':[]}, 'submit')])
        else:
            reply = AIMessage(content=summary)
        reply.usage_metadata={'input_tokens':10,'output_tokens':2,'total_tokens':12}
        return ChatResult(generations=[ChatGeneration(message=reply)])


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def execute(self, executor, exists):
        with TemporaryDirectory(dir=REPORTS) as folder:
            ws = ProjectWorkspace(Path(folder), 'u','p','t')
            identifier = ws.notes.save('真实笔记', '原文终点MARKER').note_id if exists else 'absent-note'
            model = OutcomeModel(note_id=identifier, expected_exists=exists)
            result = await run_turn(ws, '按编号读取笔记 '+identifier+'，找不到就如实说明。只读。', model,
                {'name':'测试'}, {'id':'fixture'}, executor=executor, learn_memory=False,
                web=False, vision=False)
            self.assertEqual(result['status'], 'completed', result)
            contract = verify(result, 'found' if exists else 'not_found', note_id=identifier)
            self.assertTrue(contract['hard_pass'], contract)
            if not exists:
                self.assertFalse(any(e['event'] == 'tool_failed' for e in result['events']))
            if executor == 'multi':
                visible = next(e for e in result['events'] if e['event'] == 'task_tool_scope')
                self.assertEqual([t['name'] for t in visible['tools']], ['read_note'])
            return result

    async def test_single_missing_note_is_valid_result(self): await self.execute('single', False)
    async def test_multi_missing_note_is_valid_result(self): await self.execute('multi', False)
    async def test_single_existing_note_requires_real_content(self): await self.execute('single', True)
    async def test_multi_existing_note_requires_real_content(self): await self.execute('multi', True)

    async def test_known_existing_fixture_does_not_pass_as_not_found(self):
        result = await self.execute('single', False)
        score = verify(result, 'found', note_id='known-existing')
        self.assertFalse(score['hard_pass'])
        self.assertIn('missing_required_note_content', score['hard_failures'])

    async def test_new_delegation_requires_explicit_tool_scope(self):
        with TemporaryDirectory(dir=REPORTS) as folder:
            ws = ProjectWorkspace(Path(folder), 'u','p','t'); manager=TaskManager(Path(folder)/'events')
            manager.runner=make_runner(ScriptedModel(), ws, manager)
            schema=next(t for t in manager_tools(manager) if t.name=='start_task').get_input_schema()
            with self.assertRaises(ValueError): schema.model_validate({'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'research','task':'读取','key':'read'})
            self.assertEqual(manager.tasks,{})

    async def test_readonly_turn_hides_writes_and_narrows_actions(self):
        with TemporaryDirectory(dir=REPORTS) as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t')
            tools=turn_tools(build_tools(ws)['learning'], TurnContext('u','t','m','只读，不保存任何内容。'))
            self.assertNotIn('write_note',[t.name for t in tools])
            records=next(t for t in tools if t.name=='learning_records')
            with self.assertRaises(ValueError): records.invoke({'action':'record','topic':'x'})

    async def test_task_scope_cannot_widen_on_duplicate_key(self):
        with TemporaryDirectory(dir=REPORTS) as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t'); manager=TaskManager(Path(folder)/'events')
            manager.runner=make_runner(ScriptedModel(),ws,manager)
            first=manager.start('research','读取','read',tool_scope=[{'name':'read_note','actions':[]}])
            try:
                with self.assertRaises(ValueError):
                    manager.start('research','读取','read',tool_scope=[{'name':'read_note','actions':[]},{'name':'list_notes','actions':[]}])
            finally: await manager.close()

    async def test_fake_evidence_does_not_satisfy_contract(self):
        result={'status':'completed','goal_results':[{'operation_outcomes':[{
            'tool':'read_note','tool_call_id':'invented','outcome':'found','note_id':'N','content_received':True}]}], 'events':[]}
        self.assertFalse(verify(result,'found',note_id='N')['hard_pass'])

    async def test_negative_receipt_from_other_note_does_not_prove_requested_note_missing(self):
        result = await self.execute('single', False)
        self.assertFalse(verify(result, 'not_found', note_id='another-note')['hard_pass'])

    async def test_other_task_with_same_call_id_cannot_supply_evidence(self):
        result = await self.execute('multi', True)
        result['goal_results'][0]['operation_outcomes'][0]['task_id'] = 'invented-task'
        self.assertFalse(verify(result, 'found', note_id=result['goal_results'][0]['operation_outcomes'][0]['note_id'])['hard_pass'])

    async def test_altered_outcome_cannot_be_supported_by_same_call_id(self):
        result = await self.execute('single', True)
        result['goal_results'][0]['operation_outcomes'][0]['note_id'] = 'invented-note'
        self.assertFalse(verify(result, 'found', note_id='invented-note')['hard_pass'])

    async def test_explicit_cancel_and_reported_business_gap_do_not_auto_resume(self):
        from types import SimpleNamespace
        for explicit, errors in ((True,[{'code':'subtask_cancelled'}]),
                                 (False,[{'code':'user_requirement','message':'仍需用户补充资料'}])):
            with self.subTest(explicit_cancel=explicit), TemporaryDirectory(dir=REPORTS) as folder:
                task={'task_id':'old','request_id':'before','agent':'research','task':'读取',
                      'status':'cancelled','result':{'status':'cancelled','errors':errors},
                      'explicit_cancel':explicit}
                manager=TaskManager(Path(folder)/'events')
                context=SimpleNamespace(load=lambda *a,**k:{'tasks':{'old':task},'keys':{},'turns':{}},
                                        fresh_continuation=False)
                manager.restore_durable(context)
                self.assertFalse(manager.handles)
                self.assertEqual(manager.tasks['old']['status'],'cancelled')
                await manager.close()


if __name__ == '__main__': unittest.main()
