import asyncio
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


class ScriptedModel:
    def __init__(self, build_response):
        self.build_response = build_response
        self.calls = []

    async def ainvoke(self, messages, **kwargs):
        from langchain_core.messages import AIMessage
        self.calls.append(messages)
        return AIMessage(content=json.dumps(self.build_response(messages), ensure_ascii=False))


class MemoryReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        from companion_harness.memory import MemoryStore
        self.store = MemoryStore(Path(self.temp.name) / 'memory.sqlite')

    def tearDown(self):
        self.temp.cleanup()

    async def test_tool_forget_records_current_user_message_and_never_fabricates_quote(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.tools import build_extra_tools
        from agent_core.context import TurnContext, bind_turn
        ws = ProjectWorkspace(Path(self.temp.name) / 'workspace', 'user', 'project', 'session')
        old = ws.memory.save('project:project', 'minutes', '每天30分钟', quote='每天30分钟', source_id='old')['memory']
        tool = next(t for t in build_extra_tools(ws)['learning'] if t.name == 'memory_profile')
        turn = TurnContext('user', 'session', 'forget-1', '请忘掉我之前每天学习30分钟的偏好')
        with bind_turn(turn):
            result = tool.invoke({'action':'forget', 'memory_id':old['id'], 'quote':'伪造的其他消息'})
        self.assertTrue(result['saved'])
        with closing(ws.memory.connect()) as db:
            revision = dict(db.execute('SELECT * FROM memory_revisions WHERE memory_id=? AND operation=?',
                                       (old['id'],'delete')).fetchone())
        self.assertEqual(revision['source_id'], 'forget-1')
        self.assertEqual(revision['quote'], turn.original_text)
        self.assertEqual(ws.memory.list('project:project'), [])

    async def test_forget_cannot_revoke_another_project(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.tools import build_extra_tools
        from agent_core.context import TurnContext, bind_turn
        ws = ProjectWorkspace(Path(self.temp.name) / 'workspace', 'user', 'project', 'session')
        other = ws.memory.save('project:other', 'minutes', '每天30分钟')['memory']
        tool = next(t for t in build_extra_tools(ws)['learning'] if t.name == 'memory_profile')
        with bind_turn(TurnContext('user','session','forget-1','请忘掉之前的偏好')):
            with self.assertRaises(ValueError):
                tool.invoke({'action':'forget','memory_id':other['id']})
        self.assertEqual(ws.memory.list('project:other')[0]['id'],other['id'])

    async def test_update_compares_old_memory_and_keeps_identity(self):
        old = self.store.save(
            'project:p', 'explanation_order', '先讲定义再举例。',
            quote='先讲定义', source_id='old-message')['memory']

        def response(messages):
            prompt = str(messages[0].content)
            self.assertIn(old['id'], prompt)
            self.assertIn('先讲定义再举例。', prompt)
            self.assertIn('"version": 1', prompt)
            return [{'op': 'update', 'memory_id': old['id'], 'expected_version': 1,
                     'content': '以后先举生活例子，再解释定义。',
                     'quote': '以后先举生活例子', 'scope': 'project'}]

        model = ScriptedModel(response)
        result = await self.store.learn(
            model, 'p', 'c', 'new-message', '以后先举生活例子，再解释定义。')

        rows = self.store.list('project:p')
        self.assertTrue(result['saved'])
        self.assertEqual(result['operations'][0]['op'], 'update')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], old['id'])
        self.assertEqual(rows[0]['version'], 2)
        self.assertEqual(rows[0]['content'], '以后先举生活例子，再解释定义。')

    async def test_create_delete_and_noop_are_distinct_operations(self):
        existing = self.store.save(
            'relationship:p:c', 'address_style', '称呼我为同学。',
            kind='relationship', quote='称呼我为同学', source_id='old')['memory']

        model = ScriptedModel(lambda _messages: [
            {'op': 'create', 'key': 'answer_visibility', 'content': '练习时先不要展示答案。',
             'quote': '练习时先不要展示答案', 'scope': 'project'},
            {'op': 'delete', 'memory_id': existing['id'], 'expected_version': 1,
             'quote': '不要再记住称呼偏好', 'scope': 'relationship'},
            {'op': 'noop', 'reason': '本轮其他内容不形成长期偏好'},
        ])
        result = await self.store.learn(
            model, 'p', 'c', 'message-ops',
            '练习时先不要展示答案。不要再记住称呼偏好。')

        self.assertEqual([item['op'] for item in result['operations']],
                         ['create', 'delete', 'noop'])
        self.assertEqual(len(self.store.list('project:p')), 1)
        self.assertEqual(self.store.list('relationship:p:c'), [])

    async def test_same_message_replays_receipt_without_second_model_call(self):
        model = ScriptedModel(lambda _messages: [
            {'op': 'create', 'key': 'detail_level', 'content': '解释得简洁一些。',
             'quote': '解释得简洁一些', 'scope': 'project'}])
        first = await self.store.learn(model, 'p', 'c', 'same-message', '以后解释得简洁一些。')
        second = await self.store.learn(model, 'p', 'c', 'same-message', '以后解释得简洁一些。')

        self.assertTrue(first['saved'])
        self.assertTrue(second['replayed'])
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(len(self.store.list('project:p')), 1)

    async def test_null_fields_and_invented_identity_are_rejected(self):
        model = ScriptedModel(lambda _messages: [
            {'op': 'create', 'key': None, 'content': None,
             'quote': '以后讲慢一点', 'scope': 'project'},
            {'op': 'update', 'memory_id': 'invented-id', 'expected_version': 1,
             'content': '讲慢一点。', 'quote': '以后讲慢一点', 'scope': 'project'},
        ])
        result = await self.store.learn(model, 'p', 'c', 'invalid-model-output', '以后讲慢一点。')

        self.assertFalse(result['saved'])
        self.assertEqual([item['status'] for item in result['operations']], ['rejected', 'rejected'])
        self.assertEqual(self.store.list('project:p'), [])

    async def test_stale_update_cannot_overwrite_newer_correction(self):
        old = self.store.save('project:p', 'detail_level', '详细解释。',
                              quote='详细解释', source_id='seed')['memory']
        old_started = asyncio.Event()
        release_old = asyncio.Event()

        class SlowOldModel:
            async def ainvoke(_self, messages, **kwargs):
                from langchain_core.messages import AIMessage
                old_started.set()
                await release_old.wait()
                return AIMessage(content=json.dumps([{
                    'op': 'update', 'memory_id': old['id'], 'expected_version': 1,
                    'content': '一般详细。', 'quote': '改成一般详细', 'scope': 'project'}],
                    ensure_ascii=False))

        newer_model = ScriptedModel(lambda _messages: [{
            'op': 'update', 'memory_id': old['id'], 'expected_version': 1,
            'content': '尽量简洁。', 'quote': '以后尽量简洁', 'scope': 'project'}])

        stale_task = asyncio.create_task(self.store.learn(
            SlowOldModel(), 'p', 'c', 'older-message', '改成一般详细。'))
        await old_started.wait()
        newer = await self.store.learn(
            newer_model, 'p', 'c', 'newer-message', '以后尽量简洁。')
        release_old.set()
        stale = await stale_task

        self.assertTrue(newer['saved'])
        self.assertFalse(stale['saved'])
        self.assertEqual(stale['operations'][0]['status'], 'conflict')
        current = self.store.list('project:p')[0]
        self.assertEqual(current['content'], '尽量简洁。')
        self.assertEqual(current['version'], 2)

if __name__ == '__main__':
    unittest.main()
