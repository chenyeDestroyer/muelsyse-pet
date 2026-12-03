"""Cross-request supervisor replay with deterministic decisions and real SQLite/tool reads."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage
from agent_core.context import bind_turn
from agent_core.context_assembly import RequestContext
from agent_core.coordination import TaskManager, manager_tools, run_supervisor_result
from agent_core.evidence import query_observation, source_checks
from agent_core.supervisor_history import read_event, read_turns
from agent_core.tool_catalog import CURRENT_ACTOR
from agent_core.tools import build_tools
from agent_core.workspace import Workspace


def dispatch(agent, key, task, tool, actions):
    return {'name': 'start_task', 'id': key, 'args': {'agent': agent, 'key': key, 'task': task,
            'expected_output': '返回实际读取的数据及编号', 'tool_scope': [{'name': tool, 'actions': actions}]}}


def live_deliveries(messages):
    for message in messages:
        if isinstance(message, ToolMessage):
            data = json.loads(message.content)
        elif isinstance(message.content, str) and message.content.startswith(('后台事件（参考数据）：', '继续处理后台结果：')):
            data = json.loads(message.content.split('：', 1)[1])
        else:
            continue
        yield from data.get('events', [])


def saved_deliveries(history):
    for row in history:
        if row['role'] != 'program':
            continue
        event = row['event'].get('facts', row['event'])
        yield from event.get('delivery', {}).get('events', [])
        for receipt in event.get('replies', []):
            yield from receipt['result'].get('events', [])


def candidate_rows(delivery):
    return delivery['result']['source_checks']['record_candidates']['observations'][0]['candidates']


class ScriptedModel:
    def __init__(self, decide):
        self.decide = decide

    def bind_tools(self, tools, **kwargs):
        return self

    async def ainvoke(self, messages, **kwargs):
        return self.decide(messages)


class SupervisorHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch('agent_core.budget._local_encoding', return_value=None))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ws = Workspace(self.root)
        self.calls = []
        self.ranking = []
        self.question_id = None
        self.b_task = None

    async def turn(self, message_id, question, decide):
        # Reopen the workspace to prevent accidental dependence on the previous manager.
        ws = Workspace(self.root)
        manager = TaskManager(self.root / 'requests' / message_id)
        manager.workspace = ws
        groups = manager.tool_groups = build_tools(ws)


        async def run_role(agent, task, task_id):
            if agent == 'research':
                name, args = 'list_notes', {}
            elif task.startswith('读原题 '):
                name, args = 'practice_records', {'action': 'read', 'archive_id': task.split()[1]}
            else:
                self.b_task = task_id
                name, args = 'record_search', {'action': 'search', 'resource_type': 'practice_archive', 'query': '属性'}
            tool = next(t for t in groups[agent] if t.name == name)
            token = CURRENT_ACTOR.set(agent)
            try:
                with bind_turn(manager.turn):
                    payload = await tool.ainvoke(args)
            finally:
                CURRENT_ACTOR.reset(token)
            self.calls.append((name, args))
            if name == 'record_search':
                self.ranking = [row['archive_id'] for row in payload['candidates']]
            return {'status': 'completed', 'summary': payload.get('question', '已查到。'),
                    'source_checks': source_checks([name], [query_observation(name, args, payload)])}

        manager.runner = run_role
        result = await run_supervisor_result(ScriptedModel(decide), manager, question,
                                             message_id=message_id, max_decisions=8)
        self.assertEqual(result['status'], 'completed', result)
        return manager, result

    async def test_second_displayed_question_after_two_intervening_turns(self):
        for key, text in [('one', '实例属性写在何处？'), ('two', '类属性由谁共享？')]:
            archive = self.ws.practice.start('fixtures', key, text, '属性' + key)
            attempt = self.ws.practice.begin_attempt(archive, key + '-answer', '不知道')
            self.ws.practice.complete_attempt(archive, attempt['attempt_id'], '需要复习', {'verdict': 'incorrect'})

        def first(messages):
            if not any(isinstance(m, AIMessage) for m in messages):
                return AIMessage('', tool_calls=[
                    dispatch('research', 'a', '查笔记', 'list_notes', []),
                    dispatch('practice', 'b', '查错题', 'record_search', ['search'])])
            delivery = next((e for e in live_deliveries(messages) if e['agent'] == 'practice'), None)
            if not delivery:
                return AIMessage(content="")
            a, b = candidate_rows(delivery)
            return AIMessage('错题列表\n1. ' + b['topic'] + '\n2. ' + a['topic'])

        _, reply = await self.turn('initial', '列出笔记和错题', first)
        self.assertNotIn(self.ranking[0], reply['answer'])
        for key in ('天文', '地理'):
            await self.turn(key, '聊聊' + key, lambda _: AIMessage('聊过了。'))

        def followup(messages):
            packet = next(m for m in messages if m.additional_kwargs.get('context_origin', {}).get('kind') == 'assembled_background')
            items = json.loads(packet.content.split('\n', 1)[1])
            history = next(i['content'] for i in items if i['source_id'] == 'initial' and i['kind'] == 'history_pair')
            public = [entry['text'] for entry in history if entry['role'] == 'ai']
            self.assertEqual(public, [reply['answer']])
            completed = next(e for e in saved_deliveries(history) if e['agent'] == 'practice')
            self.assertEqual(completed['task_id'], self.b_task)
            second_topic = public[0].split('2. ')[1].strip()
            self.question_id = next(row['archive_id'] for row in candidate_rows(completed) if row['topic'] == second_topic)
            if not any(isinstance(m, AIMessage) for m in messages):
                return AIMessage('', tool_calls=[dispatch('practice', 'read', '读原题 ' + self.question_id,
                                                        'practice_records', ['read'])])
            if self.calls[-1][0] != 'practice_records':
                return AIMessage(content="")
            # Read the evidence returned to this supervisor, never the fixture database.
            for event in live_deliveries(messages):
                if event['agent'] == 'practice':
                    return AIMessage(event['result']['summary'])
            return AIMessage('等待交付')

        manager, answer = await self.turn('followup', '刚才列表第二道错题的原话是什么？', followup)
        self.assertIn(self.ws.practice.read(self.ranking[0])['question'], answer['answer'])
        self.assertCountEqual([name for name, _ in self.calls], ['list_notes', 'record_search', 'practice_records'])
        self.assertEqual(self.calls[-1][1]['archive_id'], self.ranking[0])
        # Four short turns stay full until the token threshold.
        scope = manager.context.scope
        first_turn = read_turns(self.ws.conversation, scope, None)['initial']
        self.assertFalse(first_turn['compacted'])
        self.assertIn(self.b_task, json.dumps(first_turn['events']))
        reader = next(t for t in manager_tools(manager) if t.name == 'read_supervisor_event')
        original = await reader.ainvoke(first_turn['events'][0]['receipt_ref'])
        self.assertEqual([c['id'] for c in original['event']['calls']], ['a', 'b'])
        exchange = await reader.ainvoke({'message_id': 'initial'})
        self.assertEqual(exchange['exchange'][-1]['text'], reply['answer'])
        for field in ('thread_id', 'project_id', 'character_id'):
            self.assertFalse(read_event(self.ws.conversation, {**scope, field: 'elsewhere'}, 'initial', 0)['ok'])

    async def test_long_delivery_reference_legacy_history_and_replay(self):
        ws = self.ws
        store = ws.conversation
        thread = ws.thread_id
        store.add_user(thread, '升级前的问题', 'legacy')
        store.add_assistant(thread, 'legacy', '升级前的原答')
        scope = {'user_id': store.user_id, 'thread_id': thread, 'project_id': str(ws.root), 'character_id': ''}
        body = '长材料原文' * 2000
        event = {'kind': 'task_delivery', 'delivery': {'events': [
            {'task_id': 'B', 'result': {'summary': '查到材料', 'body': body}}]}}
        store.add_user(thread, '查材料', 'long')
        history = {'project_id': scope['project_id'], 'events': [event]}
        for _ in range(2):
            store.add_assistant(thread, 'long', '给用户看的结论', supervisor_history=history)
        # Repeat delivery cannot create a second history row.
        from agent_core.context_compaction import CompactionPolicy
        self.assertFalse(read_turns(store, scope, 'next')['long']['compacted'])
        turns = read_turns(store, scope, 'next', policy=CompactionPolicy(soft_input_tokens=1000))
        self.assertEqual(list(turns), ['long'])
        projected, = turns['long']['events']
        self.assertNotIn(body, str(projected))
        self.assertIn('B', str(projected['facts']))
        self.assertEqual(read_event(store, scope, **projected['receipt_ref'])['event'], event)
        manager, _ = await self.turn('next', '聊聊别的', lambda _: AIMessage('好。'))
        from langchain_core.messages import HumanMessage
        for actor in ('supervisor', 'single', 'research'):
            messages = manager.context.assemble([HumanMessage('当前问题')], actor=actor, step=1)
            text = '\n'.join(m.content for m in messages)
            if actor != 'research':
                self.assertEqual(text.count('升级前的原答'), 1)
                self.assertEqual(text.count('给用户看的结论'), 1)
            self.assertEqual('receipt_ref' in text, actor == 'supervisor')

    async def test_plain_chat_and_duplicate_request(self):
        _, result = await self.turn('same', '你好', lambda _: AIMessage('你好呀'))
        def should_not_run(_):
            self.fail('已发布的请求不能再调模型')
        manager, replayed = await self.turn('same', '你好', should_not_run)
        self.assertTrue(replayed['replayed'])
        self.assertEqual(replayed['answer'], result['answer'])
        context = RequestContext(self.ws, '新问题', {}, manager)
        self.assertEqual(list(read_turns(self.ws.conversation, context.scope, 'new')), ['same'])

