"""Exercise the public run_turn path with an isolated database and a scripted model."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from companion_harness.request_pipeline import run_turn
from companion_harness.workspace import ProjectWorkspace
from learning_eval.context_probe import ProbeModel


class ExpressionModel(ProbeModel):
    delegate: bool = False
    corrupt: bool = False

    async def _agenerate(self, messages, **kwargs):
        names = [t['function']['name'] for t in kwargs.get('tools', [])]
        system = str(messages[0].content)
        render = system.startswith('你是最终回复节点')
        self.calls.append((system, names, messages))
        calls = []
        content = '已核实 K-42。'
        if render:
            content = '一起看看，编号是 K-43。' if self.corrupt else '一起看看，编号是 K-42。'
        elif self.delegate and 'start_task' in names and not any(isinstance(m, ToolMessage) for m in messages):
            calls = [dict(name='start_task', id='dispatch', args=dict(agent='research', task='读取附件核实编号',
                     key='lookup', expected_output='附件编号', tool_scope=[{'name':'read_attachment'}]))]
            content = '我先查附件。'
        elif 'submit_task_result' in names:
            if any(isinstance(m, ToolMessage) for m in messages):
                calls = [dict(name='submit_task_result',id='submit',args=dict(summary=content, completion='completed',gaps=[]))]
            else:
                calls = [dict(name='read_attachment',id='read',args={'filename':'目录.txt'})]
            content = ''
        reply = AIMessage(content=content, tool_calls=calls, usage_metadata={'input_tokens':8,'output_tokens':2,'total_tokens':10})
        return ChatResult(generations=[ChatGeneration(message=reply)])


class FinalResponseTests(IsolatedAsyncioTestCase):
    def test_summary_events_memory_and_last_user_message(self):
        from agent_core.final_response import final_messages
        memory = {'kind':'memory_scene', 'content':'以前练习过'}
        history = {'kind':'history_pair', 'content':'前轮摘要'}
        packet = HumanMessage(content='背景\n' + json.dumps([memory, history]),
                              additional_kwargs={'context_origin':{'kind':'assembled_background'}})
        event = HumanMessage(content='较早工具事件的摘要', additional_kwargs={'context_origin':{'kind':'event_history'}})
        context = SimpleNamespace(expression_history=[SystemMessage(content='执行提示'), packet, event])
        manager = SimpleNamespace(expression_prompt='表达提示和人格', context=context, request_id='r',
                                  tasks={'b':{'request_id':'r','agent':'research','result':{'gaps':['缺项']}}})
        messages = final_messages(manager, '用户原话', {'final_answer':'主管结果'})
        self.assertEqual(messages[0].content, manager.expression_prompt)
        self.assertEqual(json.loads(messages[1].content)['历史事件与摘要'], [history])
        self.assertIs(messages[2], event)
        self.assertEqual(len(messages), 6)
        self.assertEqual(messages[3].content, '主管结果')
        self.assertEqual(json.loads(messages[-2].content)['相关记忆'], [memory])
        self.assertEqual(messages[-1].content, '用户原话')

    async def exercise(self, executor, *, delegate=False, corrupt=False):
        with TemporaryDirectory() as temp, patch.dict(os.environ, PET_STORAGE_BACKEND='sqlite'):
            ws = ProjectWorkspace(Path(temp), 'u', 'p', 'thread')
            ws.import_text('目录.txt', '编号 K-42。')
            model = ExpressionModel(delegate=delegate, corrupt=corrupt)
            marker = 'UNIQUE-PERSONA-MARKER'
            args = (ws, '查目录.txt 的编号。' if delegate else '说明 K-42。', model,
                    {'name':'测试角色','persona':marker}, {'policy':{}})
            chunks = []
            options = dict(executor=executor, learn_memory=False, web=False, vision=False, skills_enabled=False,
                           message_id='msg', emit=lambda k,d: chunks.append(d['text']) if k=='chunk' else None)
            result = await run_turn(*args, **options)
            self.assertEqual(result['status'], 'completed', result.get('errors'))
            self.assertEqual(sum(marker in c[0] for c in model.calls), 1)
            self.assertTrue(all({'deliver_stage', 'check_python_example'}.isdisjoint(names) for _, names, _ in model.calls))
            system, names, messages = model.calls[-1]
            self.assertIn(marker, system)
            self.assertEqual(names, [])
            self.assertEqual(messages[-1].content, args[1])
            self.assertFalse(any(isinstance(m, HumanMessage) and str(m.content).startswith('{"任务结果":') for m in messages))
            final = '一起看看，编号是 K-43。' if corrupt else '一起看看，编号是 K-42。'
            self.assertEqual(result['final_answer'], final)
            self.assertEqual(''.join(chunks), result['answer'])
            self.assertEqual(result['answer'].count(final), 1)
            self.assertEqual(ws.conversation.reply_for('thread','msg')['content'], result['answer'])
            self.assertIn('final_response', [e['agent'] for e in result['events'] if e['event']=='model_input_captured'])
            if delegate:
                self.assertIn('read_attachment', result['tool_names'])
                self.assertIn('我先查附件。', result['answer'])
            before = len(model.calls)
            chunks.clear()
            replay = await run_turn(*args, **options)
            self.assertTrue(replay['replayed'])
            self.assertEqual(len(model.calls), before)
            self.assertEqual(''.join(chunks), result['answer'])

    async def test_supervisor_direct(self):
        await self.exercise('multi')

    async def test_supervisor_delegates_and_still_decides_to_finish(self):
        await self.exercise('multi', delegate=True)

    async def test_single_returns_expression_output(self):
        await self.exercise('single', corrupt=True)
