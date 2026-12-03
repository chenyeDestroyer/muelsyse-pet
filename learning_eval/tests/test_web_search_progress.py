import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

from agent_core.agents import ScopedTools
from agent_core.tools import build_tools
from agent_core.search_progress import SearchProgress
from web_search_service import answer_with_optional_search


def hit(url, snippet):
    return {'url': url, 'snippet': snippet, 'title': '网页'}


def search_call(number):
    return {'type': 'tool_call', 'name': 'web_search', 'id': f'call-{number}',
            'args': {'query': f'不同关键词 {number}'}}


class SearchProgressTests(unittest.TestCase):
    def test_reordering_tracking_links_and_new_evidence(self):
        progress = SearchProgress('web_search')
        a = hit('https://x.test/a?v=2', '说明 A')
        b = hit('https://x.test/b', '说明 B')
        self.assertEqual(progress.observe([a, b])['new_sources'], 2)
        duplicate = hit('https://X.test/a?utm_source=y&v=2', '说明   A')
        second = progress.observe([b, duplicate])
        self.assertEqual(second['source_changes'], ['repeat', 'repeat'])
        self.assertEqual(second['consecutive_without_new_evidence'], 1)
        third = progress.observe([hit(b['url'], '官方明确说不支持'), a, hit('https://x.test/a?v=3', '新版')])
        self.assertEqual(third['source_changes'], ['new_snippet', 'repeat', 'new_source'])
        self.assertEqual(third['consecutive_without_new_evidence'], 0)

    def test_only_completed_comparable_searches_count(self):
        progress = SearchProgress('web_search')
        self.assertIsNone(progress.observe_receipt({'query_status': 'unavailable', 'sources': []}))
        self.assertIsNone(progress.observe_receipt({'query_status': 'failed', 'sources': []}))
        self.assertEqual(progress.stale, 0)
        self.assertEqual(progress.observe([])['consecutive_without_new_evidence'], 1)
        self.assertEqual(progress.observe([{'title': '无可比网址'}])['source_changes'], ['uncompared'])
        self.assertEqual(progress.stale, 0)
        for _ in range(3):
            progress.observe([])
        self.assertTrue(progress.stopped)

    def test_local_searches_compare_evidence_without_closing_the_tool(self):
        cases = [
            ('search_notes', 'matches', {'id': 'a', 'excerpt': '原问'}, {'excerpt': '补充'}),
            ('knowledge_search', 'matches', {'knowledge_scope': 'project', 'document_id': 'p1',
             'citation': 'p1:2', 'excerpt': '原问'}, {'citation': 'p1:3'}),
            ('record_search', 'candidates', {'resource_type': 'practice_attempt', 'resource_id': 'r1',
             'source_version': '1', 'excerpt': '作答'}, {'source_version': '2'}),
        ]
        for name, field, row, changed in cases:
            with self.subTest(tool=name):
                tracker = SearchProgress(name)
                def observe(item):
                    return tracker.observe_receipt({field: [item], 'query_status': 'found'})
                self.assertEqual(observe(row)['source_changes'], ['new_source'])
                for _ in range(4):
                    same = observe({**row, 'score': 0.1})
                    self.assertEqual(same['source_changes'], ['repeat'])
                    self.assertFalse(same['search_stopped'])
                self.assertEqual(observe({**row, **changed})['source_changes'], ['new_snippet'])
                self.assertIsNone(tracker.observe_receipt({'query_status': 'found', 'snapshots': []}))

    def test_expanded_textbook_context_and_unchanged_business_results(self):
        from agent_core.tool_repeat import ToolProgress, ToolStall
        tracker = SearchProgress('knowledge_search')
        hit = {'document_id': 'p1', 'knowledge_scope': 'project', 'excerpt': '题干'}
        self.assertEqual(tracker.observe([hit])['new_sources'], 1)
        expanded = {**hit, 'context': {'content': '题干与解法'}}
        self.assertEqual(tracker.observe([expanded])['source_changes'], ['new_snippet'])
        self.assertEqual(tracker.observe([expanded])['source_changes'], ['repeat'])
        self.assertEqual(tracker.observe([hit])['source_changes'], ['repeat'])
        guard = ToolProgress()
        def observe(i):
            guard.observe([('knowledge_search', {'query': '题干'},
                           {'matches': [expanded], 'search_progress': {'consecutive_without_new_evidence': i}}, False)])
        for i in range(3):
            observe(i)
        with self.assertRaises(ToolStall):
            observe(3)


class ScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_note_progress_is_delivered_alongside_the_ranked_original_hits(self):
        retrieval = Mock()
        retrieval.search.return_value = [SimpleNamespace(note=SimpleNamespace(note_id='n1', title='笔记'),
                                                         excerpt='原文片段')]
        tools = build_tools(SimpleNamespace(notes=None), retriever=retrieval)['research']
        search = next(t for t in tools if t.name == 'search_notes')
        scope = ScopedTools([search], SimpleNamespace(tasks={}, log=Mock()), 'notes-task')
        for i in range(5):
            call = {**search_call(i), 'name': 'search_notes'}
            reply = await scope.awrap_tool_call(SimpleNamespace(tool_call=call),
                                                lambda req: search.ainvoke(req.tool_call))
            payload = json.loads(reply.content)
            self.assertEqual(payload['matches'][0]['id'], 'n1')
            self.assertEqual(payload['matches'][0]['excerpt'], '原文片段')
            self.assertEqual(payload['search_progress']['source_changes'],
                             ['new_source'] if i == 0 else ['repeat'])
        self.assertEqual(retrieval.search.call_count, 5)

    async def test_agent_loop_reads_progress_and_keeps_other_tools(self):
        from langchain.agents import create_agent
        from pydantic import Field
        from learning_eval.tests.test_tool_protocol import ScriptedModel

        class MenuModel(ScriptedModel):
            menus: list = Field(default_factory=list)

            def bind_tools(self, tools, **kwargs):
                self.menus.append([tool.name if hasattr(tool, 'name') else tool['name'] for tool in tools])
                return self

        notes, backend = Mock(), Mock()
        notes.list.return_value = []
        backend.search.return_value = [hit('https://x.test/a', '搜索片段')]
        tools = [t for t in build_tools(SimpleNamespace(notes=notes), web_backend=backend)['research']
                 if t.name in ('web_search', 'list_notes')]
        model = MenuModel(replies=[
            *(AIMessage(content='', tool_calls=[search_call(i)]) for i in range(4)),
            AIMessage(content='', tool_calls=[{'name': 'list_notes', 'args': {}, 'id': 'local'}]),
            AIMessage(content='依据已有来源回答。')])
        scope = ScopedTools(tools, SimpleNamespace(tasks={}, log=Mock()), None, actor='single')
        graph = create_agent(model=model, tools=tools, middleware=[scope])
        result = await graph.ainvoke({'messages': [HumanMessage(content='请联网查证，再列出我的笔记。')]})
        self.assertEqual(backend.search.call_count, 4)
        notes.list.assert_called_once()
        self.assertIn('web_search', model.menus[3])
        self.assertEqual(model.menus[4], ['list_notes'])
        self.assertTrue(json.loads(model.seen[4][-1].content)['search_progress']['search_stopped'])
        self.assertEqual(result['messages'][-1].content, '依据已有来源回答。')

    async def test_parallel_rephrasings_stop_only_this_task_and_keep_real_receipts(self):
        backend = Mock()
        row = hit('https://x.test/doc', '原文')
        backend.search.return_value = [row]
        tools = build_tools(SimpleNamespace(notes=None), web_backend=backend)['research']
        web = next(t for t in tools if t.name == 'web_search')
        manager = SimpleNamespace(tasks={}, log=Mock())
        scope = ScopedTools(tools, manager, 'task-A')

        async def run(current, index):
            request = SimpleNamespace(tool_call=search_call(index))
            return await current.awrap_tool_call(request, lambda req: web.ainvoke(req.tool_call))

        replies = await asyncio.gather(*(run(scope, i) for i in range(20)))
        success = [r for r in replies if r.status == 'success']
        self.assertEqual((len(success), backend.search.call_count), (4, 4))
        for reply in success:
            self.assertEqual(json.loads(reply.content)['sources'], [row])
        self.assertTrue(json.loads(success[-1].content)['search_progress']['search_stopped'])
        for reply in replies:
            if reply.status == 'error':
                body = json.loads(reply.content)
                self.assertEqual(body['error']['code'], 'web_search_no_new_evidence')
                self.assertEqual(body['execution_state'], 'not_started')
        other = await run(ScopedTools(tools, manager, 'task-B'), 21)
        self.assertEqual(json.loads(other.content)['search_progress']['new_sources'], 1)
        self.assertEqual(backend.search.call_count, 5)
        logs = [c.kwargs['search_progress'] for c in manager.log.call_args_list if 'search_progress' in c.kwargs]
        self.assertTrue(any(item['search_stopped'] for item in logs))

        receipts = [{'name': 'web_search', 'args': search_call(i)['args'],
                     'message': messages_to_dict([message])[0]} for i, message in enumerate(success)]
        durable = Mock()
        durable.lane_receipts.return_value = receipts
        with patch('agent_core.durable.CURRENT_JOB') as current:
            current.get.return_value = durable
            restored = ScopedTools(tools, manager, 'task-A')
        self.assertTrue(restored.search_progress['web_search'].stopped)
        durable.lane_receipts.assert_called_once_with('task-A')


class TutorTests(unittest.TestCase):
    def test_batch_keeps_all_call_ids_and_skips_redundant_backend_queries(self):
        model, backend = Mock(), Mock()
        calls = [search_call(i) for i in range(8)]
        model.bind_tools.return_value.invoke.return_value = AIMessage(content='', tool_calls=calls)
        model.invoke.return_value = AIMessage(content='查到了')
        backend.search.return_value = [hit('https://x.test/report', '原文')]
        answer_with_optional_search(model, [HumanMessage(content='请联网查证')], backend)
        replies = [m for m in model.invoke.call_args.args[0] if isinstance(m, ToolMessage)]
        self.assertEqual([r.tool_call_id for r in replies], [c['id'] for c in calls])
        self.assertEqual(backend.search.call_count, 4)
        self.assertTrue(json.loads(replies[3].content)['search_progress']['search_stopped'])
        self.assertTrue(all(r.status == 'error' for r in replies[4:]))
