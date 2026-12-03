"""委派交付范围回归：使用真实调度/子图和本地工具，模型为脚本，不调用付费 API。"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pydantic import ValidationError
from agent_core.coordination import TaskManager, manager_tools
from agent_core.task_contract import delegation_message, normalize_output, LEGACY_OUTPUT


class ContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.events = []
        self.m = TaskManager(Path(self.temp.name)/'request', on_event=self.events.append)
        async def runner(*args):
            return {'status':'completed', 'summary':'测试交付', 'errors':[]}
        self.m.runner = runner

    async def asyncTearDown(self):
        await self.m.close()
        self.temp.cleanup()

    async def test_model_schema_requires_output_and_validates_bounds(self):
        for configured in (False, True):
            if configured:
                self.m.tool_groups = {'research':[], 'learning':[], 'practice':[]}
            tool = next(t for t in manager_tools(self.m) if t.name == 'start_task')
            schema = tool.get_input_schema()
            args = {'agent':'research', 'task':'读取笔记', 'key':'r'}
            if configured:
                args['tool_scope'] = []
            self.assertIn('expected_output', schema.model_json_schema()['required'])
            for value in (None, '', '  '):
                with self.assertRaises(ValidationError):
                    schema.model_validate({**args, 'expected_output':value})
            with self.assertRaises(ValidationError):
                schema.model_validate(args)
            schema.model_validate({**args, 'expected_output':'返回正文和来源编号' * 2001})
        self.assertFalse(self.m.tasks)

    async def test_contract_persisted_logged_and_deduplicated(self):
        args = dict(expected_output='返回正文和来源编号')
        first = self.m.start('research','读取 self 笔记','r',**args)
        second = self.m.start('research','读取 self 笔记','r',**args)
        self.assertEqual(first['task_id'],second['task_id'])
        self.assertTrue(second['duplicate'])
        with self.assertRaises(ValueError):
            self.m.start('research','读取 self 笔记','r',expected_output='另外保存计划')
        await self.m.handles[first['task_id']]
        saved = json.loads(self.m.path.read_text(encoding='utf-8'))[first['task_id']]
        self.assertEqual(saved['expected_output'],args['expected_output'])
        started = next(e for e in self.events if e['event']=='task_started')
        self.assertEqual(started['expected_output'],args['expected_output'])
        self.assertEqual(started['contract_origin'],'explicit')

    async def test_legacy_tasks_have_explicit_compatibility_marker(self):
        task = self.m.start('research','查笔记','old')
        item = self.m.tasks[task['task_id']]
        msg = delegation_message(item,item['task'],task['task_id'])
        payload = json.loads(msg.content.split('\n',1)[1])
        self.assertEqual(payload['contract_origin'],'legacy_default')
        self.assertEqual(payload['expected_output'],LEGACY_OUTPUT)
        self.assertEqual(normalize_output(None),LEGACY_OUTPUT)
        await self.m.handles[task['task_id']]

    async def test_bad_internal_contract_creates_no_task(self):
        for value in ('', ' ', 12):
            with self.assertRaises(ValueError):
                self.m.start('research','查笔记','bad',expected_output=value)
        self.assertFalse(self.m.tasks)
        self.assertFalse(self.m.handles)

    async def test_reference_does_not_replace_objective(self):
        item = {'task':'读取笔记', 'expected_output':'返回正文、来源和限制'}
        msg = delegation_message(item,'读取笔记\n前置成果：用户之后需要保存计划','r')
        payload = json.loads(msg.content.split('\n',1)[1])
        self.assertEqual(payload['objective'],'读取笔记')
        self.assertNotIn('保存计划',payload['expected_output'])
        self.assertIn('保存计划',payload['handoff_reference_only'])
        self.assertIn('分给其他角色的工作不属于',payload['completion_scope'])

    async def test_durable_restore_keeps_contract(self):
        task = self.m.start('research','读取笔记','r',expected_output='返回真实来源')
        await self.m.handles[task['task_id']]
        snapshot={'request_id':self.m.request_id,'tasks':json.loads(json.dumps(self.m.tasks)),
                  'keys':dict(self.m.keys),'turns':{}}
        self.m.restore_durable(SimpleNamespace(fresh_continuation=False,
            load=lambda *a:snapshot,save=lambda *a:None))
        self.assertEqual(self.m.tasks[task['task_id']]['expected_output'],'返回真实来源')
        duplicate=self.m.start('research','读取笔记','r',expected_output='返回真实来源')
        self.assertTrue(duplicate['duplicate'])

    async def test_two_concurrent_assignments_keep_their_own_contract(self):
        seen={}
        async def runner(role, text, identifier):
            await asyncio.sleep(0)
            seen[identifier]=json.loads(delegation_message(self.m.tasks[identifier],text,identifier).content.split('\n',1)[1])
            return {'status':'completed','summary':'完成'}
        self.m.runner=runner
        a=self.m.start('research','查笔记','a',expected_output='返回正文')
        b=self.m.start('learning','查学习记录','b',expected_output='返回待复习主题')
        await asyncio.gather(*self.m.handles.values())
        self.assertEqual(seen[a['task_id']]['expected_output'],'返回正文')
        self.assertEqual(seen[b['task_id']]['expected_output'],'返回待复习主题')

    async def run_research(self, partial=False):
        from agent_core.agents import make_runner
        from agent_core.workspace import Workspace
        from agent_core.context import TurnContext
        from langchain_core.messages import AIMessage
        from learning_eval.tests.test_core_ablation import ScriptModel
        workspace=Workspace(Path(self.temp.name)/'workspace')
        note=workspace.notes.list()[0]
        gaps=[{'description':'本次要求两篇正文，第二篇尚未读取',
               'requirement':'返回两篇笔记的正文和真实来源', 'impact':'第二篇正文缺失，无法交付两篇资料'}] if partial else []
        model=ScriptModel(responses=[
            AIMessage(content='',tool_calls=[{'id':'read-one','type':'tool_call','name':'read_note','args':{'note_id':note.note_id}}]),
            AIMessage(content='',tool_calls=[{'id':'submit','type':'tool_call','name':'submit_task_result',
                'args':{'summary':'已实际读取一篇笔记，正文和来源已返回','completion':'partial' if partial else 'completed','gaps':gaps}}])])
        self.m.runner=make_runner(model,workspace,self.m)

        original='读取相关笔记，然后制定并保存学习计划'
        self.m.turn=TurnContext('test-user','test-thread','turn-1',original)
        output='返回两篇笔记的正文和真实来源' if partial else '返回实际读到的正文、来源编号和资料限制'
        task=self.m.start('research','读取指定笔记','r',expected_output=output,
                          tool_scope=[{'name':'read_note','actions':[]}])
        await self.m.handles[task['task_id']]
        return workspace,model,self.m.tasks[task['task_id']],original

    async def test_real_child_graph_separates_background_and_deliverable(self):
        workspace,model,item,original=await self.run_research()
        self.assertEqual(item['status'],'success',item)
        self.assertEqual(item['result']['handoff']['gaps'],[])
        self.assertEqual(len(item['result']['successful_operations']),1)
        self.assertEqual(item['result']['successful_operations'][0]['request']['tool'],'read_note')
        first=model.seen[0]
        delegated=next(m for m in first if m.additional_kwargs.get('context_origin',{}).get('kind')=='delegated_task')
        state=next(m for m in first if m.additional_kwargs.get('context_origin',{}).get('kind')=='business_state')
        self.assertIn(original,state.content)
        self.assertNotIn('保存学习计划',delegated.content)
        self.assertIn('expected_output',delegated.content)
        self.assertNotIn('study_plan',model.menus[0])
        self.assertFalse(item['result']['receipts'])

    async def test_real_current_deliverable_gap_is_not_suppressed(self):
        _,_,item,_=await self.run_research(partial=True)
        self.assertEqual(item['status'],'incomplete',item)
        self.assertTrue(item['result']['successful_operations'])
        self.assertTrue(item['result']['handoff']['gaps'])
        self.assertIn('第二篇',str(item['result']['handoff']['gaps']))


if __name__ == '__main__':
    unittest.main()
