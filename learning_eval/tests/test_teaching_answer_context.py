"""合成音乐与地图课，验证正式答复模型实际接收的教学约束、用户条件和笔记证据。

脚本模型仅记录输入，不把预先写好的回答当作真实模型的教学质量。
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from pydantic import Field

from companion_harness.request_pipeline import run_turn, strategy_snapshot
from companion_harness.workspace import ProjectWorkspace
from learning_eval.tests.test_core_ablation import ScriptModel


class WriterProbe(ScriptModel):
    writing_instructions: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.writing_instructions.extend(tool.description for tool in tools if tool.name == 'write_note')
        return super().bind_tools(tools, **kwargs)


class TeachingAnswerContextTests(unittest.IsolatedAsyncioTestCase):
    async def run_lesson(self, question, model, executor):
        return await run_turn(self.ws, question, model, {'name': '学习伙伴', 'persona': '简短直说'},
                              strategy_snapshot(), executor=executor, message_id='lesson',
                              learn_memory=False, web=False, vision=False,
                              skills_enabled=False)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = ProjectWorkspace(Path(temp.name), 'learner', 'classroom', 'conversation')

    def system_text(self, messages):
        return '\n'.join(str(message.content) for message in messages if isinstance(message, SystemMessage))

    async def test_unspecified_learning_conditions_reach_public_reply_model(self):
        question = '我想试着学音乐，还没有想好学哪种乐器，今天能做什么？'
        model = ScriptModel(responses=[AIMessage(content='已接收音乐学习问题。')])
        result = await self.run_lesson(question, model, 'multi')
        self.assertEqual(result['status'], 'completed')
        messages = model.seen[-1]
        instructions = self.system_text(messages)
        self.assertIn('仅凭当前对话就能尝试并看到结果', instructions)
        self.assertIn('会影响下一步的缺项', instructions)
        self.assertIn('已知基础、表达偏好和未知条件', instructions)
        self.assertTrue(any(question in str(m.content) for m in messages))

    async def test_explanation_receives_actual_source_and_consistent_mapping_guidance(self):
        note = self.ws.notes.save('地图图例', '图例说明符号的含义。这张步道图上，空心菱形表示饮水点。')
        question = '我熟悉公交换乘图。读《地图图例》，用一个类比解释图例与图上一处记号的关系，附笔记编号。'
        model = ScriptModel(responses=[
            AIMessage(content='', tool_calls=[{'id': 'read-map', 'name': 'read_note', 'type': 'tool_call',
                                               'args': {'note_id': note.note_id}}]),
            AIMessage(content='已接收地图笔记。')])
        result = await self.run_lesson(question, model, 'single')
        self.assertEqual(result['status'], 'completed')
        messages = model.seen[-1]
        instructions = self.system_text(messages)
        self.assertIn('始终保持对应一致', instructions)
        self.assertIn('示范实际给出的条件', instructions)
        self.assertIn('它支持的事实旁标明来源编号', instructions)
        self.assertIn('自行设计的例子或推演', instructions)
        self.assertIn('已有答案直接沿用', instructions)
        evidence = next(json.loads(m.content) for m in messages if isinstance(m, ToolMessage) and m.name == 'read_note')
        self.assertEqual(evidence['facts']['id'], note.note_id)
        self.assertEqual(evidence['content_blocks'][0]['text'], note.content)
        self.assertTrue(any(question in str(m.content) for m in messages))

    async def test_writer_receives_literal_requirements_and_saves_distinct_note_bodies(self):
        question = '新建两篇笔记。《比例》正文要包含“1∶25 000”，解释它表示什么。《测距》正文要包含“30 cm”，写一个估测方法。'
        bodies = {'比例': '1∶25 000 表示图上一份长度相当于地面同单位的 25 000 份。',
                  '测距': '30 cm：拿直尺量一段绳子，再用绳子的长度估测桌宽。'}
        calls = [{'id': f'save-{index}', 'name': 'write_note', 'type': 'tool_call',
                  'args': {'action': 'create', 'title': title, 'content': body, 'operation_key': f'map-{index}'}}
                 for index, (title, body) in enumerate(bodies.items())]
        model = WriterProbe(responses=[AIMessage(content='', tool_calls=calls), AIMessage(content='已收到保存结果。')])
        result = await self.run_lesson(question, model, 'single')
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(any('对应笔记的content中逐字保留' in text for text in model.writing_instructions))
        self.assertIn('委派要求和成品都只处理指定的对象、时段与指标', self.system_text(model.seen[0]))
        self.assertTrue(any(question in str(message.content) for message in model.seen[0]))
        self.assertEqual({note.title: note.content for note in self.ws.notes.list()},
                         {title: f'# {title}\n\n{body}\n' for title, body in bodies.items()})

    async def test_labeled_material_and_audience_restrictions_reach_the_reply_model(self):
        from agent_core.agents import PROMPTS
        note = self.ws.notes.save('排练日程', '学员版：周三学习三连音。\n教师自用：排椅图抄在绿便签。')
        question = '读《排练日程》，给第一次来的学员写一句提醒，仅使用学员版。'
        model = ScriptModel(responses=[
            AIMessage(content='', tool_calls=[{'name': 'read_note', 'id': 'read-schedule', 'type': 'tool_call',
                                               'args': {'note_id': note.note_id}}]),
            AIMessage(content='周三我们一起练习三连音。')])
        result = await self.run_lesson(question, model, 'single')
        self.assertEqual(result['status'], 'completed')
        messages = model.seen[-1]
        self.assertIn('交接中仅摘录获准的区段', PROMPTS['research'])
        self.assertIn('开场、过程说明和结尾也不能复述受限材料的细节或主题', self.system_text(messages))
        original = next(json.loads(m.content)['content_blocks'][0]['text'] for m in messages if isinstance(m, ToolMessage) and m.name == 'read_note')
        self.assertEqual(original, note.content)
        self.assertTrue(any(question in str(m.content) for m in messages))
