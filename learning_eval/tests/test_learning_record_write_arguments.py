"""真实学习记录工具在入参不完整时返回明确的写前状态，随后可以安全修正。"""
from pathlib import Path
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest

from agent_core.context import TurnContext, bind_turn
from agent_core.tool_outcomes import classify
from agent_core.tools import build_tools
from companion_harness.workspace import ProjectWorkspace


class LearningRecordWriteArguments(unittest.TestCase):
    def test_exclusive_append_uses_requested_topic_and_leaves_both_source_rows_intact(self):
        for first, second in [('河流阶地', '河漫滩'), ('点染', '罩染')]:
            with self.subTest(first=first), TemporaryDirectory() as root:
                ws = ProjectWorkspace(Path(root), 'student', 'class', 'lesson')
                tool = next(t for t in build_tools(ws)['learning'] if t.name == 'learning_records')
                ws.learning.record(first, 'review', '旧卡一')
                ws.learning.record(second, 'learning', '旧卡二')
                def rows():
                    with closing(ws.learning._connect()) as db:
                        return [tuple(row) for row in db.execute('SELECT * FROM learning_records ORDER BY id')]
                before = rows()
                text = f'请查看“{first}”和“{second}”的历史。然后只给“{second}”新增一条待复习记录，备注“下周再练”。别改旧记录，别动另一主题。'
                with bind_turn(TurnContext('student', 'lesson', 'add-one', text)):
                    read = tool.invoke({'action': 'list', 'topics_exact': [first, second]})
                    self.assertEqual({row['topic'] for row in read['records']}, {first, second})
                    args = dict(action='record', status='review', detail='下周再练', operation_key='one-record')
                    denied = tool.invoke({**args, 'topic': first})
                    self.assertFalse(denied['saved'])
                    self.assertEqual(denied['execution_state'], 'not_started')
                    self.assertEqual(denied['error']['field'], 'topic')
                    self.assertEqual(rows(), before)
                    saved = tool.invoke({**args, 'topic': second})
                    self.assertEqual(tool.invoke({**args, 'topic': second}), saved)
                    after = rows()
                    self.assertEqual(after[:-1], before)
                    self.assertEqual(len(after), len(before) + 1)
                    record = tool.invoke({'action': 'list', 'topics_exact': [second], 'limit': 1})['records'][0]
                    self.assertEqual((record['topic'], record['status'], record['detail']), (second, 'review', '下周再练'))

    def test_quotation_is_not_an_exclusive_write_instruction(self):
        from agent_core.record_target import limited_record_topics
        scenarios = [('只给沉积岩新增一条学习记录。', ['沉积岩']),
                     ('只给“氦”和“镍”分别新增学习记录。', ['氦', '镍']),
                     ('只给“光与影”新增记录，再为“配色”追加一条学习记录。', ['光与影', '配色']),
                     ('看一下“光与影”。添加一条学习记录。', []),
                     ('只给“旧标签”新增学习记录？请讲解这句话。', []),
                     ('例句是“只给「旧标签」新增学习记录”。请为“配色”添加一条学习记录。', [])]
        for text, targets in scenarios:
            with self.subTest(text=text):
                self.assertEqual(limited_record_topics(text), targets)
        with TemporaryDirectory() as root:
            ws = ProjectWorkspace(Path(root), 'student', 'art', 'lesson')
            tool = next(t for t in build_tools(ws)['learning'] if t.name == 'learning_records')
            with bind_turn(TurnContext('student', 'lesson', 'quote', scenarios[-1][0])):
                saved = tool.invoke(dict(action='record', topic='配色', status='review', detail='练习调色', operation_key='mix'))
                self.assertTrue(saved['saved'])
                self.assertEqual([row['topic'] for row in tool.invoke({'action': 'list'})['records']], ['配色'])

    def test_forwarded_profile_keeps_every_grade_without_private_archive_fields(self):
        from agent_core.evidence import query_observation
        attempts = [{'attempt_id': str(n), 'answer': '学生作答', 'feedback': '原始反馈', 'private_future_field': '原文',
                     'assessment': {'verdict': 'correct', 'score': n, 'private_future_field': '原文'}} for n in range(25)]
        row = {'topic': '节拍', 'detail': '完整备注' * 200, 'practice_evidence': attempts}
        report = query_observation('learning_records', {'action': 'profile'}, {'query_status': 'found', 'records': [row]})
        forwarded = report['records'][0]
        self.assertEqual(forwarded['detail'], row['detail'])
        self.assertEqual(forwarded['practice_evidence'], [
            {'attempt_id': str(n), 'assessment': {'verdict': 'correct', 'score': n}} for n in range(25)])

    def test_topic_name_and_observation_key_are_distinct_write_inputs(self):
        with TemporaryDirectory() as root:
            ws = ProjectWorkspace(Path(root), 'student', 'music', 'lesson')
            tool = next(t for t in build_tools(ws)['learning'] if t.name == 'learning_records')
            message = '请把切分音这个主题标成待复习，备注写“还没跟节拍器练习”。'
            with bind_turn(TurnContext('student', 'lesson', 'm1', message)):
                record_args = {'action': 'record', 'status': 'review', 'detail': '还没跟节拍器练习', 'operation_key': 'rhythm'}
                observe_args = {'action': 'observe', 'topic_key': 'suspected-key', 'observation_kind': 'self_report',
                                'quote': '还没跟节拍器练习', 'status': 'review'}
                for args, field in ((observe_args, 'topic_key'), ({**record_args, 'topic_key': '切分音'}, 'topic')):
                    result = tool.invoke(args)
                    self.assertFalse(result['saved'])
                    self.assertEqual(result['error']['field'], field)
                    outcome = classify({'name': tool.name, 'args': args}, result, failed=True)
                    self.assertEqual(outcome['outcome'], 'rejected')
                    self.assertEqual(outcome['execution_state'], 'not_started')
                self.assertEqual(tool.invoke({'action': 'list'})['records'], [])
                saved = tool.invoke({**record_args, 'topic': '切分音'})
                replay = tool.invoke({**record_args, 'topic': '切分音'})
                self.assertEqual(saved, replay)
                records = tool.invoke({'action': 'review'})['records']
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]['detail'], '还没跟节拍器练习')
