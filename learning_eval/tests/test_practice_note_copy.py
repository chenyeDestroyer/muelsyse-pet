"""原题复制契约：真实仓库、字节比较、依赖门禁；不请求模型。"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_core.tools import build_tools
from agent_core.context import TurnContext, bind_turn
from agent_core.coordination import TaskManager
from companion_harness.workspace import ProjectWorkspace
from conversation_service import AgentConversation


class CopyTests(unittest.TestCase):
    def test_specialist_search_schema_only_advertises_its_resources(self):
        from agent_core import tool_catalog
        self.assertTrue(hasattr(tool_catalog,'specialist_tools'))
        groups=build_tools(self.ws)
        from pydantic import ValidationError
        for role,valid,invalid in [('practice','practice_archive','learning_record'),('learning','learning_record','practice_archive')]:
            original=next(t for t in groups[role] if t.name=='record_search')
            scoped=next(t for t in tool_catalog.specialist_tools(groups[role],role) if t.name=='record_search')
            self.assertIs(original.func,scoped.func)
            scoped.get_input_schema().model_validate({'resource_type':valid,'query':'查询'})
            with self.assertRaises(ValidationError):scoped.get_input_schema().model_validate({'resource_type':invalid})
            original.get_input_schema().model_validate({'resource_type':invalid})
        tool_catalog.union_tools(groups)  # 原工具目录和单Agent并集仍保持一致。

    def test_handoff_preserves_copy_source_and_new_note_id(self):
        import re
        from agent_core.task_handoff import receipt,REFERENCE_PATTERN
        nid='practice-'+'a'*32
        result=receipt({'saved':True,'note_id':nid,'source_archive_id':'b'*24})
        self.assertEqual(result['source_archive_id'],'b'*24)
        self.assertIn(nid,re.findall(REFERENCE_PATTERN,'请读取 '+nid))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')
        self.turn = TurnContext('u', 't', 'm', '创建一道题，并将原题逐字保存为笔记')
        AgentConversation(self.ws.conversation).user('t', self.turn.original_text, message_id='m')
        self.tools = {t.name:t for t in build_tools(self.ws)['learning']}

    def create(self, question, key='q', turn=None):
        return self.ws.workflow.create(turn or self.turn, '边界测试', question, '答案不应复制', '评分不应复制', key, 'standalone')['archive_id']

    def copy(self, archive_id, key='copy'):
        self.assertIn('save_practice_note', self.tools, '缺少不让模型抄写题干的复制入口')
        with bind_turn(self.turn):
            return self.tools['save_practice_note'].invoke({'archive_id':archive_id, 'operation_key':key})

    def test_exact_long_unicode_formula_and_last_sentence(self):
        question = '  原始开头\r\n\n$$x^2 + y^2 = 1$$\n' + ('条件\tα😀，不要归一化。\n' * 390) + '\n最后一句：请说明为什么。  \n'
        aid = self.create(question)
        result = self.copy(aid)
        raw = self.ws.notes.read(result['note_id']).path.read_bytes()
        self.assertEqual(raw[result['body_offset_bytes']:], question.encode('utf-8'))
        self.assertEqual(result['content_sha256'], hashlib.sha256(question.encode('utf-8')).hexdigest())
        self.assertEqual(result['source_archive_id'], aid)
        self.assertNotIn('答案不应复制', raw.decode('utf-8'))
        self.assertNotIn('评分不应复制', raw.decode('utf-8'))
        self.assertEqual(self.copy(aid), result)
        self.assertEqual(len(self.ws.notes.list()), 1)
        self.ws.notes.read(result['note_id']).path.write_text('用户之后编辑过，不能覆盖', encoding='utf-8')
        self.ws.receipts_path.write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError): self.copy(aid)
        self.assertEqual(len(self.ws.notes.list()), 1)

    def test_missing_or_other_project_source_creates_nothing(self):
        aid = self.create('已提交原题')
        with self.assertRaises(ValueError): self.copy('invented-id')
        other = ProjectWorkspace(Path(self.tmp.name), 'u', 'other', 't')
        self.tools = {t.name:t for t in build_tools(other)['learning']}
        with self.assertRaises(ValueError): self.copy(aid)
        self.assertEqual(other.notes.list(), [])
        self.assertEqual(self.ws.notes.list(), [])

    def test_no_content_argument_and_readonly_guard(self):
        self.assertIn('save_practice_note', self.tools)
        self.assertNotIn('content', self.tools['save_practice_note'].args)
        aid = self.create('不能提前抄写的题干')
        with bind_turn(TurnContext('u','t','m2','只读，不要保存笔记')):
            with self.assertRaises(ValueError):
                self.tools['save_practice_note'].invoke({'archive_id':aid,'operation_key':'readonly'})
        self.assertEqual(self.ws.notes.list(), [])

    def test_reopen_after_missing_receipt_reuses_exact_file(self):
        aid = self.create('重启后仍是同一道题。最后一句也保留。')
        result = self.copy(aid)
        # 模拟文件已写、回执未落盘时进程退出，而非声称真实杀进程。
        self.ws.receipts_path.write_text('{}', encoding='utf-8')
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')
        self.tools = {t.name:t for t in build_tools(self.ws)['learning']}
        self.assertEqual(self.copy(aid), result)
        self.assertEqual(len(self.ws.notes.list()), 1)

    def test_real_process_exit_between_file_and_receipt(self):
        import subprocess
        import sys
        aid=self.create('真实进程退出测试\n$$a+b=c$$\n最后一句不能丢。')
        program='''
import os,sys
from pathlib import Path
from companion_harness.workspace import ProjectWorkspace
from agent_core.context import TurnContext
from agent_core.practice_notes import save_practice_note
ws=ProjectWorkspace(Path(sys.argv[1]),'u','p','t')
def crash(kind,key,arguments,action):
    action()
    os._exit(23)
ws.once=crash
save_practice_note(ws,TurnContext('u','t','m','创建一道题，并将原题逐字保存为笔记'),sys.argv[2],'copy')
'''
        result=subprocess.run([sys.executable,'-c',program,self.tmp.name,aid],capture_output=True,timeout=35)
        self.assertEqual(result.returncode,23,result.stderr.decode('utf-8',errors='replace'))
        self.assertEqual(len(self.ws.notes.list()),1)
        receipt=self.copy(aid)
        raw=self.ws.notes.read(receipt['note_id']).path.read_bytes()
        self.assertEqual(raw[receipt['body_offset_bytes']:], self.ws.practice.read(aid)['question'].encode('utf-8'))
        self.assertEqual(len(self.ws.notes.list()),1)

    def test_different_source_same_key_and_changed_cached_file_rejected(self):
        aid=self.create('第一题')
        receipt=self.copy(aid)
        new_turn=TurnContext('u', 't', 'next', '另外创建一道独立题目。')
        AgentConversation(self.ws.conversation).user('t', new_turn.original_text, message_id='next')
        second=self.create('第二题',key='second',turn=new_turn)
        with self.assertRaises(ValueError):self.copy(second)
        self.ws.notes.read(receipt['note_id']).path.write_text('用户编辑',encoding='utf-8')
        with self.assertRaises(ValueError):self.copy(aid)
        self.assertEqual(len(self.ws.notes.list()),1)

    def test_concurrent_same_operation_has_one_file(self):
        from concurrent.futures import ThreadPoolExecutor
        from agent_core.practice_notes import save_practice_note
        aid=self.create('并发复制同一原题')
        with ThreadPoolExecutor(max_workers=6) as pool:
            results=list(pool.map(lambda _:save_practice_note(self.ws,self.turn,aid,'concurrent'),range(6)))
        self.assertTrue(all(r==results[0] for r in results))
        self.assertEqual(len(self.ws.notes.list()),1)


class DependencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_explicit_edge_resolved_from_actual_receipt_only(self):
        with tempfile.TemporaryDirectory() as root:
            manager=TaskManager(Path(root))
            self.assertTrue(hasattr(manager,'resolve_copy_dependency'))
            manager.tasks={'p':{'request_id':manager.request_id,'agent':'practice','status':'success',
                'result':{'summary':'fake-id','receipts':[{'saved':True,'archive_id':'real'}]}},
                'c':{'task_id':'c','request_id':manager.request_id,'agent':'learning','after_task_id':'',
                     'task':'保存','status':'success','result':{}}}
            manager.keys[manager.request_id+':consumer']='c'
            self.assertEqual(manager.resolve_copy_dependency('c','fake-id'),'')
            self.assertEqual(manager.resolve_copy_dependency('c','real'),'p')
            self.assertEqual(manager.tasks['c']['after_task_id'],'p')
            self.assertEqual(manager.start('learning','保存','consumer')['task_id'],'c')

    async def test_missing_topic_rejection_kept_after_valid_question_save(self):
        from types import SimpleNamespace
        from agent_core.agents import ScopedTools
        with tempfile.TemporaryDirectory() as root:
            ws=ProjectWorkspace(Path(root),'u','p','t')
            AgentConversation(ws.conversation).user('t','出题并保存笔记',message_id='m')
            tool=next(t for t in build_tools(ws)['practice'] if t.name=='practice_records')
            manager=SimpleNamespace(tasks={},request_id='topic-test',log=lambda *a,**k:None)
            scope=ScopedTools([tool],manager,'practice',actor='practice')
            async def invoke(args,cid):
                call={'name':'practice_records','type':'tool_call','id':cid,'args':args}
                return await scope.awrap_tool_call(SimpleNamespace(tool_call=call),lambda req:tool.ainvoke(req.tool_call))
            args={'action':'create','question':'相同题干及末句','operation_key':'q','mode':'standalone'}
            with bind_turn(TurnContext('u','t','m','出题并保存笔记')):
                self.assertEqual((await invoke(args,'missing')).status,'error')
                saved = await invoke({**args,'topic':'沟通'},'repaired')
                self.assertTrue(json.loads(saved.content)['saved'])
            self.assertFalse(scope.tool_errors)
            self.assertFalse(scope.write_errors)
            self.assertEqual(scope.operation_outcomes['missing']['outcome'], 'rejected')
            self.assertEqual(scope.operation_outcomes['repaired']['outcome'], 'saved')

    async def test_wrong_archive_not_in_dependency_receipt_is_blocked(self):
        from types import SimpleNamespace
        from agent_core.agents import ScopedTools
        with tempfile.TemporaryDirectory() as root:
            manager=TaskManager(Path(root))
            manager.tasks={'parent':{'request_id':manager.request_id,'status':'success',
                'result':{'receipts':[{'saved':True,'archive_id':'correct'}]}},
                'child':{'agent':'learning','after_task_id':'parent'}}
            ws=ProjectWorkspace(Path(root)/'workspace','u','p','t')
            tool=next(t for t in build_tools(ws)['learning'] if t.name=='save_practice_note')
            scope=ScopedTools([tool],manager,'child')
            async def never(request):raise AssertionError('错误编号不应进入写入工具')
            call={'name':'save_practice_note','type':'tool_call','id':'wrong','args':{'archive_id':'another','operation_key':'x'}}
            result=await scope.awrap_tool_call(SimpleNamespace(tool_call=call),never)
            self.assertEqual(result.status,'error')
            self.assertEqual(scope.receipts,[])

    async def test_durable_cache_rechecks_actual_note(self):
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        from learning_eval.tests.test_tool_recovery_simplification import Request,call
        with tempfile.TemporaryDirectory() as root:
            ws=ProjectWorkspace(Path(root)/'workspace','u','p','t')
            store=JobStore(Path(root)/'jobs.sqlite','u')
            job=store.create('s','p','t','将原题保存笔记','m')
            claim=store.claim(job['job_id'],'s',job['revision'],'first')
            try:
                ctx=DurableContext(claim,RunControl());ctx.configure(ws,{'fixture':1})
                aid=ws.practice.start('t','seed','原题正文','测试')
                tool=next(t for t in build_tools(ws)['learning'] if t.name=='save_practice_note')
                request=Request(call('save_practice_note','copy',archive_id=aid,operation_key='copy'))
                async def execute(req):return await tool.ainvoke(req.tool_call)
                with bind_turn(TurnContext('u','t','m','将原题保存笔记')):
                    first=await ctx.tool(request,execute,'learning')
                    second=await ctx.tool(request,execute,'learning')
                    self.assertEqual(first.content,second.content)
                    receipt=json.loads(first.content)
                    ws.notes.read(receipt['note_id']).path.write_text('编辑后不同',encoding='utf-8')
                    with self.assertRaises(ValueError):await ctx.tool(request,execute,'learning')
                self.assertEqual(len(ws.notes.list()),1)
            finally:claim.close()

    async def test_record_missing_key_rejection_preserved_beside_successes(self):
        from types import SimpleNamespace
        from agent_core.agents import ScopedTools
        with tempfile.TemporaryDirectory() as root:
            ws=ProjectWorkspace(Path(root),'u','p','t')
            tool=next(t for t in build_tools(ws)['learning'] if t.name=='learning_records')
            manager=SimpleNamespace(tasks={},request_id='record-test',log=lambda *a,**k:None)
            scope=ScopedTools([tool],manager,'record',actor='learning')
            async def invoke(args, cid):
                call={'name':'learning_records','type':'tool_call','id':cid,'args':args}
                return await scope.awrap_tool_call(SimpleNamespace(tool_call=call),lambda req:tool.ainvoke(req.tool_call))
            args={'action':'record','topic':'沟通','status':'review','detail':'未复习'}
            failed=await invoke(args,'missing-key')
            self.assertEqual(failed.status,'error')
            self.assertIn('operation_key',failed.content)
            await invoke({**args,'topic':'另一个主题','operation_key':'other'},'other')
            self.assertFalse(scope.tool_errors)  # 参数拒绝没有执行，不创建待修副作用。
            self.assertEqual(scope.operation_outcomes['missing-key']['outcome'], 'rejected')
            saved = await invoke({**args,'operation_key':'correct'},'correct')
            self.assertTrue(json.loads(saved.content)['saved'])
            self.assertFalse(scope.tool_errors)
            self.assertFalse(scope.write_errors)
            self.assertEqual(scope.operation_outcomes['missing-key']['outcome'], 'rejected')
            self.assertEqual(scope.operation_outcomes['other']['outcome'], 'saved')
            self.assertEqual(scope.operation_outcomes['correct']['outcome'], 'saved')

    async def test_dependent_dispatch_requires_success_and_injects_receipt(self):
        import asyncio
        with tempfile.TemporaryDirectory() as root:
            manager = TaskManager(Path(root))
            gate = asyncio.Event()
            received=[]
            async def runner(agent, task, task_id):
                received.append(task)
                await gate.wait()
                return {'status':'completed','summary':'不可信摘要中另一份题干',
                        'receipts':[{'saved':True,'archive_id':'real-archive','question':'不要复制到委派正文'}]}
            manager.runner=runner
            producer=manager.start('practice','生成练习','producer')['task_id']
            try:
                with self.assertRaisesRegex(ValueError,'前置任务'):
                    manager.start('learning','保存原题','consumer',after_task_id=producer)
                self.assertEqual(len(manager.tasks),1)
                gate.set()
                await manager.handles[producer]
                child=manager.start('learning','保存原题','consumer',after_task_id=producer)['task_id']
                await manager.handles[child]
                self.assertIn('real-archive', received[-1])
                self.assertNotIn('不要复制到委派正文', received[-1])
                self.assertEqual(manager.tasks[child]['after_task_id'],producer)
                self.assertEqual(manager.start('learning','保存原题','consumer',after_task_id=producer)['task_id'],child)
                with self.assertRaises(ValueError): manager.start('learning','保存','missing',after_task_id='fake')
                manager.tasks[producer]['status']='failed'
                with self.assertRaises(ValueError): manager.start('learning','保存','failed',after_task_id=producer)
            finally:
                gate.set()
                await asyncio.gather(*manager.handles.values(), return_exceptions=True)


if __name__=='__main__':unittest.main()
