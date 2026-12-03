"""从实际工具入参到项目存储和模型提示，检查长正文的末尾及类型约束。"""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import wave

from pydantic import ValidationError

from agent_core.context import TurnContext, bind_turn
from agent_core.tools import build_tools
from agent_core.plan_schema import PlanValidationError
from character_profile import build_role_prompt, import_persona, normalize_character
from companion_harness.tools import build_extra_tools
from companion_harness.workspace import ProjectWorkspace
from study_plan_service import Draft, Stage
from voice_service import VoiceService


class PlanMaterialTransport(unittest.TestCase):
    def test_foreign_or_invented_note_cannot_become_a_new_plan_source(self):
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(Path(folder),'u','one','t')
            other=ProjectWorkspace(Path(folder),'u','two','t')
            foreign=other.notes.save('器材清单','另一项目的独有备注').note_id
            local=ws.notes.save('本次记录','只在这里使用')
            second=ws.notes.save('读数说明','明确本题单位')
            turn=TurnContext('u','t','request','请存一个计划草案。')
            def create(source):
                return ws.plan_service.operate('create',turn,goal='器材',operation_key='draft',
                    stages=[{'id':'s','title':'测量','source_note_ids':[local.note_id,source]}])
            for invalid in ('invented',foreign,'../two/note'):
                with self.assertRaises(PlanValidationError) as caught:
                    create(invalid)
                self.assertEqual((caught.exception.code,caught.exception.field),
                                 ('invalid_reference','stages[0].source_note_ids[1]'))
                self.assertIsNone(ws.plan_service.snapshot('t')['plan'])
            result=create(second.note_id)
            self.assertTrue(result['saved'])
            # A later deletion should not prevent a retry of the already committed request.
            local.path.unlink()
            self.assertEqual(create(second.note_id)['revision'],result['revision'])
            self.assertEqual(ws.plan_service.snapshot('t')['plan']['stages'][0]['source_note_ids'],
                             [local.note_id,second.note_id])
            edit=TurnContext('u','t','revise','把测量阶段的活动改为重新校准。')
            update=dict(stage_id='s',expected_revision=result['revision'],operation_key='edit')
            with self.assertRaises(PlanValidationError) as invalid:
                ws.plan_service.operate('edit_stage',edit,stage={'source_note_ids':[foreign]},**update)
            self.assertEqual(invalid.exception.field,'stage.source_note_ids[0]')
            self.assertEqual(ws.plan_service.snapshot('t')['plan']['revision'],result['revision'])
            edited=ws.plan_service.operate('edit_stage',edit,stage={'activity':'重新校准'},**update)
            self.assertEqual(edited['revision'],result['revision']+1)

    def test_draft_stage_sources_and_task_detail_round_trip(self):
        body = '已有学习观察。' * 1600 + '末段含有下一步的唯一依据'
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'u', 'p', 't')
            note_ids = [ws.notes.save(f'实验记录 {i}', str(i)).note_id for i in range(23)]
            plan_tool = next(t for group in build_tools(ws).values() for t in group if t.name == 'study_plan')
            task_tool = next(t for group in build_extra_tools(ws).values() for t in group if t.name == 'task_board')
            message = '请保存这份学习计划草案，并创建对应的项目待办。'
            ws.conversation.add_user('t', message, message_id='request')
            with bind_turn(TurnContext('u', 't', 'request', message, ws.plan_service.context('t'),
                                       request_message_id='request')):
                stage = dict(title='实验对照', objective=body, activity=body, check=body, source_note_ids=note_ids)
                args = dict(action='create', operation_key='draft', goal=body, background=body,
                            schedule=body, stages=[stage])
                with self.assertRaises(ValidationError) as invalid:
                    plan_tool.invoke({**args, 'stages': [{**stage, 'source_note_ids': {'item': note_ids}}]})
                self.assertIn('source_note_ids', str(invalid.exception))
                self.assertFalse(ws.plan_service.snapshot('t').get('plan'))
                plan_tool.invoke(args)
                task_tool.invoke(dict(action='create', title='检查实验记录', detail=body))
                tasks = task_tool.invoke(dict(action='list'))['tasks']
                self.assertEqual(tasks[0]['detail'], body)
            plan = ws.plan_service.snapshot('t')['plan']
            self.assertEqual(plan['overall_goal'], body)
            self.assertEqual(plan['intake'], dict(goal=body, background=body, schedule=body))
            self.assertEqual({key: plan['stages'][0][key] for key in stage}, stage)
            old_stage = Stage.model_validate({key: stage[key] for key in ('title', 'objective', 'activity', 'check')})
            self.assertEqual(Draft(title='入门', overall_goal=body, stages=[old_stage] * 3).overall_goal, body)

    def test_imported_persona_reaches_role_prompt(self):
        body = '喜欢观察天气。' * 34000 + '末段设定独自命名为雨幕'
        self.assertGreater(len(body), 200000)
        profile = normalize_character({'persona': import_persona('人物.txt', body.encode())})
        with patch('character_profile.get_character', return_value=profile):
            self.assertIn(body, build_role_prompt('companion', '请回答。'))

    def test_valid_transcription_reaches_caller(self):
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as wav:
            wav.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            wav.writeframes(bytes(1600))
        body = '转写原文。' * 4000 + '末段待核对'
        store = Mock()
        store.provider.return_value = {'model': 'fixed-asr', 'language': 'zh'}
        voice = VoiceService(store)
        with patch.object(voice, '_request', return_value=json.dumps({'text': body}).encode()):
            self.assertEqual(voice.transcribe(stream.getvalue()), body)
