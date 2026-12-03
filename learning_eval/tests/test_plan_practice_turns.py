"""真实工具与临时 SQLite 的分轮验收，不调用模型。"""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_core.context import TurnContext, bind_turn
from agent_core.plan_schema import PlanValidationError
from agent_core.practice_errors import PracticeValidationError
from agent_core.tool_contracts import normalize_model_tool_call
from agent_core.tools import build_tools
from companion_harness.workspace import ProjectWorkspace


class PlanPracticeTurns(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')
        self.tools = {t.name: t for items in build_tools(self.ws).values() for t in items}

    def turn(self, mid, text):
        self.ws.conversation.add_user('t', text, message_id=mid)
        return TurnContext('u', 't', mid, text, self.ws.plan_service.context('t'), request_message_id=mid)

    def invoke(self, turn, name, **args):
        args = normalize_model_tool_call({'name': name, 'args': args})['args']
        with bind_turn(turn):
            return self.tools[name].invoke(args)

    def draft(self):
        turn = self.turn('draft', '请保存曝光与快门的学习计划草案。')
        return self.invoke(turn, 'study_plan', action='create', goal='拍摄运动中的物体',
                           stages=['快门', '景深'], operation_key='draft')

    def practice(self, turn, mode):
        return self.invoke(turn, 'practice_records', action='create', mode=mode, operation_key='photo',
                           topic='快门', question='快门速度怎样影响运动模糊？', reference_answer='缩短曝光可减少拖影',
                           rubric='说明曝光时间', topics_exact=[], filter_status='')

    def test_confirmation_alone_cannot_create_or_replace_a_question(self):
        draft = self.draft()
        turn = self.turn('ok', '我同意这个学习计划，现在按它学习。')
        self.invoke(turn, 'study_plan', action='confirm', operation_key='ok', expected_revision=str(draft['revision']))
        # 覆盖单 Agent 的旧工作快照和确认后刚启动的多 Agent 子任务。
        delegated = replace(turn, plan_context=self.ws.plan_service.context('t'))
        for ctx in (turn, delegated):
            for mode in ('stage', 'standalone'):
                with self.subTest(mode=mode), self.assertRaises(PracticeValidationError) as caught:
                    self.practice(ctx, mode)
                self.assertEqual(caught.exception.code, 'practice_not_requested')
        self.assertIsNone(self.ws.workflow.current('t'))

    def test_changed_draft_cannot_use_confirmation_for_an_unseen_version(self):
        self.draft()
        turn = self.turn('ok', '确认计划')
        before = turn.plan_context
        self.invoke(self.turn('edit', '把第二阶段改成构图'), 'study_plan', action='revise', stages=['快门', '构图'],
                    expected_revision=before['revision'], operation_key='edit')
        latest = self.ws.plan_service.context('t')
        refreshed = replace(turn, plan_context=latest)
        with self.assertRaises(PlanValidationError) as caught:
            self.invoke(refreshed, 'study_plan', action='confirm', operation_key='stale',
                        expected_revision=str(latest['revision']))
        self.assertEqual(caught.exception.code, 'stale_plan')
        self.assertIn('新消息', str(caught.exception))
        self.assertEqual(self.ws.plan_service.context('t')['status'], 'draft')

    def test_explicit_compound_request_and_next_turn_assessment_follow_current_archive(self):
        # 同主题、同题干的旧题仍留在档案库。作答针对本会话当前题。
        old = self.practice(self.turn('old', '请先出一道独立练习题。'), 'standalone')
        self.draft()
        turn = self.turn('both', '确认这份计划，并给当前阶段创建一道练习题。')
        confirmed = self.invoke(turn, 'study_plan', action='confirm', operation_key='confirm')
        with self.assertRaises(PracticeValidationError) as caught:
            self.practice(turn, 'standalone')
        self.assertEqual(caught.exception.code, 'stage_binding_required')
        saved = self.practice(turn, 'stage')
        self.assertNotEqual(saved['archive_id'], old['archive_id'])
        self.assertEqual(self.ws.workflow.read(saved['archive_id'])['binding']['plan_revision'], confirmed['revision'])
        answer = '曝光时间越短，移动的物体在画面里的拖影越短。'
        grading = self.turn('answer', '我的回答：' + answer + '请保存点评。')
        current = self.invoke(grading, 'practice_records', action='current')
        self.assertEqual(current['archive_id'], saved['archive_id'])
        self.invoke(grading, 'practice_records', action='read', archive_id=current['archive_id'])
        grade = self.invoke(grading, 'practice_records', action='assess', archive_id=current['archive_id'],
                            answer=answer, feedback='正确指出了曝光时间的影响。', verdict='correct')
        evidence = self.invoke(grading, 'learning_progress', action='read', event_id=grade['event_id'])
        self.assertEqual(evidence['answer'], answer)
        synced = self.invoke(grading, 'learning_progress', action='sync', event_id=grade['event_id'])
        replay = self.invoke(grading, 'learning_progress', action='sync', event_id=grade['event_id'])
        self.assertEqual(synced['learning_topic'], '快门')
        self.assertEqual(synced['learning_status'], 'learning')
        self.assertEqual(replay, {**synced, 'duplicate': True})
        self.assertEqual(self.ws.workflow.evidence(saved['plan_id'])['count'], 1)
        self.assertEqual(self.ws.workflow.read(old['archive_id'])['attempts'], [])
        self.assertEqual(self.ws.plan_service.context('t')['revision'], confirmed['revision'])

    def test_independent_question_with_unrelated_or_negative_stage_reference(self):
        self.draft()
        turn = self.turn('plain', '出一道独立题，不要给当前阶段出题。')
        self.assertEqual(self.practice(turn, 'standalone')['mode'], 'standalone')

    def test_singular_request_cannot_silently_replace_committed_question_with_a_paraphrase(self):
        from agent_core.practice_errors import PracticeValidationError
        from agent_core.tool_policy import known_rejection
        turn=self.turn('terrain','请保存一道等高线判读题。')
        kwargs=dict(action='create',mode='standalone',topic='山形',reference_answer='较陡',rubric='正确比较坡度。')
        original=self.invoke(turn,'practice_records',**kwargs,question='等高线很密集的一侧坡度怎样？',operation_key='one')
        with self.assertRaises(PracticeValidationError) as caught:
            self.invoke(turn,'practice_records',**kwargs,question='同一高度差内，密集的等高线表示陡坡还是缓坡？',operation_key='two')
        self.assertTrue(known_rejection('practice_records',error=caught.exception))
        self.assertEqual(caught.exception.as_tool_error()['error']['existing_archive_id'],original['archive_id'])
        with self.ws.practice._connect() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT status FROM practice_archives')],['waiting'])

    def test_one_question_retried_with_changed_grading_basis_preserves_original_archive(self):
        turn = self.turn('first', '生成一道判断题，题干为“图例中每个图标都代表同一种设施。说明理由。”')
        args = dict(action='create', mode='standalone', topic='地图图例', question='图例中每个图标都代表同一种设施。说明理由。',
                    reference_answer='错误。不同图标可以表示不同设施。', rubric='以图例的符号含义为据。')
        saved = self.invoke(turn, 'practice_records', **args, operation_key='first-key')
        changed = {**args, 'reference_answer': '错误的替代答案', 'rubric': '替代依据'}
        with ThreadPoolExecutor(2) as pool:
            retries = list(pool.map(lambda key: self.invoke(turn, 'practice_records', **changed, operation_key=key),
                                    ['second-key', 'third-key']))
        self.assertTrue(all(row['duplicate'] and row['archive_id'] == saved['archive_id'] for row in retries))
        archived = self.ws.workflow.read(saved['archive_id'])
        self.assertEqual(archived['status'], 'waiting')
        self.assertEqual(archived['binding']['reference_answer'], args['reference_answer'])
        self.assertEqual(archived['binding']['rubric'], args['rubric'])
        with self.ws.practice._connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM practice_archives').fetchone()[0], 1)

        attempts = [('初答', '对。', 'incorrect'), ('订正', '错，图例可以为不同设施定义不同图标。', 'correct')]
        for label, answer, verdict in attempts:
            submit = self.turn(label, f'{label}：{answer}请保存反馈。')
            self.invoke(submit, 'practice_records', action='assess', archive_id=saved['archive_id'],
                        answer=answer, verdict=verdict, feedback='图例可用不同符号表达不同设施。')
        checked = self.ws.workflow.read(saved['archive_id'])['attempts']
        self.assertEqual([(row['answer'], row['assessment']['verdict']) for row in checked],
                         [(answer, verdict) for _, answer, verdict in attempts])

        questions = self.turn('copies', '给两个学习小组各出一道，题干相同，使用各自的评分依据。')
        copy_one = self.invoke(questions, 'practice_records', **args, operation_key='group-a')
        copy_two = self.invoke(questions, 'practice_records', **changed, operation_key='group-b')
        self.assertEqual(len({row['archive_id'] for row in (saved, copy_one, copy_two)}), 3)
        another = self.turn('reissue', '重新出一道相同的题，换评分标准。')
        reissued = self.invoke(another, 'practice_records', **changed, operation_key='first-key')
        self.assertNotIn(reissued['archive_id'], [row['archive_id'] for row in (saved, copy_one, copy_two)])

    def test_explicit_completion_and_next_stage_with_frozen_version(self):
        self.draft()
        self.ws.plan_service.operate('confirm', self.turn('ok', '确认计划'), operation_key='ok')
        for i, message in enumerate(('这部分我完成了，继续后面的学习吧', '这一节学完了，可以进入下一节吗？', '确认完成当前阶段？',
                                     '如果这一节学完了，继续下一节', '他说“这一节学完了，继续下一节”')):
            with self.subTest(message=message), self.assertRaises(PlanValidationError):
                self.invoke(self.turn(f'vague-{i}', message), 'study_plan', action='advance', operation_key=f'vague-{i}')
        self.assertEqual(self.ws.plan_service.context('t')['stage_index'], 0)
        advanced = self.invoke(self.turn('next', '我已经完成当前阶段，请进入下一个阶段。'),
                               'study_plan', action='advance', operation_key='next')
        self.assertTrue(advanced['saved'])
        self.assertEqual(self.ws.plan_service.context('t')['stage_index'], 1)

    def test_named_draft_keeps_user_title_and_authorizes_only_this_draft(self):
        draft = self.turn('map-draft', '请保存“步道图例”两阶段学习计划草案，先辨认图标，再制作图例。先不确认。')
        self.invoke(draft, 'study_plan', action='create', goal='能读懂地图并设计标注',
                    stages=['辨认图标', '标注饮水点'], operation_key='map-draft')
        state = self.ws.plan_service.context('t')
        self.assertEqual(state['title'], '步道图例')
        self.assertEqual(state['goal'], '能读懂地图并设计标注')
        for i, text in enumerate(('我现在确认刚才的野营食品计划。', '请确认“野营食品”计划。', '确认计划A。',
                                  '他说“我现在确认刚才的步道图例计划”。', '我是否应该确认步道图例计划？')):
            with self.subTest(text=text), self.assertRaises(PlanValidationError):
                self.invoke(self.turn(f'other-{i}', text), 'study_plan', action='confirm', operation_key=f'other-{i}')
        self.assertEqual(self.ws.plan_service.context('t')['revision'], state['revision'])
        confirm = self.turn('confirm-map', '我现在确认刚才的步道图例计划，按这份计划开始。不要推进阶段，不要建题。')
        result = self.invoke(confirm, 'study_plan', action='confirm', expected_revision=state['revision'], operation_key='ok')
        self.assertTrue(result['saved'])
        self.assertEqual(result['plan_id'], state['plan_id'])
        self.assertEqual(self.ws.plan_service.context('t')['status'], 'active')
        with self.assertRaises(ValueError):
            self.invoke(confirm, 'study_plan', action='advance', operation_key='no-advance')
        with self.assertRaises(ValueError):
            self.practice(confirm, 'standalone')
        self.assertEqual(self.ws.plan_service.context('t')['stage_index'], 0)
        self.assertIsNone(self.ws.workflow.current('t'))

    def test_bare_confirmation_only_names_a_plan_in_draft_context(self):
        from study_plan_service import confirmation_only_turn
        self.assertFalse(confirmation_only_turn(self.turn('other', '可以，就这样。')))
        self.draft()
        confirmation = self.turn('ok', '确认')
        self.assertTrue(confirmation_only_turn(confirmation))
        self.invoke(confirmation, 'study_plan', action='confirm', operation_key='ok')
        self.assertTrue(confirmation_only_turn(replace(confirmation, plan_context=self.ws.plan_service.context('t'))))
        self.assertFalse(confirmation_only_turn(self.turn('new', '确认')))

    def test_confirming_does_not_answer_an_intake_question(self):
        turn = self.turn('interview', '我想互动制定摄影计划。')
        begin = self.invoke(turn, 'study_plan', action='begin', goal='摄影', operation_key='begin')
        asked = self.invoke(turn, 'study_plan', action='ask', field='schedule', question='每天能学习多久？',
                            options=['半小时', '一小时'], expected_revision=begin['revision'], operation_key='ask')
        with self.assertRaises(PlanValidationError) as same_turn:
            self.invoke(turn, 'study_plan', action='answer', question_id=asked['question']['id'],
                        expected_revision=asked['revision'], operation_key='premature')
        self.assertEqual(same_turn.exception.code, 'question_pending')
        turn = self.turn('agree', '我确认这份计划。')
        with self.assertRaises(PlanValidationError) as caught:
            self.invoke(turn, 'study_plan', action='answer', question_id=asked['question']['id'],
                        expected_revision=asked['revision'], operation_key='answer')
        self.assertEqual(caught.exception.code, 'question_pending')
        self.assertEqual(self.ws.plan_service.context('t')['question'], asked['question'])

    def test_no_lossy_conversion_or_query_broadening(self):
        for value in ('2.0', '01', '1e2', '+2', True, 2.5):
            call = {'name': 'study_plan', 'args': {'action': 'confirm', 'expected_revision': value}}
            self.assertIs(normalize_model_tool_call(call), call)
        call = {'name': 'practice_records', 'args': {'action': 'list', 'topics_exact': []}}
        self.assertIs(normalize_model_tool_call(call), call)

    def test_full_plan_context_retains_dialogue_stages_and_each_evidence_entry(self):
        draft = self.turn('draft', '制定一份摄影草案。')
        objective = '曝光' * 750 + '目标末句'
        background = '自述' * 350 + '基础末句'
        sources = [self.ws.notes.save(f'曝光记录 {i}', f'来源 {i}').note_id for i in range(14)]
        created = self.ws.plan_service.operate('create', draft, goal=objective, background=background,
            stages=[{'title': '曝光', 'objective': objective, 'source_note_ids': sources}], operation_key='draft')
        self.ws.plan_service.operate('confirm', self.turn('yes', '确认计划'), operation_key='yes')
        # 已持久化的用户采集对话和超过历史查询窗口的证据，全部来自本计划。
        dialogue = [{'question': f'学习活动 {i}', 'answer': f'我的回答 {i}'} for i in range(17)]
        next_step = '下一步' * 170 + '末尾指引'
        with self.ws.plans.connect() as db:
            plan_id = created['plan_id']
            raw = json.loads(db.execute('SELECT data FROM study_plans WHERE plan_id=?', (plan_id,)).fetchone()[0])
            raw['dialogue'] = dialogue
            db.execute('UPDATE study_plans SET data=? WHERE plan_id=?', (json.dumps(raw), plan_id))
            db.executemany('INSERT INTO lab_progress_evidence VALUES(?,?,?,?,?,?,?,?,?,?)', [
                ('u', f'e-{i}', plan_id, 'stage-0', 0, f'a-{i}', f's-{i}', i,
                 json.dumps({'next_step': next_step, 'note': f'批改依据 {i}'}), '2026-01-01')
                for i in range(23)])
            db.commit()
        context = self.ws.plan_service.context('t')
        self.assertEqual(context['goal'], objective)
        self.assertEqual(context['self_report']['background'], background)
        self.assertEqual(context['dialogue'], dialogue)
        self.assertEqual(context['stage']['objective'], objective)
        self.assertEqual(context['stages'][0]['source_note_ids'], sources)
        self.assertEqual(len(context['progress']['recent']), 23)
        self.assertEqual(context['progress']['recent'][-1]['next_step'], next_step)
        self.assertEqual(context['progress']['recent'][-1]['note'], '批改依据 0')
        # 显式调用旧的计划解释接口时，也应使用完整采集对话。
        from agent_core.plan_intent import PLAN_INTERPRETER, interpret
        captured = []
        def inspect(payload):
            captured.append(payload)
            return {'allowed': True, 'reason': '测试', 'target_stage_id': '', 'intake': {}}
        token = PLAN_INTERPRETER.set(inspect)
        try:
            interpret('revise', draft, self.ws.plan_service.snapshot('t')['plan'], {})
        finally:
            PLAN_INTERPRETER.reset(token)
        self.assertEqual(captured[0]['answers'], dialogue)

    def test_long_original_intake_and_focus_survive_legacy_repository(self):
        from study_plan_service import handle_plan
        long_text = '拍摄时观察曝光和光源位置。' * 400 + '回答末句。'
        handle_plan(self.ws.plans, None, 'legacy', '/plan-new', 'begin')
        handle_plan(self.ws.plans, None, 'legacy', long_text, 'answer')
        self.assertEqual(self.ws.plans.snapshot('legacy')['plan']['intake']['goal'], long_text)
        self.draft()
        self.ws.plan_service.operate('confirm', self.turn('yes', '确认计划'), operation_key='yes')
        before = self.ws.plans.snapshot('t')
        self.assertTrue(self.ws.plans.update_focus('t', 'focus', before, '光源位置', long_text))
        self.assertEqual(self.ws.plans.snapshot('t')['plan']['current_focus']['question'], long_text)
