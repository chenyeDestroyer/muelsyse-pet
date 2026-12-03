"""脚本模型复核合成交通/配送题；真实工具线程、复核缓存和 SQLite，零网络。"""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from agent_core.context import TurnContext
from agent_core.practice_errors import PracticeReviewFailure
from agent_core.practice_review import PROMPT, SOLVE_PROMPT, Calculation, practice_review_scope, review_practice
from companion_harness.workspace import ProjectWorkspace
from learning_eval.context_probe import ProbeModel
from learning_eval.tests.test_core_ablation import ScriptModel


def fixture_review(messages):
    """既有工具循环脚本使用的合成一致结果；不替代真实题目的语义审定。"""
    if messages[0].content == SOLVE_PROMPT:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content=json.dumps({'answer':'脚本独立解答。','calculations':[]}),
            usage_metadata={'input_tokens':5,'output_tokens':3,'total_tokens':8}))])
    if messages[0].content != PROMPT:
        return None
    data = json.loads(messages[1].content)
    return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps({'checks': [{
        'part': data['question'], 'deduction': data['reference_answer'], 'finding': 'consistent',
        'evidence': [{'field': 'reference_answer', 'quote': data['reference_answer']}]}]}, ensure_ascii=False),
        usage_metadata={'input_tokens': 7, 'output_tokens': 3, 'total_tokens': 10}))])


class ReviewScript(ScriptModel):
    blind_inputs: list = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if messages[0].content == SOLVE_PROMPT:
            self.blind_inputs.append(json.loads(messages[1].content))
            return fixture_review(messages)
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def response(part, deduction, evidence, repair=None):
    return AIMessage(content=json.dumps({'checks': [{'part': part, 'deduction': deduction,
        'finding': 'conflict' if repair else 'consistent', 'repair_field': repair,
        'evidence': [{'field': field, 'quote': quote} for field, quote in evidence]}]}, ensure_ascii=False))


class ReviewFlow(ProbeModel):
    failure: str
    retry: bool
    reviews: list = Field(default_factory=list)

    async def _agenerate(self, messages, **kwargs):
        if messages[0].content == SOLVE_PROMPT:
            return fixture_review(messages)
        if messages[0].content == PROMPT:
            data = json.loads(messages[1].content)
            self.reviews.append(data)
            if len(self.reviews) == 1:
                if self.failure == 'practice_review_unavailable':
                    raise ConnectionError('offline-provider-fixture')
                reply = (AIMessage(content='{}') if self.failure == 'practice_review_invalid' else
                         response('周二能乘船吗？', '周二不在周末。', [('question', '只在周末'), ('reference_answer', '可以。')], 'reference_answer'))
                return ChatResult(generations=[ChatGeneration(message=reply)])
            return fixture_review(messages)

        menu = {t['function']['name'] for t in kwargs.get('tools', [])}
        calls = [c for message in messages if isinstance(message, AIMessage) for c in message.tool_calls]
        attempts = [c for c in calls if c['name'] == 'practice_records']
        def call(tool, args):
            return AIMessage(content='', tool_calls=[{'name': tool, 'args': args, 'id': f'{tool}-{len(calls)}'}])
        if 'start_task' in menu and not calls:
            reply = call('start_task', {'agent': 'practice', 'task': '保存一道独立的船期题', 'key': 'trip',
                'expected_output': '题目与 archive_id', 'tool_scope': [{'name': 'practice_records', 'actions': ['create']}]})
        elif 'start_task' in menu:
            reply = AIMessage(content='已收到专业任务结果。')
        elif 'practice_records' in menu and (not attempts or self.retry and len(attempts) == 1):
            answer = '可以。' if self.failure == 'practice_review_conflict' and not attempts else '不能。'
            reply = call('practice_records', dict(action='create', mode='standalone', topic='船期',
                question='只在周末通航。周二能乘船吗？', reference_answer=answer, rubric='根据运营日期作答。', operation_key='ferry'))
        elif 'submit_task_result' in menu:
            reply = call('submit_task_result', {'summary': '结束本次处理。', 'completion': 'completed', 'gaps': []})
        else:
            reply = AIMessage(content='结束本次处理。')
        return ChatResult(generations=[ChatGeneration(message=reply)])


class PracticeReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ws = ProjectWorkspace(Path(self.temp.name), 'student', 'transport', 'week')
        self.text = '请出一道轮渡时刻题并保存。'
        self.ws.conversation.add_user('week', self.text, message_id='trip')
        self.turn = TurnContext('student', 'week', 'trip', self.text)
        self.part = '周二能乘船吗？'
        self.candidate = dict(topic='轮渡', question='航线仅限周末运行。' + self.part, reference_answer='可以。', rubric='选择可以。')

    async def create(self, candidate, key='boat'):
        return await asyncio.to_thread(self.ws.workflow.create, self.turn, **candidate, operation_key=key, mode='standalone')

    async def test_solution_hides_reference_and_judge_receives_exact_arithmetic(self):
        case = dict(topic='分装',question='每份 0.75 千克，分为 6 份，一共多少千克？',
                    reference_answer='共 4.5 千克。',rubric='总重量正确。')
        solve = AIMessage(content=json.dumps({'answer':'由每份重量乘以份数求总量。',
            'calculations':[{'left':'0.75','op':'*','right':'6'}]},ensure_ascii=False))
        model = ScriptModel(responses=[solve,response('一共多少千克？','总重量为 4.5 千克。',[('reference_answer','4.5 千克')])])
        reviewed = await review_practice(model,case)
        self.assertEqual(reviewed.checks[0].finding,'consistent')
        self.assertEqual(json.loads(model.seen[0][1].content),{'topic':case['topic'],'question':case['question']})
        independent = json.loads(model.seen[1][1].content)['independent_solution']
        self.assertEqual(independent['evaluations'][0]['result'],'9/2')
        self.assertEqual(Calculation(left='12 + 3',op='*',right='2').evaluate(),'unsupported_literal')
        self.assertEqual(Calculation(left='1',op='/',right='0').evaluate(),'undefined')

    async def test_tool_internal_calls_keep_the_configured_provider_on_each_receipt(self):
        from agent_core.usage import CURRENT_USAGE, UsageCallback, UsageLedger
        answer = response(self.part, '周末以外无班次。', [('question', self.part)])
        model = ReviewScript(responses=[answer], callbacks=[UsageCallback(model='example', provider='minimax')])
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        try:
            await review_practice(model, self.candidate)
        finally:
            ledger.close('completed')
            CURRENT_USAGE.reset(token)
        rows = ledger.snapshot()['details']
        self.assertEqual(len(rows), 2)
        self.assertEqual({r['provider'] for r in rows}, {'minimax'})
        self.assertEqual({r['model'] for r in rows}, {'example'})

    async def test_real_conflict_is_grounded_cached_then_repaired_before_commit(self):
        conflict = response(self.part, '营业时段排除了周二。', [('question', '仅限周末运行'), ('reference_answer', '可以。')], 'reference_answer')
        correct = response(self.part, '周二非周末，不能乘船。', [('question', '仅限周末运行'), ('rubric', '判断不能乘船')])
        model = ReviewScript(responses=[conflict, correct])
        async with practice_review_scope(model):
            denied = await asyncio.gather(self.create(self.candidate), self.create(self.candidate), return_exceptions=True)
            self.assertEqual([err.code for err in denied], ['practice_review_conflict'] * 2)
            self.assertEqual(denied[0].details['issues'][0]['repair_field'], 'reference_answer')
            self.assertEqual(denied[0].details['issues'][0]['part_number'], 1)
            self.assertEqual(len(model.seen), 1)
            self.assertEqual(self.ws.practice.recent(), [])
            fixed = {**self.candidate, 'reference_answer': '不能。', 'rubric': '判断不能乘船并能解释运营时段。'}
            first = await self.create(fixed)
            self.assertEqual(first['review']['status'], 'consistent')
            self.assertEqual(first['review']['checked_parts'], 1)
            self.assertEqual(len(first['review']['candidate_sha256']), 64)
            self.assertEqual(await self.create(fixed), first)
            self.assertEqual((await self.create(self.candidate, 'changed-key'))['archive_id'], first['archive_id'])
        self.assertEqual(len(model.seen), 2)
        self.assertEqual(len(self.ws.practice.recent()), 1)
        self.assertEqual(self.ws.workflow.read(first['archive_id'])['binding']['reference_answer'], '不能。')
        for messages in model.seen:
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0].content, PROMPT)
            self.assertEqual(set(json.loads(messages[1].content)), {'topic', 'question', 'reference_answer', 'rubric','independent_solution'})
        self.assertTrue(model.blind_inputs)
        self.assertTrue(all(set(payload) == {'topic','question'} for payload in model.blind_inputs))

    async def test_unverifiable_review_protocol_does_not_report_a_question_contradiction(self):
        invalid = response(self.part, '缺信息', [('question', '仿造的船期')], 'question')
        model = ReviewScript(responses=[invalid, AIMessage(content='无内容'), invalid, AIMessage(content='无内容')])
        async with practice_review_scope(model):
            for _ in range(2):
                with self.assertRaises(PracticeReviewFailure) as caught:
                    await self.create(self.candidate)
                self.assertEqual(caught.exception.code, 'practice_review_invalid')
            with self.assertRaises(PracticeReviewFailure) as caught:
                await self.create(self.candidate)  # 该脚本已无可用模型响应。
            self.assertEqual(caught.exception.code, 'practice_review_unavailable')
        self.assertEqual(self.ws.practice.recent(), [])

    async def test_misquoted_evidence_repairs_only_the_review_with_verified_passages(self):
        invalid = response(self.part, '没有该班次。', [('question','虚构班次')], 'reference_answer')
        corrected = response('@question:1', '题干只允许周末运行。', [('question','@question:1'),
                             ('reference_answer','@reference_answer:1')], 'reference_answer')
        model = ReviewScript(responses=[invalid, corrected])
        result = await review_practice(model,self.candidate)
        self.assertEqual(result.checks[0].finding,'conflict')
        self.assertEqual(result.checks[0].evidence[1].quote,self.candidate['reference_answer'])
        repair = json.loads(model.seen[-1][1].content)['protocol_repair']
        self.assertEqual(repair['invalid_fields'],[{'path':'checks[0].evidence[0].quote'}])
        self.assertEqual(len(model.blind_inputs),1)
        wrong_field = response('@question:1','错引字段。',[('rubric','@question:1')], 'reference_answer')
        with self.assertRaises(PracticeReviewFailure):
            await review_practice(ReviewScript(responses=[invalid, wrong_field]),self.candidate)

    async def test_read_only_entry_for_an_open_ended_item_accepts_multiple_valid_solutions(self):
        case = dict(topic='配送安排', question='包裹需在周五到达。提出一种可行方案。',
                    reference_answer='例如按保证时效选择承运商。', rubric='能说明所选方案怎样满足日期要求即可。')
        model = ReviewScript(responses=[response('提出一种可行方案。', '可按承运商承诺的到货日验证，也可自送。',
                                               [('question', '周五到达'), ('rubric', '满足日期要求即可')])])
        checked = await review_practice(model, case)
        self.assertEqual(checked.checks[0].finding, 'consistent')
        self.assertEqual(self.ws.practice.recent(), [])

    async def test_single_structured_and_prose_execution_account_for_the_injected_reviewer(self):
        from companion_harness.request_pipeline import run_turn, strategy_snapshot
        from learning_eval import handoff_format_experiment as formats
        from learning_eval.tests.test_executor_switch import LessonModel
        for mode in ('single', 'multi', 'prose'):
            with self.subTest(mode=mode), TemporaryDirectory() as root:
                ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
                ws.notes.root.mkdir(parents=True, exist_ok=True)
                (ws.notes.root / 'python-self.md').write_text('# Python self\n\nself 指向当前实例。', encoding='utf-8')
                with formats.scope(mode, []), patch.object(formats.ContextAssembler, 'assemble', formats.assemble):
                    result = await run_turn(ws, '根据笔记《Python self》出一道普通练习并保存。', LessonModel(),
                        {'name': '测试伙伴'}, strategy_snapshot(), executor='single' if mode == 'single' else 'multi',
                        learn_memory=False, skills_enabled=False, web=False, vision=False)
                self.assertEqual(result['status'], 'completed', result['stop_reason'])
                self.assertEqual(len(ws.practice.recent()), 1)
                rows = [row for row in result['usage']['details'] if row['label'] == 'practice_review']
                self.assertEqual(len(rows), 1, [(row['label'], row['phase']) for row in result['usage']['details']])
                self.assertEqual(rows[0]['usage']['total_tokens'], 10)
                self.assertNotIn('checks', result['answer'])

    async def test_full_tool_feedback_retry_and_unresolved_failure_in_both_executors(self):
        from companion_harness.request_pipeline import run_turn, strategy_snapshot
        for executor in ('single', 'multi'):
            for code, retry in [('practice_review_conflict', True), ('practice_review_invalid', True),
                                ('practice_review_unavailable', True), ('practice_review_unavailable', False),
                                ('practice_review_invalid', False)]:
                with self.subTest(executor=executor, code=code, retry=retry), TemporaryDirectory() as root:
                    ws = ProjectWorkspace(Path(root), 'u', 'p', 't')
                    model = ReviewFlow(failure=code, retry=retry)
                    result = await run_turn(ws, '请保存一道独立的船期题。', model, {'name': '测试'}, strategy_snapshot(),
                        executor=executor, learn_memory=False, skills_enabled=False, web=False, vision=False)
                    events = result['events']
                    terminal = next(e for e in events if e.get('reason_code') == code and e['event'] in ('tool_rejected', 'tool_failed'))
                    feedback = next(e['feedback'] for e in events if e['event'] == 'tool_error_feedback' and e['tool_call_id'] == terminal['tool_call_id'])
                    self.assertEqual(terminal['execution_state'], 'not_started')
                    self.assertEqual(feedback['execution_state'], 'not_started')
                    self.assertEqual(feedback['error']['code'], code)
                    if code == 'practice_review_conflict':
                        self.assertEqual((terminal['event'], terminal['outcome']), ('tool_rejected', 'rejected'))
                        self.assertEqual(feedback['error']['field'], 'reference_answer')
                        self.assertEqual(feedback['error']['recovery'], 'repair_candidate_keep_key')
                        self.assertNotEqual(model.reviews[0], model.reviews[1])
                    else:
                        self.assertEqual((terminal['event'], terminal['outcome']), ('tool_failed', 'fault'))
                        self.assertTrue(terminal['blocks_completion'])
                        self.assertFalse(feedback['saved'])
                        self.assertNotIn('field', feedback['error'])
                        self.assertEqual(feedback['error']['origin'], 'practice_review')
                        self.assertEqual(feedback['error']['category'], 'upstream_protocol' if code.endswith('_invalid') else 'upstream_service')
                        self.assertEqual(feedback['error']['recovery'], 'retry_same_arguments_and_key')
                        if retry:
                            self.assertEqual(model.reviews[0], model.reviews[1])
                    self.assertEqual(result['status'] == 'completed', retry, result['stop_reason'])
                    self.assertEqual(len(ws.practice.recent()), int(retry))
