"""角色拒绝边界回归。旧自动改派测试已归档到 reports/model-gap-recovery-20261026；新模型补派合同见 test_task_gaps。"""
import asyncio
import copy
from dataclasses import asdict
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage
from agent_core.agents import ScopedTools, make_runner
from agent_core.context import TurnContext
from agent_core.coordination import TaskManager
from agent_core.tools import build_tools
from agent_core.tool_catalog import union_tools
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.test_core_ablation import ScriptModel


def tool_call(kind='practice_archive', query='循环', identifier='wrong-1'):
    return {'name':'record_search','args':{'resource_type':kind,'query':query},
            'id':identifier,'type':'tool_call'}


class RoleRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ws = ProjectWorkspace(self.root/'workspace','test-user','test-project','test-thread')
        self.manager = TaskManager(self.root/'request', concurrency=2)
        self.manager.workspace = self.ws
        self.manager.turn = TurnContext(self.ws.user_id,self.ws.thread_id,'m','查询循环的练习和学习记录，只读。')

        self.ws.practice.start(self.ws.thread_id,'seed','循环终点如何处理？','循环')
        self.ws.learning.record('循环','review','边界需要复习')

    async def asyncTearDown(self):
        await self.manager.close()
        self.temp.cleanup()

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('agent_core.role_recovery'),
                             '缺少把角色拒绝升级为可核验改派的运行时协议')
        from agent_core import role_recovery
        return role_recovery

    async def rejected_scope(self):
        tools=union_tools(build_tools(self.ws))
        self.manager.tasks['origin']={'agent':'learning','status':'incomplete'}
        scope=ScopedTools(tools,self.manager,'origin')
        request=SimpleNamespace(tool_call=tool_call())
        lookup={t.name:t for t in tools}
        async def handler(req):
            result=await lookup[req.tool_call['name']].ainvoke(req.tool_call['args'])
            return ToolMessage(content=json.dumps(result,ensure_ascii=False),tool_call_id=req.tool_call['id'])
        message=await scope.awrap_tool_call(request,handler)
        return scope,message

    async def test_rejection_retains_machine_readable_route_and_no_source_access(self):
        from record_search import RecordSearch
        with patch.object(RecordSearch,'search',side_effect=AssertionError('越权前不能访问索引或原表')):
            scope,message=await self.rejected_scope()
        self.assertEqual(message.status,'error')
        self.assertFalse(scope.tool_errors)
        payload=json.loads(message.content)
        self.assertEqual(payload['error']['code'],'record_role_mismatch')
        self.assertEqual(payload['error']['required_owner'],'practice')
        self.assertEqual(next(iter(scope.operation_outcomes.values()))['outcome'],'denied')





    async def test_normal_success_does_not_spawn_repair(self):
        self.api()
        async def runner(*args):return {'status':'completed','summary':'正常结果','errors':[]}
        self.manager.runner=runner
        self.manager.start('research','查笔记','normal')
        await self.manager.wait()
        self.assertEqual(len(self.manager.tasks),1)




    async def test_valid_learning_observation_and_write_receipt_survive_rejection(self):
        scope,_=await self.rejected_scope()
        scope._observe('learning_records',{'action':'list'},{'source':'learning_records','query_status':'found',
            'scope':'本项目','count':1,'records':[{'record_id':1,'topic':'循环','detail':'边界需要复习'}]})
        scope.receipts.append({'saved':True,'note_id':'already-committed'})
        self.assertEqual(scope.source_checks()['learning_records']['observations'][0]['records'][0]['record_id'],1)
        self.assertEqual(scope.receipts[0]['note_id'],'already-committed')







    async def test_malformed_route_parameters_are_safely_rejected(self):
        api=self.api()
        for args in ({'resource_type':[]},{'resource_type':{}},{'resource_type':True},
                {'resource_type':'practice_archive','query':[]},
                {'resource_type':'practice_archive','query':'循环','limit':True},
                {'resource_type':'practice_archive','query':'循环','limit':1000},
                {'resource_type':'practice_archive','query':'循环','action':'delete'}):
            with self.subTest(args=args):self.assertIsNone(api.canonical(args))




if __name__=='__main__':unittest.main()
