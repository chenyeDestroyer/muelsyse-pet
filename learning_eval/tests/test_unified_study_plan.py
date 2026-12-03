"""真实 SQLite + 可控语义判定；不请求外部模型。"""
import json
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from agent_core.workspace import Workspace
from agent_core.context import TurnContext
from companion_harness.ui_commands import apply_ui_command


class UnifiedPlanTests(unittest.TestCase):
    def setUp(self):
        root = Path('learning_eval/reports'); root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.ws = Workspace(self.tmp.name)
        self.svc = self.ws.plan_service
        self.n = 0
        self.svc.operate('create', goal='Python', stages=['基础', '循环', '函数'], operation_key='seed')
        self.svc.operate('confirm', self.turn('确认计划'), operation_key='confirm')

    def turn(self, text):
        self.n += 1
        mid = f'user-{self.n}'
        from conversation_service import AgentConversation
        AgentConversation(self.ws.conversation).user('lab-thread', text, message_id=mid)
        return TurnContext('lab-user','lab-thread',mid,text,self.svc.context())

    def decision(self, action, target=''):
        from agent_core.plan_intent import PLAN_INTERPRETER
        token = PLAN_INTERPRETER.set(lambda payload: {'allowed': True, 'reason': '明确请求',
            'target_stage_id': target, 'intake': {'goal':'Python','background':'零基础','schedule':'每天半小时'}})
        self.addCleanup(PLAN_INTERPRETER.reset, token)

    def test_explicit_advance_and_idempotency(self):
        self.decision('advance')
        turn = self.turn('/plan-next')
        result = self.svc.operate('advance',turn,expected_revision=2,operation_key='next')
        again = self.svc.operate('advance',turn,expected_revision=2,operation_key='another')
        self.assertEqual(result, again)
        self.assertEqual(self.svc.context()['stage_index'],1)
        self.assertEqual(self.svc.snapshot()['plan']['completed_stage_ids'],['stage-0'])

    def test_button_uses_same_service(self):
        from unittest.mock import patch
        p=self.svc.context()
        command='/plan-action '+json.dumps({'operation':'next','plan_id':p['plan_id'],
            'revision':p['revision'],'stage_index':p['stage_index']})
        with patch.object(self.svc,'operate',wraps=self.svc.operate) as spy:
            result=apply_ui_command(self.ws,command,'button1')
        self.assertTrue(result['saved'])
        self.assertEqual(spy.call_args.args[0],'advance')

    def test_jump_does_not_complete_intervening_stages(self):
        self.decision('jump','stage-2')
        result=self.svc.operate('jump',self.turn('先跳到函数这部分'),stage_id='stage-2',
            expected_revision=2,operation_key='jump')
        self.assertEqual(result['stage_index'],2)
        self.assertEqual(self.svc.snapshot()['plan']['completed_stage_ids'],[])

    def test_insert_preserves_current_and_practice_binding(self):
        self.decision('insert_stage','stage-0')
        question=self.ws.workflow.create(self.turn('按当前阶段出题'),'变量','变量是什么？',
            operation_key='q',mode='stage')
        result=self.svc.operate('insert_stage',self.turn('在基础之前加一节环境安装'),
            stage_index=0, stage={'title':'环境','objective':'安装','activity':'安装软件','check':'运行'},
            expected_revision=2,operation_key='insert')
        self.assertEqual(result['stage_index'],1)
        self.assertEqual(self.svc.context()['stage']['id'],'stage-0')
        self.assertEqual(self.ws.workflow.read(question['archive_id'])['binding']['stage_id'],'stage-0')
        with self.ws.plans.connect() as db:
            index=db.execute('SELECT stage_index FROM study_plan_practices WHERE archive_id=?',(question['archive_id'],)).fetchone()[0]
        self.assertEqual(index,1)

    def test_edit_stage_keeps_id_and_history(self):
        self.decision('edit_stage','stage-1')
        self.svc.operate('edit_stage',self.turn('把循环阶段的练习改成猜数字'),stage_id='stage-1',
            stage={'activity':'写猜数字'},expected_revision=2,operation_key='edit')
        p=self.svc.snapshot()['plan']
        self.assertEqual(p['stages'][1]['id'],'stage-1')
        self.assertEqual(p['stages'][1]['activity'],'写猜数字')
        self.assertEqual(p['status'],'active')
        self.assertTrue(p['edit_history'])

    def test_interview_answer_and_stale_choice(self):
        self.svc.operate('begin',self.turn('重新帮我制定计划'),goal='数学',operation_key='begin')
        p=self.svc.context()
        self.svc.operate('ask',self.turn('我想学数学'),field='background',question='你学过哪些内容？',
            options=['没有学过','学过微积分'],expected_revision=p['revision'],operation_key='ask')
        p=self.svc.snapshot()['plan']
        command='/plan-answer '+json.dumps({'plan_id':p['plan_id'],'revision':p['revision'],
            'question_id':p['question']['id'],'value':'学过高数，但忘了很多'})
        result=apply_ui_command(self.ws,command,'answer1')
        self.assertTrue(result['continue_model'])
        self.assertEqual(self.svc.snapshot()['plan']['intake']['background'],'学过高数，但忘了很多')
        with self.assertRaises(ValueError):apply_ui_command(self.ws,command,'old-answer')

    def test_draft_does_not_invent_missing_intake(self):
        from agent_core.plan_intent import PLAN_INTERPRETER
        token=PLAN_INTERPRETER.set(lambda payload: {'allowed':True,'reason':'请求计划','target_stage_id':'',
            'intake':{'goal':'数学','background':'','schedule':''}})
        self.addCleanup(PLAN_INTERPRETER.reset,token)
        self.svc.operate('create',self.turn('制定数学计划'),goal='数学',stages=['a','b'],operation_key='missing')
        plan = self.svc.snapshot()['plan']
        self.assertEqual(plan['status'], 'draft')
        self.assertFalse(plan['intake'].get('background'))
        self.assertFalse(plan['intake'].get('schedule'))
        self.assertFalse(plan.get('intake_verified'))

    def test_ambiguous_semantics_does_not_write(self):
        from agent_core.plan_intent import PLAN_INTERPRETER
        token=PLAN_INTERPRETER.set(lambda payload: {'allowed':False,'reason':'仅预览',
            'target_stage_id':'','intake':{}})
        self.addCleanup(PLAN_INTERPRETER.reset,token)
        with self.assertRaisesRegex(ValueError,'明确|预览'):
            self.svc.operate('advance',self.turn('下一节有什么？'),operation_key='no')
        self.assertEqual(self.svc.context()['revision'],2)

    def test_stale_version_rejected_and_draft_not_executed(self):
        self.decision('edit_stage','stage-1')
        with self.assertRaisesRegex(ValueError,'版本'):
            self.svc.operate('edit_stage',self.turn('修改循环'),stage_id='stage-1',stage={'activity':'新练习'},
                expected_revision=1,operation_key='old')
        self.svc.operate('begin',self.turn('制定新计划'),operation_key='new')
        p=self.svc.snapshot()['plan']
        self.svc.operate('create',self.turn('按我的目标生成草案'),goal='Python',stages=['变量','函数'],
            expected_revision=p['revision'],operation_key='draft')
        with self.assertRaisesRegex(ValueError,'尚未确认'):
            self.ws.workflow.create(self.turn('按当前阶段出题'),'变量','是什么',mode='stage',operation_key='blocked')
        self.svc.operate('revise',self.turn('草案先改成三个阶段'),stages=['变量','循环','函数'],
            expected_revision=self.svc.context()['revision'],operation_key='revise')
        self.assertEqual(self.svc.context()['status'],'draft')
        from study_plan_dialogue import public_view
        self.assertEqual(len(public_view(self.svc.snapshot())['plan']['stages']),3)

    def test_answer_plain_text_saved_verbatim_and_reopen(self):
        self.svc.operate('begin',self.turn('创建数学计划'),goal='数学',operation_key='new')
        self.svc.operate('ask',self.turn('了解基础'),field='background',question='你的基础？',
            options=['零基础','学过高数'],expected_revision=1,operation_key='ask')
        p=self.svc.snapshot()['plan'];self.decision('answer')
        raw='我学过高数，线性代数比较弱。'
        self.svc.operate('answer',self.turn(raw),question_id=p['question']['id'],expected_revision=2,operation_key='answer')
        from study_plan_repository import StudyPlanRepository
        restored=StudyPlanRepository(self.ws.plans.path,'lab-user').snapshot('lab-thread')['plan']
        self.assertEqual(restored['dialogue'][-1]['answer'],raw)
        self.assertIsNone(restored['question'])

    def test_evidence_after_insertion_uses_stable_id(self):
        q=self.ws.workflow.create(self.turn('按当前阶段出题'),'变量','变量是什么',mode='stage',operation_key='q')
        with self.ws.practice._connect() as db:
            db.execute('INSERT INTO lab_progress_evidence VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('lab-user','e1',q['plan_id'],'stage-0',0,q['archive_id'],'a1',1,'{}','2026-10-26'))
        self.decision('insert_stage','stage-0')
        self.svc.operate('insert_stage',self.turn('在开头新增安装阶段'),stage_index=0,
            stage={'title':'安装'},expected_revision=2,operation_key='insert')
        self.assertEqual(self.ws.workflow.evidence(q['plan_id'],0)['count'],0)
        self.assertEqual(self.ws.workflow.evidence(q['plan_id'],1)['count'],1)

    def test_version_change_before_commit_prevents_write(self):
        from unittest.mock import patch
        original = self.ws.once
        def concurrent_write(*args, **kwargs):
            with self.ws.plans.connect() as db:
                db.execute('UPDATE study_plans SET revision=revision+1')
            return original(*args, **kwargs)
        with patch.object(self.ws, 'once', concurrent_write), self.assertRaisesRegex(ValueError, '版本'):
            self.svc.operate('jump', self.turn('切换到循环'), stage_id='stage-1', expected_revision=2, operation_key='race')
        self.assertEqual(self.svc.context()['stage_index'], 0)

    def test_negative_guard_cannot_be_overridden_by_model(self):
        self.decision('jump','stage-2')
        with self.assertRaises(ValueError):
            self.svc.operate('jump',self.turn('不要修改计划，只看看函数'),stage_id='stage-2',expected_revision=2,operation_key='deny')
        self.assertEqual(self.svc.context()['stage_index'],0)

    def test_question_schema_and_confirm_with_pending_question(self):
        with self.assertRaisesRegex(ValueError,'2～4'):
            self.svc.operate('ask',self.turn('继续了解'),field='clarification',question='选哪个？',options=['a'],
                expected_revision=2,operation_key='invalid')
        self.svc.operate('create',goal='新计划',stages=['a','b'],operation_key='another')
        self.svc.operate('ask',self.turn('计划目标不清楚'),field='clarification',question='目标是？',options=['应用','理论'],
                expected_revision=1,operation_key='clarify')
        with self.assertRaisesRegex(ValueError,'待澄清'):
            self.svc.operate('confirm',self.turn('确认计划'),operation_key='pending')

    def test_changed_operation_key_payload_does_not_reuse_receipt(self):
        self.decision('edit_stage','stage-1')
        turn=self.turn('修改循环阶段')
        self.svc.operate('edit_stage',turn,stage_id='stage-1',stage={'activity':'练习一'},expected_revision=2,operation_key='same')
        with self.assertRaisesRegex(ValueError,'不能改变'):
            self.svc.operate('edit_stage',turn,stage_id='stage-1',stage={'activity':'另一练习'},expected_revision=2,operation_key='same')

    def test_link_existing_standalone_question_and_assess(self):
        q=self.ws.workflow.create(self.turn('保存这道题'),'变量','变量是什么',reference_answer='名称与值的绑定',
            rubric='说明名称和值',mode='standalone',operation_key='standalone')
        self.svc.operate('link_practice',self.turn('把刚才这道题关联当前阶段'),archive_id=q['archive_id'],
            stage_index=0,expected_revision=2,operation_key='link')
        binding=self.ws.workflow.read(q['archive_id'])['binding']
        self.assertEqual(binding['stage_id'],'stage-0')
        result=self.ws.workflow.assess(self.turn('变量把名字和值关联起来'),q['archive_id'],'说明正确','correct',100)
        self.assertTrue(result['event_id'])
        self.ws.workflow.sync_progress(result['event_id'])
        self.assertEqual(self.ws.workflow.evidence(binding['plan_id'],0)['count'],1)

    def test_request_bound_grading_evidence_cannot_be_written_again_under_a_manual_key(self):
        from agent_core.context import bind_turn
        from agent_core.tools import build_tools
        tool = next(t for t in build_tools(self.ws)['learning'] if t.name == 'learning_records')
        args = dict(action='record',topic='节拍判断',status='review',detail='作答及评语',operation_key='a')
        archive = self.ws.workflow.create(self.turn('按当前阶段保存一道练习'),'听辨','它是几拍？',
                                           operation_key='beat',mode='stage')['archive_id']
        turn = self.turn('我的作答是三拍。请批改并留存反馈和学习证据。')
        with bind_turn(turn):
            initial_count = tool.invoke({'action':'list'})['count']
            early = tool.invoke(args)
            self.assertEqual((early['execution_state'],early['saved']),('not_started',False))
            assessed = self.ws.workflow.assess(turn,archive,'本次是四拍','incorrect',0,answer='三拍')
            pending = tool.invoke(args)
            self.assertEqual(pending['error']['events'][0]['event_id'],assessed['event_id'])
            synced = self.ws.workflow.sync_progress(assessed['event_id'])
            for key in ('a','regenerated-key'):
                replay = tool.invoke({**args,'operation_key':key})
                self.assertEqual((replay['query_status'],replay['saved']),('found',False))
                self.assertEqual(replay['events'][0]['record_id'],synced['record_id'])
            self.assertEqual(tool.invoke({'action':'list'})['count'],initial_count + 1)
        for other in (replace(turn, message_id='other'),replace(turn,thread_id='other'),replace(turn,user_id='other')):
            self.assertEqual(self.ws.workflow.assessment_evidence_for_turn(other),[])
        standalone = self.ws.workflow.create(self.turn('另出一道独立题'),'织物','它是什么材料？',
                                             operation_key='fibre',mode='standalone')['archive_id']
        standalone_turn = self.turn('我选棉。请评分并保存学习证据。')
        self.ws.workflow.assess(standalone_turn,standalone,'识别正确','correct',100,answer='棉')
        with bind_turn(standalone_turn):
            self.assertTrue(tool.invoke({**args,'topic':'材料','operation_key':'manual-fibre'})['saved'])
        separate = self.turn('请批改并保存学习证据。另外为听音添加一条学习记录。')
        with bind_turn(separate):
            self.assertTrue(tool.invoke({**args,'topic':'听音','operation_key':'another-goal'})['saved'])

    def test_question_repair_keeps_other_question_failure_in_operation_history(self):
        from types import SimpleNamespace
        from agent_core.agents import ScopedTools
        scope=ScopedTools([],SimpleNamespace(tasks={},log=lambda *a,**k:None),'task')
        old={'name':'study_plan','id':'goal','args':{'action':'ask','field':'goal','question':'目标？','options':['A','B']}}
        other={'name':'study_plan','id':'schedule','args':{'action':'ask','field':'schedule','question':'时间？','options':['C','D']}}
        scope._tool_outcome(old,True,{'error':{'code':'operation_key_required'},'execution_state':'not_started'})
        scope._tool_outcome(other,True,{'error':{'code':'tool_execution_failed'},'execution_state':'unknown'})
        fixed={'name':'study_plan','id':'goal-retry','args':{**old['args'],'operation_key':'new','expected_revision':1}}
        scope._tool_outcome(fixed,False,{'saved':True,'plan_id':'p'})
        self.assertEqual(scope.operation_outcomes['goal']['outcome'],'rejected')
        self.assertEqual(scope.operation_outcomes['goal-retry']['outcome'],'saved')
        self.assertEqual(scope.operation_outcomes['schedule']['outcome'],'unknown_write')
        self.assertEqual(len(scope.tool_errors),1)

if __name__=='__main__':unittest.main()
