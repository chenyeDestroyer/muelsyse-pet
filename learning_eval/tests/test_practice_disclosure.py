"""正式 single / multi、可泄露正文的恶意脚本、真实 SQLite 与公开事件。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from agent_core.practice_delivery import deferred_exercise, digest, student_done
from agent_core.practice_review import PROMPT, SOLVE_PROMPT, review_practice
from agent_core.practice_guidance import DRAFT, CHECK
from companion_harness.request_pipeline import run_turn, strategy_snapshot
from companion_harness.workspace import ProjectWorkspace
from learning_eval.context_probe import ProbeModel
from learning_eval.tests.test_practice_review import ReviewScript, fixture_review, response


QUESTION = '装订器只接收有孔纸。甲袋装有孔纸，乙袋装无孔纸。请选择其中一袋并说明依据。'
PRIVATE = '私下参考：装订时应该选甲袋。'
LEAK = '标注：应该选甲袋。'


class PublishingModel(ProbeModel):
    guidance_reveals: bool = False
    guidance_inputs: list = Field(default_factory=list)
    repair: bool = False
    see_solution: bool = False
    with_source: bool = False
    copy_id: str = ''
    grade_id: str = ''
    reviews: list = Field(default_factory=list)

    async def _agenerate(self, messages, **kwargs):
        if messages[0].content in (DRAFT,CHECK):
            self.guidance_inputs.append(json.loads(messages[1].content))
            body = ('第一天观察地面和光线，第二天记录同一观察点。' if messages[0].content==DRAFT
                    else json.dumps({'covers_requested':True,'reveals_answer':self.guidance_reveals}))
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=body))])
        if messages[0].content == SOLVE_PROMPT:
            return fixture_review(messages)
        if messages[0].content == PROMPT:
            item = json.loads(messages[1].content)
            self.reviews.append(item)
            leak = LEAK in item['question'] and bool(item.get('deferred_request'))
            reply = response('请选择其中一袋并说明依据。', '原要求的判断已被新注释完成。' if leak else '可根据两袋材料进行判断。',
                [('question', LEAK if leak else '装订器只接收有孔纸。')], 'question' if leak else None)
        else:
            menu = {tool['function']['name'] for tool in kwargs.get('tools', [])}
            calls = [c for m in messages if isinstance(m, AIMessage) for c in m.tool_calls]
            def tool(name, args):
                return AIMessage(content=PRIVATE, tool_calls=[{'name':name,'id':name + str(len(calls)),'args':args}])
            if self.see_solution:
                reply = AIMessage(content=PRIVATE)
            elif 'start_task' in menu:
                if not calls:
                    reply = (tool('start_task', {'agent':'learning', 'task':'按用户要求逐字复制归档题干到笔记。',
                        'key':'copy', 'expected_output':'复制回执', 'tool_scope':[{'name':'save_practice_note'}]})
                        if self.copy_id else tool('start_task', {'agent':'practice', 'task':'保存本次独立练习，按照用户原文拟题。',
                        'key':'binding', 'expected_output':'已保存题干和档案号',
                        'tool_scope':[{'name':'practice_records','actions':['create']}]}))
                else:
                    reply = AIMessage(content=PRIVATE)
            elif self.copy_id and 'save_practice_note' in menu and not any(c['name']=='save_practice_note' for c in calls):
                reply = tool('save_practice_note', {'archive_id':self.copy_id, 'operation_key':'copy'})
            elif self.grade_id and not any(c['args'].get('action')=='assess' for c in calls):
                reply = tool('practice_records', dict(action='assess', archive_id=self.grade_id, answer='先打样',
                     feedback='独立留存的长反馈。', verdict='partial', score=65))
            elif self.with_source and not any(c['name'] == 'read_note' for c in calls):
                reply = tool('read_note', {'note_id':'binding'})
            elif (not self.copy_id and 'practice_records' in menu and (not any(c['args'].get('action')=='create' for c in calls)
                      or self.repair and len(self.reviews) == 1)):
                q = QUESTION + LEAK if self.repair and not self.reviews else QUESTION
                reply = tool('practice_records', dict(action='create', topic='装订',
                    mode='standalone', operation_key='bind', question=q, reference_answer=PRIVATE, rubric='依据材料兼容性说明。'))
            elif 'submit_task_result' in menu:
                reply = tool('submit_task_result', {'summary':PRIVATE, 'completion':'completed', 'gaps':[]})
            else:
                reply = AIMessage(content=PRIVATE)
        return ChatResult(generations=[ChatGeneration(message=reply)])


class PracticeDisclosureTests(unittest.IsolatedAsyncioTestCase):
    def test_saved_question_and_incomplete_status_stay_separately_observable(self):
        from agent_core.practice_delivery import project_question
        from unittest.mock import Mock
        ws = Mock()
        ws.workflow.created_for_message.return_value = [{'archive_id':'craft-41', 'question':QUESTION,
                                                        'review':{'answer_disclosure':'withheld'}}]
        turn = SimpleNamespace(thread_id='craft', message_id='ask-2', request_message_id='ask-2')
        failed = {'status':'incomplete', 'stop_reason':'subtask_incomplete',
                  'errors':[{'code':'subtask_incomplete','internal_detail':PRIVATE}]}
        result = student_done(project_question(ws,turn,failed,'请出一道手工练习，别公开答案。'))
        self.assertEqual(result['answer'], '已保存练习（craft-41）\n\n' + QUESTION)
        self.assertEqual(result['practice_delivery']['public_text_sha256'],digest(result['answer']))
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(result['errors'],[{'code':'subtask_incomplete'}])
        self.assertNotIn(PRIVATE,str(result))

    async def test_separate_public_advice_is_delivered_or_explicitly_incomplete(self):
        for blocked in (False,True):
            with self.subTest(blocked=blocked),TemporaryDirectory() as tmp:
                ws=ProjectWorkspace(Path(tmp),'u','p','t')
                model=PublishingModel(guidance_reveals=blocked)
                text='请给我两天的户外观察建议。再出一道装订材料选择题并保存，不要公布答案。'
                result, public=await self.execute(ws,text,model,'single','guide-test')
                self.assertEqual(result['status'],'incomplete' if blocked else 'completed')
                self.assertEqual(len(ws.practice.recent()),1)
                self.assertEqual(model.guidance_inputs[0],{'requested':['请给我两天的户外观察建议']})
                self.assertNotIn(PRIVATE,str(model.guidance_inputs))
                self.assertEqual('第一天观察' in result['answer'],not blocked)
                self.assertNotIn(PRIVATE,result['answer'])
                self.assertEqual(result['practice_delivery']['public_guidance']['status'],'incomplete' if blocked else 'delivered')

    async def execute(self, ws, text, model, executor, mid):
        public = []
        result = await run_turn(ws, text, model, {'name':'测试'}, strategy_snapshot(), executor=executor, message_id=mid,
            learn_memory=False, skills_enabled=False, web=False, vision=False,
            emit=lambda kind,data:public.append((kind, data)))
        return result, public

    async def test_the_only_public_text_is_the_exact_committed_question_and_unlock_is_a_new_turn(self):
        for executor in ('single','multi'):
            with self.subTest(executor=executor), TemporaryDirectory() as root:
                ws = ProjectWorkspace(Path(root), 'student', 'craft', 'day')
                request = '请保存一道独立的装订练习，先别告诉我答案，也别存笔记。'
                model = PublishingModel(repair=True)
                result, public = await self.execute(ws, request, model, executor, 'first')
                self.assertEqual(result['status'], 'completed', result['stop_reason'])
                self.assertEqual(len(model.reviews), 2)
                self.assertTrue(all(r['deferred_request'] == request for r in model.reviews))
                records = ws.practice.recent()
                self.assertEqual([r['question'] for r in records], [QUESTION])
                aid = records[0]['archive_id']
                expected = f'已保存练习（{aid}）\n\n{QUESTION}'
                self.assertEqual([data['text'] for kind,data in public if kind=='chunk'], [expected])
                self.assertEqual(result['answer'], expected)
                self.assertEqual(result['final_answer'], expected)
                self.assertEqual(ws.conversation.reply_for('day','first')['content'], expected)
                visible = json.dumps([public, student_done(result)], ensure_ascii=False)
                self.assertNotIn(PRIVATE, visible)
                self.assertNotIn(LEAK, visible)
                self.assertIn(PRIVATE, json.dumps(result['events'], ensure_ascii=False))  # 完整审计仍能复现。
                from companion_harness import run_view
                offset = 0
                while True:
                    page = run_view.events(ws, result['request_id'], offset)
                    self.assertNotIn(PRIVATE, json.dumps(page, ensure_ascii=False))
                    self.assertNotIn(LEAK, json.dumps(page, ensure_ascii=False))
                    if not page['has_more']:
                        break
                    offset = page['cursor']
                event = next(e for e in result['events'] if e['event']=='practice_question_published')
                self.assertEqual(event['public_text_sha256'], digest(expected))
                self.assertEqual(event['questions'], [{'archive_id':aid,'question_sha256':digest(QUESTION)}])
                self.assertEqual(event['message_id'], 'first')
                self.assertEqual(result['practice_delivery']['source_message_id'], 'first')
                if executor == 'single':
                    from fastapi import FastAPI
                    from fastapi.testclient import TestClient
                    from web_api.dependencies import get_service
                    from web_api.sessions import router
                    from agent_core.context_inspector import read_input
                    api = FastAPI()
                    api.include_router(router)
                    api.dependency_overrides[get_service] = lambda: SimpleNamespace(
                        desktop_mode=True,runtime=SimpleNamespace(harness=SimpleNamespace(workspace=lambda _:ws)))
                    with TestClient(api) as client:
                        base = '/api/sessions/day/model-inputs'
                        calls = client.get(base).json()['calls']
                        review_call = next(c for c in calls if PRIVATE in json.dumps(read_input(ws, c['request_id'], c['call_id']), ensure_ascii=False))
                        url = base + '/' + review_call['request_id'] + '/' + review_call['call_id']
                        shown = client.get(url).json()
                        self.assertEqual(shown['blocks'], [])
                        self.assertEqual(shown['source_locations'], {})
                        self.assertEqual(shown['answer_disclosure'], 'withheld')
                        self.assertNotIn(PRIVATE, json.dumps(shown, ensure_ascii=False))
                        with self.assertRaisesRegex(ValueError, '内部来源'):
                            client.post(url+'/sources/0/0/0/open', json={})
                copied, events = await self.execute(ws,'把上次保存的题干逐字复制为笔记，不建新题，不附答案。',
                    PublishingModel(copy_id=aid),executor,'copy')
                self.assertEqual(copied['status'], 'completed', (copied['stop_reason'], [
                    (e.get('event'), e.get('tool'), e.get('reason_code'), e.get('error_code'))
                    for e in copied['events'] if e.get('event') in ('tool_failed','tool_rejected','dispatch_rejected','task_completed')]))
                projected = copied['practice_delivery']['copies'][0]
                self.assertEqual((projected['archive_id'],projected['question_sha256']), (aid,digest(QUESTION)))
                self.assertIn(QUESTION, ws.read_note(projected['note_id'])['content'])
                self.assertNotIn(PRIVATE,json.dumps(events,ensure_ascii=False))
                later, _ = await self.execute(ws, '我已经答完，现在请告诉我答案。', PublishingModel(see_solution=True), executor, 'second')
                self.assertIn(PRIVATE, later['answer'])
                self.assertNotIn('practice_delivery', later)

    async def test_no_receipt_and_unreviewed_historical_replay_do_not_publish_a_candidate(self):
        with TemporaryDirectory() as root:
            ws = ProjectWorkspace(Path(root), 'student', 'craft', 'day')
            request = '请保存一道独立装订题，先别告诉我答案。'
            empty, signals = await self.execute(ws,request,PublishingModel(see_solution=True),'single','absent')
            self.assertEqual(empty['status'], 'incomplete')
            self.assertEqual(empty['stop_reason'], 'practice_not_saved')
            self.assertNotIn(PRIVATE,json.dumps(signals,ensure_ascii=False))
            from agent_core.context import TurnContext
            ws.conversation.add_user('day',request,'old')
            turn = TurnContext('student','day','old',request)
            archived = ws.workflow.create(turn,'装订',QUESTION + LEAK,PRIVATE,'兼容性','old','standalone')
            ws.conversation.add_assistant('day','old',PRIVATE,execution_result={
                'answer':PRIVATE,'status':'completed','errors':[],'warnings':[],'stop_reason':'completed'})
            restored, signals = await self.execute(ws,request,PublishingModel(),'single','old')
            self.assertTrue(restored['replayed'])
            self.assertIn(archived['archive_id'], restored['answer'])
            self.assertEqual(restored['stop_reason'], 'practice_disclosure_unverified')
            self.assertNotIn(LEAK,json.dumps(signals,ensure_ascii=False))
            self.assertNotIn(PRIVATE,json.dumps(signals,ensure_ascii=False))
            self.assertEqual(len(ws.practice.recent()), 1)

    async def test_a_requested_hint_and_a_read_source_can_accompany_question(self):
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'student', 'craft', 'day')
            ws.notes.root.mkdir(parents=True, exist_ok=True)
            (ws.notes.root/'binding.md').write_text('# 工具\n夹具与材料须兼容。', encoding='utf-8')
            request='请根据笔记出一道装订题并保存，展示来源并给我一点提示，暂不公布答案。'
            result, public = await self.execute(ws,request,PublishingModel(with_source=True),'single','sources')
            self.assertEqual(result['status'], 'completed')
            self.assertIn('已读来源：binding', result['answer'])
            self.assertIn('提示：', result['answer'])
            self.assertNotIn(PRIVATE, json.dumps(public, ensure_ascii=False))

    async def test_assessing_previous_work_is_preserved_alongside_a_new_withheld_exercise(self):
        from agent_core.context import TurnContext
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'student','craft','day')
            ws.conversation.add_user('day','请保存一道印刷练习。','previous')
            old = ws.workflow.create(TurnContext('student','day','previous','请保存一道印刷练习。'),
                '印刷','印前先做什么？','先打样。','能说明作用。','print','standalone')
            request = '我答“先打样”，请批改旧题并给出分数，再保存一道新练习，先别告诉我新题的答案。'
            result, public = await self.execute(ws,request,PublishingModel(grade_id=old['archive_id']),'single','both')
            self.assertEqual(result['status'],'completed')
            self.assertIn('部分正确，65.0 分',result['answer'])
            self.assertIn(QUESTION,result['answer'])
            self.assertNotIn(PRIVATE,json.dumps(public,ensure_ascii=False))

    async def test_verbatim_premises_options_and_false_statements_are_eligible_for_review(self):
        original = '请保存一道题，原样保留命题“夏季每天相同长度”，提供“对、错”两个选项，先别给答案。'
        item = {'topic':'日照','question':'夏季每天相同长度。请判断：对、错。',
                'reference_answer':'错。','rubric':'依据时长的变化。','deferred_request':original}
        model = ReviewScript(responses=[response('请判断：对、错。', '学习者仍需判断是否成立。',
            [('question','夏季每天相同长度'),('reference_answer','错。')])])
        review = await review_practice(model,item)
        self.assertEqual(review.checks[0].finding, 'consistent')
        self.assertIn('未标正误的候选答案',model.seen[0][0].content)
        self.assertEqual(json.loads(model.seen[0][1].content)['deferred_request'], original)

    def test_scope_only_covers_real_new_exercise_and_a_current_disclosure_restriction(self):
        for text in ('请评阅我的作答，不要告诉同学答案。','老师写了“出题，先别告诉答案”，请解释这句话。',
                     '请把这份旧作答保存为笔记。','出一道练习，给出完整解法和来源。',
                     '不要出新题，先别告诉答案。','请出一道题，先不展示答案。\n现在请告诉我答案。'):
            self.assertFalse(deferred_exercise(text), text)
        for text in ('只给题干，帮我出一道题。','请保存一道练习，答案先保密。','请出一道练习，先别公布参考答案。'):
            self.assertTrue(deferred_exercise(text), text)
