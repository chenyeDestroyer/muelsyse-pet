"""跨过旧正文上限，在正式工具、模型回执和重新打开的 SQLite 中核对原文。"""
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from agent_core.context import TurnContext, bind_turn
from agent_core.practice_review import PROMPT, SOLVE_PROMPT
from agent_core.practice_workflow import identifier
from agent_core.tools import build_tools
from companion_harness.request_pipeline import run_turn, strategy_snapshot
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.test_core_ablation import ScriptModel
from web_api.schemas import ChatRequest


def document(label, previous_limit):
    return '    ' + ('陶' * (previous_limit + 1)) + '\r\n' + label + '·🪶\u0301\t\n'


def call(name, action, **args):
    return AIMessage(content='', tool_calls=[{'name': name, 'id': name + '-' + action,
        'args': {'action': action, **args}}])


class MaterialModel(ScriptModel):
    candidates: list = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if messages[0].content == SOLVE_PROMPT:
            from learning_eval.tests.test_practice_review import fixture_review
            return fixture_review(messages)
        if messages[0].content == PROMPT:
            candidate = json.loads(messages[1].content)
            self.candidates.append(candidate)
            # 复核只引用两处真实尾标，不需要再复制整篇长文。
            reply = {'checks': [{'part': '题面尾标', 'deduction': '示例符合给定工序。',
                'finding': 'consistent', 'evidence': [{'field': 'rubric', 'quote': '评分尾标'}]}]}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps(reply)))])
        return super()._generate(messages, stop, run_manager, **kwargs)


class LongMaterialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ws = self.open_workspace()
        self.tools = {t.name: t for group in build_tools(self.ws).values() for t in group}

    def open_workspace(self):
        return ProjectWorkspace(self.folder, 'student', 'ceramics', 'workshop')

    def turn(self, mid, text):
        self.ws.conversation.add_user('workshop', text, message_id=mid)
        return TurnContext('student', 'workshop', mid, text, self.ws.plan_service.context('workshop'))

    async def run_script(self, message, mid, model):
        data = ChatRequest(session_id='workshop', message=message, executor='single')
        result = await run_turn(self.ws, data.message, model, {'name': '示教'}, strategy_snapshot(),
            message_id=mid, executor=data.executor, learn_memory=False,
            skills_enabled=False, web=False, vision=False)
        self.assertEqual(result['status'], 'completed', (result['stop_reason'], result['errors']))

    async def test_question_binding_attempt_and_progress_survive_model_and_database(self):
        with bind_turn(self.turn('draft', '请创建陶艺学习计划。')):
            draft = self.tools['study_plan'].invoke(dict(action='create', goal='学会制坯',
                stages=['揉泥', '拉坯'], operation_key='draft'))
        with bind_turn(self.turn('confirm', '确认这份计划。')):
            self.tools['study_plan'].invoke(dict(action='confirm', expected_revision=draft['revision'], operation_key='confirm'))
        candidate = dict(topic='陶艺', question=document('题面尾标', 12000),
            reference_answer=document('参考尾标', 8000), rubric=document('评分尾标', 4000))
        create = MaterialModel(responses=[call('practice_records', 'create', mode='stage', operation_key='wheel',
            **candidate), AIMessage(content='练习已保存。')])
        await self.run_script('请给当前阶段保存一道陶艺练习。', 'create', create)
        self.assertEqual(create.candidates,[{**candidate,'independent_solution':{'answer':'脚本独立解答。','evaluations':[]}}])
        archive = self.ws.workflow.current('workshop')['archive_id']
        answer, feedback = document('作答尾标', 16000), document('反馈尾标', 12000)
        note, next_step = document('进度尾标', 2000), document('下一步尾标', 1000)
        attempt = identifier('student', archive, 'respond')
        event = identifier('assessment', attempt)
        grade = MaterialModel(responses=[
            call('practice_records', 'read', archive_id=archive),
            call('practice_records', 'assess', archive_id=archive, feedback=feedback, verdict='partial', answer=answer),
            call('learning_progress', 'read', event_id=event),
            call('learning_progress', 'sync', event_id=event, note=note, next_step=next_step),
            call('learning_progress', 'evidence', plan_id=draft['plan_id']),
            AIMessage(content='已保存反馈和进度。')])
        original = '请逐字保存以下作答、批改并同步进度。\n' + answer
        await self.run_script(original, 'respond', grade)
        messages = {m.tool_call_id: json.loads(m.content)['facts'] for batch in grade.seen for m in batch if isinstance(m, ToolMessage)}
        read = messages['practice_records-read']
        self.assertEqual((read['question'], read['binding']['reference_answer'], read['binding']['rubric']),
            (candidate['question'], candidate['reference_answer'], candidate['rubric']))
        self.assertEqual(messages['learning_progress-read']['answer'], answer)
        self.assertEqual(messages['learning_progress-read']['feedback'], feedback)
        step = messages['learning_progress-evidence']['items'][0]
        self.assertEqual((step['note'], step['next_step']), (note, next_step))
        reopened = self.open_workspace()
        self.assertEqual(reopened.conversation.read_message('workshop', 'respond')['content'], original)
        record = reopened.workflow.read(archive)
        self.assertEqual(record['question'], candidate['question'])
        self.assertEqual(record['binding']['rubric'], candidate['rubric'])
        self.assertEqual(record['binding']['reference_answer'], candidate['reference_answer'])
        self.assertEqual([(a['answer'], a['feedback']) for a in record['attempts']], [(answer, feedback)])
        self.assertEqual([r['text'] for r in record['entries']], [candidate['question'], answer, feedback])
        detail = json.loads(reopened.learning.recent(1)[0].detail)
        self.assertEqual((detail['note'], detail['next_step']), (note, next_step))

    async def test_record_observation_and_search_snapshot_keep_source_and_tail(self):
        detail = document('札记尾标 glazejournal_7x52', 5000)
        quote = document('自述尾标', 2000)
        observation = document('线索尾标', 5000)
        user = '请记录我的陶釉学习进展。' + quote + detail
        with bind_turn(self.turn('journal', user)):
            records = self.tools['learning_records']
            saved = records.invoke(dict(action='record', topic='陶釉', status='review', detail=detail, operation_key='journal'))
            result = records.invoke(dict(action='read', record_id=saved['record']['record_id']))
            self.assertEqual(result['records'][0]['detail'], detail)
            obs = records.invoke(dict(action='observe', topic='陶釉', observation_kind='difficulty', quote=quote, detail=observation))
            self.assertTrue(obs['saved'])
            rejected = records.invoke(dict(action='observe', topic='别的主题', quote=quote + '捏造'))
            self.assertFalse(rejected['saved'])
            from agent_core.tool_catalog import CURRENT_ACTOR
            token = CURRENT_ACTOR.set('learning')
            try:
                search = self.tools['record_search']
                query = '    ' + '焙' * 1400 + '\nglazejournal_7x52\t'
                found = search.invoke(dict(resource_type='learning_record', query=query))
                self.assertEqual(found['query'], query)
                self.assertEqual([c['resource_id'] for c in found['candidates']], [str(saved['record']['record_id'])])
                self.assertIn('glazejournal_7x52', found['candidates'][0]['matched_terms'])
                recall = search.invoke(dict(resource_type='learning_record', action='recall'))
                self.assertEqual(recall['snapshots'][0]['original_text'], user)
                self.assertEqual(recall['snapshots'][0]['query'], query)
            finally:
                CURRENT_ACTOR.reset(token)
        reopened = self.open_workspace()
        evidence = json.loads(reopened.learning.recent(1)[0].detail)['learning_evidence']
        self.assertEqual((evidence['quote'], evidence['observation']), (quote, observation))
        self.assertEqual(reopened.learning.recent(2)[1].detail, detail)

    def test_learning_commands_preserve_long_detail_and_archive_question(self):
        from learning_service import parse_learning_command
        from practice_service import handle_practice_command
        detail = document('命令备注尾标', 5000)
        request = parse_learning_command('/learn 陶艺 | 学习中 |' + detail)
        self.assertEqual(request.detail, detail)
        saved = self.ws.learning.record(request.topic, request.status, request.detail)
        self.assertEqual(saved.detail, detail)
        question = document('命令题面尾标', 12000)
        archive = self.ws.practice.start('workshop', 'practice-command', question, '陶艺')
        self.assertIn(question, handle_practice_command(self.ws.practice, '/practices').content)
        self.assertIn(question, handle_practice_command(self.ws.practice, '/practice ' + archive).content)

    def test_long_note_and_web_queries_are_sent_intact_with_authorized_scope(self):
        from web_search_service import BaiduSearch
        query = '    ' + '灯' * 5000 + '\ncone_measurement_29 \t'
        self.ws.notes.root.mkdir(parents=True, exist_ok=True)
        (self.ws.notes.root / 'kiln.md').write_text('# 窑温\ncone_measurement_29', encoding='utf-8')
        found = self.tools['search_notes'].invoke({'query': query})
        self.assertEqual(found['query'], query)
        self.assertEqual([m['id'] for m in found['matches']], ['kiln'])
        backend = BaiduSearch('fixture')
        search = next(t for t in build_tools(self.ws, web_backend=backend)['research'] if t.name == 'web_search')
        with patch('web_search_service.urlopen', return_value=BytesIO(b'{"references": []}')) as http:
            with bind_turn(self.turn('offline', '只查本地笔记，不要联网。')):
                self.assertFalse(search.invoke({'query': query})['available'])
                http.assert_not_called()
            with bind_turn(self.turn('online', '请联网搜索窑温资料。')):
                self.assertEqual(search.invoke({'query': query})['query'], query)
                self.assertEqual(json.loads(http.call_args.args[0].data)['messages'][0]['content'], query)
