"""用真实工具和临时SQLite核验：作答片段与完整用户消息分别保留。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_core.context import TurnContext, bind_turn
from agent_core.tools import build_tools
from companion_harness.workspace import ProjectWorkspace
from conversation_service import AgentConversation


class AnswerExcerptTests(unittest.TestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(dir=reports)
        self.addCleanup(self.temp.cleanup)
        self.ws = ProjectWorkspace(Path(self.temp.name), 'u', 'p', 't')
        self.conversation = AgentConversation(self.ws.conversation)
        self.conversation.user('t', '请创建一道self练习。', message_id='question')
        turn = TurnContext('u', 't', 'question', '请创建一道self练习。')
        self.archive_id = self.ws.workflow.create(turn, 'self', 'self是Python关键字吗？',
            '不是', '区分惯用名称与关键字', 'question', 'standalone')['archive_id']
        self.tool = next(t for t in build_tools(self.ws)['practice'] if t.name == 'practice_records')

    def submit(self, original, answer=None, operation_key='first', expect_valid=True):
        self.conversation.user('t', original, message_id='answer')
        turn = TurnContext('u', 't', 'answer', original)
        arguments = {'action': 'assess', 'archive_id': self.archive_id,
            'feedback': 'self是惯用名称，不是关键字。', 'verdict': 'incorrect',
            'operation_key': operation_key}
        if answer is not None:
            arguments['answer'] = answer
        with bind_turn(turn):
            try:
                return self.tool.invoke(arguments)
            except ValueError as error:
                if expect_valid:
                    self.fail(f'合法的原文作答被工具拒绝：{error}')
                raise

    def test_excerpt_is_saved_without_instructions_and_raw_message_is_preserved(self):
        body = 'self是关键字，因为所有方法都必须用这个名字。'
        original = '我的原始作答是：' + body + '请按原题批改并保存作答、反馈和学习证据；不要替我重写答案，也不要推进阶段。'
        result = self.submit(original, body)
        self.assertTrue(result['saved'])
        record = self.ws.workflow.read(self.archive_id)
        self.assertEqual(len(record['attempts']), 1)
        attempt = record['attempts'][0]
        self.assertEqual(attempt['answer'], body)
        self.assertEqual(attempt['source_key'], 'answer')
        self.assertEqual(attempt['assessment']['message_id'], 'answer')
        self.assertEqual([e['text'] for e in record['entries'] if e['kind'] == 'answer'], [body])
        self.assertEqual(self.ws.conversation.read_message('t', 'answer')['content'], original)

    def test_rewritten_answer_is_rejected_without_saving_an_attempt(self):
        original = '我的答案：self不是关键字。请批改。'
        with self.assertRaises(ValueError):
            self.submit(original, 'self是关键字。', expect_valid=False)
        record = self.ws.workflow.read(self.archive_id)
        self.assertEqual(record['attempts'], [])
        self.assertFalse(any(e['kind'] in ('answer', 'assessment') for e in record['entries']))

    def test_omitted_answer_keeps_existing_full_message_behavior(self):
        original = 'self不是关键字。请批改。'
        self.submit(original)
        self.assertEqual(self.ws.workflow.read(self.archive_id)['attempts'][0]['answer'], original)

    def test_full_message_remains_a_valid_explicit_answer(self):
        original = 'self不是关键字。'
        self.submit(original, original)
        self.assertEqual(self.ws.workflow.read(self.archive_id)['attempts'][0]['answer'], original)

    def test_excerpt_preserves_whitespace_and_unicode_exactly(self):
        body = '\nself.name = "青柠🍋"\n  # 原样保留\t\n'
        self.submit('我的代码：' + body + '请批改。', body)
        self.assertEqual(self.ws.workflow.read(self.archive_id)['attempts'][0]['answer'], body)

    def test_same_message_retry_does_not_duplicate_or_rewrite_the_attempt(self):
        body = 'self是关键字。'
        original = '我的答案：' + body + '请批改保存。'
        first = self.submit(original, body)
        # 相同消息的第二次调用使用不同操作键，仍应复用首次真实回执。
        turn = TurnContext('u', 't', 'answer', original)
        with bind_turn(turn):
            second = self.tool.invoke({'action': 'assess', 'archive_id': self.archive_id,
                'answer': body, 'feedback': '重试不应覆盖首次反馈。',
                'verdict': 'incorrect', 'operation_key': 'another-key'})
        self.assertEqual(second, first)
        record = self.ws.workflow.read(self.archive_id)
        self.assertEqual(len(record['attempts']), 1)
        self.assertEqual(record['attempts'][0]['feedback'], 'self是惯用名称，不是关键字。')
        self.assertEqual(sum(e['kind'] == 'answer' for e in record['entries']), 1)
        self.assertEqual(sum(e['kind'] == 'assessment' for e in record['entries']), 1)

    def test_excerpt_assessment_still_creates_and_syncs_stage_evidence(self):
        def turn(message_id, text):
            self.conversation.user('t', text, message_id=message_id)
            return TurnContext('u', 't', message_id, text, self.ws.plan_service.context('t'))

        self.ws.plan_service.operate('create', turn=turn('plan', '请保存self学习计划草案。'),
            goal='理解self', stages=[{'title': 'self', 'objective': '区分惯用名称与关键字'}],
            operation_key='plan')
        self.ws.plan_service.operate('confirm', turn=turn('confirm', '我确认这份计划，按这个计划学习。'),
            operation_key='confirm')
        context = self.ws.plan_service.context('t')
        self.ws.plan_service.operate('link_practice', turn=turn('link', '把这道题关联当前阶段。'),
            archive_id=self.archive_id, stage_index=0, expected_revision=context['revision'],
            operation_key='link')
        body = 'self是关键字。'
        result = self.submit('我的作答：' + body + '请批改保存；不要推进阶段。', body)
        self.assertTrue(result['event_id'])
        self.assertEqual(self.ws.workflow.event(result['event_id'])['answer'], body)
        synced = self.ws.workflow.sync_progress(result['event_id'])
        self.assertEqual(synced['progress_status'], 'synced')
        self.assertEqual(self.ws.workflow.evidence(context['plan_id'], 0)['count'], 1)
        self.assertEqual(self.ws.plan_service.context('t')['stage_index'], 0)


if __name__ == '__main__':
    unittest.main()
