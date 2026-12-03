"""移除额外计划模型调用，保留程序校验。"""
from unittest.mock import Mock
from learning_eval.tests.test_plan_parameter_repair import ParameterTests
from agent_core.plan_intent import PLAN_INTERPRETER
from agent_core.context import bind_turn


class NoExtraIntentTests(ParameterTests):
    def test_confirmed_binding_satisfies_redundant_use_without_another_write(self):
        from dataclasses import replace
        from agent_core.plan_schema import PlanValidationError
        service = self.ws.plan_service
        created = service.operate('create', self.turn, goal='园艺', stages=['播种', '观察'], operation_key='draft')
        pid = created['plan_id']
        turn = replace(self.turn, original_text='确认计划', message_id='authorized-confirm')
        confirmed = service.operate('confirm', turn, plan_id=pid, operation_key='confirm')
        before = service.snapshot(turn.thread_id)
        self.assertEqual(before['session']['plan_id'], pid)
        for key, args in [('first', {'plan_id': pid}), ('second', {})]:
            observed = service.operate('use', turn, operation_key=key, **args)
            self.assertEqual(observed['query_status'], 'found')
            self.assertIs(observed['already_current'], True)
            self.assertNotIn('saved', observed)
            self.assertEqual(observed['revision'], confirmed['revision'])
        self.assertEqual(confirmed['session_plan_id'], pid)
        self.assertEqual(confirmed['session_mode'], 'study')
        self.assertEqual(service.snapshot(turn.thread_id), before)
        self.assertIsNone(service.repo.cached(turn.thread_id, 'lab-plan:use:message:'+turn.message_id))
        with self.assertRaises(PlanValidationError) as stale:
            service.operate('use', turn, plan_id=pid, operation_key='stale', expected_revision=0)
        self.assertEqual(stale.exception.code, 'stale_plan')
        with self.assertRaises(PlanValidationError) as refused:
            service.operate('use', replace(turn, message_id='different-request'), plan_id=pid, operation_key='third')
        self.assertEqual(refused.exception.code, 'intent_needs_clarification')
        other = service.operate('create', self.turn, goal='另外的计划', stages=['准备'], operation_key='other')
        with self.assertRaises(PlanValidationError):
            service.operate('use', turn, plan_id=pid, operation_key='fourth')
        self.assertEqual(service.snapshot(turn.thread_id)['plan']['plan_id'], other['plan_id'])
        switch = replace(turn, message_id='choose', original_text='/plan-use '+pid)
        self.assertTrue(service.operate('use', switch, plan_id=pid, operation_key='choose')['saved'])
        self.assertEqual(service.snapshot(turn.thread_id)['plan']['plan_id'], pid)

    def test_broad_advance_does_not_bypass_explicit_confirmation(self):
        from dataclasses import replace
        created = self.ws.plan_service.operate('create', self.turn, goal='Python',
            stages=['对象', '属性'], operation_key='create')
        confirm = replace(self.turn, original_text='确认计划', message_id='confirm')
        self.ws.plan_service.operate('confirm', confirm, operation_key='confirm')
        vague = replace(self.turn, original_text='这部分我完成了，继续后面的学习吧', message_id='vague')
        with self.assertRaisesRegex(ValueError, '明确授权'):
            self.ws.plan_service.operate('advance', vague, operation_key='next')
        self.assertEqual(self.ws.plan_service.snapshot(self.turn.thread_id)['plan']['current_stage'], 0)

    def test_create_and_update_do_not_call_intent_model(self):
        interpreter = Mock(side_effect=AssertionError('extra model call'))
        token = PLAN_INTERPRETER.set(interpreter)
        try:
            with bind_turn(self.turn):
                created = self.tool.invoke({'action': 'create', 'goal': 'Python',
                    'stages': ['对象', '属性'], 'operation_key': 'create'})
                updated = self.tool.invoke({'action': 'update_intake', 'plan_id': created['plan_id'],
                    'background': '已学习变量', 'operation_key': 'update'})
            self.assertTrue(updated['saved'])
            interpreter.assert_not_called()
        finally:
            PLAN_INTERPRETER.reset(token)
