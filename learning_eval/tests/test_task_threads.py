"""Task directory, authorization and checkpoint regression tests without provider calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from contextlib import closing
import json
from companion_harness import store_backend as storage
import unittest

from langchain_core.messages import HumanMessage
from langgraph.graph import StateGraph, MessagesState, START, END

from agent_core.coordination import TaskManager, manager_tools
from agent_core.task_threads import TaskThreads, run_thread
from agent_core.agents import ScopedTools
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from companion_harness.jobs import JobStore
from companion_harness.document_errors import DocumentError


class TaskThreadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = SimpleNamespace(root=self.root, user_id='u', project_id='p', thread_id='s', character_id='c')
        self.catalog = TaskThreads(self.workspace)
        self.item = dict(task_id='b', agent='practice', status='success', revision=1,
                         original_task='查错题', task='查错题', tool_scope=[], graph_thread='task:b',
                         request_id='first', created_request_id='first', result={'summary':'原交付'})
        self.catalog.save(self.item)
        self.manager = TaskManager(self.root / 'next')
        self.manager.task_threads = self.catalog
        self.tools = {t.name:t for t in manager_tools(self.manager)}

    async def test_lookup_update_retry_and_scope(self):
        self.assertEqual((await self.tools['list_tasks'].ainvoke({}))['tasks'][0]['task_id'], 'b')
        self.assertEqual((await self.tools['check_task'].ainvoke({'task_id':'b'}))['summary'], '原交付')
        for field in ('thread_id', 'project_id', 'character_id', 'user_id'):
            other = TaskThreads(SimpleNamespace(**{**vars(self.workspace), field:'other'}))
            self.assertFalse(other.page(1,0)['tasks'])
            with self.assertRaises(DocumentError):
                other.get('b')
        args = dict(task_id='b', instruction='核实第二题', expected_output='返回核实依据')
        with self.assertRaises(DocumentError):
            await self.tools['update_task'].ainvoke({**args,'tool_scope':[{'name':'write_note','actions':['create']}]})
        self.assertEqual(self.catalog.get('b')['revision'],1)
        executions = []
        async def runner(agent, task, task_id):
            executions.append((agent, task, task_id))
            return {'summary':'核实完成'}
        self.manager.runner = runner
        first = await self.tools['update_task'].ainvoke(args)
        again = await self.tools['update_task'].ainvoke(args)
        self.assertTrue(again['duplicate'])
        await self.manager.handles['b']
        self.assertEqual(first['task_id'], 'b')
        self.assertEqual(executions,[('practice','核实第二题','b')])
        self.assertEqual(self.catalog.get('b')['revision'],2)
        self.catalog.save(self.item)
        self.assertEqual(self.catalog.get('b')['result']['summary'],'核实完成')
        with self.assertRaises(DocumentError):
            self.catalog.advance(self.item, {**self.item,'revision':2})

    async def test_continue_with_original_skill_revision_and_an_additional_binding(self):
        from agent_core.project_skills import ProjectSkills
        from agent_core.skill_runtime import SkillRuntime
        store = ProjectSkills(self.workspace)
        doc = '---\nname: quiz-proof\ndescription: 验收\n---\n旧规则'
        first = store.save(doc, ['practice'])
        self.item.update(skill_id='quiz-proof', skill_content_sha256=first['content_sha256'])
        self.catalog.save(self.item)  # legacy singular JSON
        store.save(doc.replace('旧规则','新规则'), ['practice'], expected_hash=first['content_sha256'])
        store.save(doc.replace('quiz-proof','quiz-format'), ['practice'])
        self.manager.skill_runtime = SkillRuntime(ProjectSkills(self.workspace))
        async def runner(agent, task, task_id):
            return {'summary':'完成'}
        self.manager.runner = runner
        self.manager.update_task('b', '继续查', '提交依据', None, skill_ids=['quiz-format'])
        await self.manager.handles['b']
        latest = self.catalog.get('b')
        self.assertEqual(latest['skill_ids'], ['quiz-proof','quiz-format'])
        self.assertEqual(latest['skill_versions']['quiz-proof'], first['content_sha256'])
        self.assertEqual(self.manager.skill_runtime.registry.get('quiz-proof').body, '旧规则')

    async def test_busy_and_missing_thread(self):
        for status, locator, code in [('running','task:b','task_busy'),('failed',None,'checkpoint_missing')]:
            self.catalog.save({**self.item,'status':status,'graph_thread':locator})
            with self.assertRaises(DocumentError) as caught:
                self.manager.update_task('b','核实','返回结果',None)
            self.assertEqual(caught.exception.code,code)

    def test_reopen_older_json_and_reject_concurrent_change(self):
        with closing(storage.connect(self.catalog.path)) as db, db:
            db.execute('UPDATE task_threads SET record=?',(json.dumps(self.item,indent=2),))
        reopened = TaskThreads(self.workspace)
        old = reopened.get('b')
        changed = {**old,'revision':2,'task':'新要求'}
        reopened.advance(old,changed)
        self.assertEqual(self.catalog.get('b')['task'],'新要求')
        with self.assertRaises(DocumentError):
            self.catalog.advance(old,changed)

    @staticmethod
    def factory(saver):
        graph = StateGraph(MessagesState)
        graph.add_node('worker',lambda state: {'messages':[]})
        graph.add_edge(START,'worker')
        graph.add_edge('worker',END)
        return graph.compile(checkpointer=saver)

    async def test_durable_first_turn_can_be_extended_without_reusing_old_completion_receipts(self):
        store = JobStore(self.root/'jobs.sqlite','u')
        job = store.create('session','p','s','查错题','first')
        claim = store.claim(job['job_id'],'session',job['revision'],'command')
        self.addCleanup(claim.close)
        durable = DurableContext(claim, RunControl())
        await durable.graph_run(self.factory, {'messages':[HumanMessage(content='查错题')]}, {}, 'b',
                                checkpoint_path=self.catalog.graphs)
        thread = durable.load('graph-thread:b')['thread_id']
        item = {**self.item,'graph_thread':thread,'revision':2}
        self.manager.tasks['b'] = item
        with durable.bind():
            scope = ScopedTools([], self.manager, 'b')
            self.assertNotEqual(scope.lane, 'b')
            result = await run_thread(self.factory, {'messages':[HumanMessage(content='核实第二道')]},
                                      {}, item, self.manager)
        self.assertEqual(item['graph_thread'],thread)
        self.assertEqual([m.content for m in result['messages']],['查错题','核实第二道'])

    async def test_append_replay_and_missing_checkpoint(self):

        async def run(item, text):
            return await run_thread(self.factory, {'messages':[HumanMessage(content=text)]}, {}, item, self.manager)
        await run(self.item, '旧委派')
        item = {**self.item,'revision':2}
        await run(item, '新要求')
        replay = await run(item, '新要求')
        self.assertEqual([m.content for m in replay['messages']], ['旧委派','新要求'])
        with self.assertRaises(DocumentError) as caught:
            await run({**item, 'graph_thread':'missing'}, '核实')
        self.assertEqual(caught.exception.code,'checkpoint_missing')
