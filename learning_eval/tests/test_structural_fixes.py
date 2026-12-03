"""共用后端修复回归：使用不同主题与临时数据，不调用模型。"""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent_core.context import TurnContext, bind_turn, writes_forbidden
from learning_eval.ablation import workspace_at


class PolicyTests(unittest.TestCase):
    def test_denial_attaches_to_its_own_verb_and_object(self):
        text='只给“凿刻”新增学习记录。别改旧记录，别动另一主题。'
        self.assertFalse(writes_forbidden(text,'records','record'))
        self.assertTrue(writes_forbidden(text,'records','update'))
        self.assertFalse(writes_forbidden(text,'notes','update'))
        paired='不要推进计划或创建练习。'
        self.assertTrue(writes_forbidden(paired,'plans','advance'))
        self.assertTrue(writes_forbidden(paired,'practice','create'))
        self.assertFalse(writes_forbidden(paired,'plans','create'))
        self.assertTrue(writes_forbidden('不要修改或删除笔记','notes','update'))
        self.assertTrue(writes_forbidden('不要修改或删除笔记','notes','delete'))

    def test_dont_set_an_exercise_does_not_forbid_grading_or_saving_a_note(self):
        for denial in ('不要建题','别再出一道题','无需布置新的练习题'):
            text='确认图案采集计划；'+denial+'，记下今天的观察。'
            self.assertTrue(writes_forbidden(text,'practice','create'),denial)
            self.assertFalse(writes_forbidden(text,'practice','assess'),denial)
            self.assertFalse(writes_forbidden(text,'notes','create'),denial)
            self.assertFalse(writes_forbidden(text,'plans','confirm'),denial)
        for text in ('请出一道题。','别出错，帮我建题。','把“不要建题”写进题干。','别出题外话。'):
            self.assertFalse(writes_forbidden(text,'practice','create'),text)

    def test_scoped_denial_does_not_make_everything_readonly(self):
        text = '保存摄影练习与笔记，记录为review；不要保存新计划或改旧计划。'
        self.assertFalse(writes_forbidden(text))
        self.assertTrue(writes_forbidden(text, 'plans', 'create'))
        self.assertTrue(writes_forbidden(text, 'plans', 'revise'))
        self.assertFalse(writes_forbidden(text, 'notes', 'create'))
        self.assertFalse(writes_forbidden(text, 'practice', 'create'))
        self.assertFalse(writes_forbidden(text, 'records', 'record'))

    def test_global_denial_and_operations(self):
        for text in ('只读，请解释内容', '先不要保存任何内容', '禁止写入，给我建议', '不记录、不保存'):
            self.assertTrue(writes_forbidden(text), text)
            self.assertTrue(writes_forbidden(text, 'notes', 'create'), text)
        self.assertTrue(writes_forbidden('只读笔记，但允许保存练习', 'notes', 'update'))
        self.assertFalse(writes_forbidden('只读笔记，但允许保存练习', 'practice', 'create'))
        self.assertTrue(writes_forbidden('不要推进计划', 'plans', 'advance'))
        self.assertFalse(writes_forbidden('不要推进计划', 'plans', 'create'))
        self.assertTrue(writes_forbidden('新建笔记，但不要修改旧笔记', 'notes', 'update'))
        self.assertFalse(writes_forbidden('新建笔记，但不要修改旧笔记', 'notes', 'create'))
        self.assertTrue(writes_forbidden('不要写文件或更新记录', 'records', 'record'))
        self.assertTrue(writes_forbidden('不要写文件或更新记录', 'notes', 'create'))
        self.assertFalse(writes_forbidden('只读原文件，同时保存一篇笔记', 'notes', 'create'))

    def test_common_plan_confirmation_and_rejections(self):
        from study_plan_service import plan_action
        snapshot = {'session': {'mode': 'study', 'intake_active': 0}, 'plan': {'status': 'draft'}}
        for text in ('我确认刚才这份计划，现在按它学习。', '同意这个学习计划，开始吧。', '确认当前草案，按这个方案来。',
                     '我确认这份计划，但不要推进阶段或创建练习。'):
            self.assertEqual(plan_action(text, snapshot), ('confirm', ''), text)
        for text in ('先不确认这份计划', '我还没有确认计划', '如何确认这份计划？', '如果我确认这份计划会怎样？',
                     '老师说“确认这个计划”，我还没决定', '我确认答案是42', '确认另一份计划', '修改后再确认这份计划',
                     '我确认计划可以修改吗', '在我确认这份计划之前先介绍内容', '确认计划？', '按这个计划来？'):
            self.assertNotEqual(plan_action(text, snapshot), ('confirm', ''), text)

    def test_confirm_still_checks_real_plan_revision(self):
        with tempfile.TemporaryDirectory() as root:
            ws = workspace_at(Path(root))
            ws.plan_service.operate('create', turn=TurnContext(ws.user_id, ws.thread_id, 'seed', '保存摄影学习计划草案'),
                goal='摄影基础', background='会用手机', schedule='每天20分钟', stages=[{'title':'曝光','objective':'对照照片'}], operation_key='seed')
            current = ws.plan_service.context(ws.thread_id)
            text = '同意这个学习计划，开始吧。'
            turn = TurnContext(ws.user_id, ws.thread_id, 'confirm', text, current)
            stale = copy.deepcopy(current); stale['revision'] -= 1
            with self.assertRaises(ValueError):
                ws.plan_service.operate('confirm', turn=TurnContext(ws.user_id,ws.thread_id,'stale',text,stale), operation_key='old')
            ws.plan_service.operate('confirm', turn=turn, operation_key='confirm')
            self.assertEqual(ws.plan_service.snapshot(ws.thread_id)['plan']['status'], 'active')

    def test_direct_tool_and_service_obey_same_scoped_policy(self):
        from agent_core.tools import build_tools
        from agent_core.tool_catalog import union_tools
        with tempfile.TemporaryDirectory() as root:
            ws = workspace_at(Path(root))
            tools = {t.name:t for t in union_tools(build_tools(ws))}
            text = '保存一篇摄影笔记，记待复习；不要创建计划。'
            msg = ws.conversation.add_user(ws.thread_id, text)
            turn = TurnContext(ws.user_id,ws.thread_id,msg['message_id'],text)
            with bind_turn(turn):
                result = tools['write_note'].invoke({'action':'create','title':'曝光','content':'比较曝光','operation_key':'note'})
                self.assertTrue(result['saved'])
                with self.assertRaises(ValueError):
                    tools['study_plan'].invoke({'action':'create','goal':'摄影','stages':[{'title':'曝光','goal':'比较'}],'operation_key':'plan'})
            denied = TurnContext(ws.user_id,ws.thread_id,'denied','不要保存笔记；可以查询计划。')
            with bind_turn(denied), self.assertRaises(ValueError):
                tools['write_note'].invoke({'action':'create','title':'不应保存','content':'不会写入','operation_key':'bad'})

    def test_csv_text_tool_contract(self):
        from agent_core.tools import build_tools
        from agent_core.tool_catalog import union_tools
        with tempfile.TemporaryDirectory() as root:
            ws = workspace_at(Path(root))
            asset = ws.import_attachment('照片统计.csv', b'topic,total\nexposure,4\n')
            tools = {t.name:t for t in union_tools(build_tools(ws))}
            result = tools['read_attachment'].invoke({'filename':asset['filename']})
            self.assertEqual(result['content'], 'topic,total\nexposure,4\n')

    def test_evidence_without_plan_is_not_an_execution_error(self):
        from agent_core.tools import build_tools
        from agent_core.tool_catalog import union_tools
        with tempfile.TemporaryDirectory() as root:
            ws = workspace_at(Path(root))
            tools = {t.name:t for t in union_tools(build_tools(ws))}
            result = tools['learning_progress'].invoke({'action':'evidence'})
            self.assertFalse(result['applicable'])
            self.assertEqual(result['count'], 0)
            self.assertEqual(result['source'], 'study_plans')


class RecoveryTests(unittest.TestCase):
    def scope(self):
        from agent_core.agents import ScopedTools
        manager = SimpleNamespace(log=lambda *a,**k:None, tasks={})
        return ScopedTools([], manager, 'test')

    def test_invalid_reference_then_other_reader_has_no_repair_obligation(self):
        scope = self.scope()
        failed = {'name':'read_attachment','args':{'filename':'photos.csv'}}
        scope._tool_outcome(failed, True, {'ok':False, 'error':{'code':'invalid_reference'},
                            'execution_state':'not_started'})
        scope._tool_outcome({'name':'document_read','args':{'filename':'photos.csv','start':0}}, False,
                            {'filename':'photos.csv','content':'a,b\n1,2','truncated':False,'query_status':'found'})
        self.assertEqual(scope.tool_errors, {})
        self.assertFalse(scope.recovered_errors)

    def test_other_file_metadata_partial_and_write_do_not_recover(self):
        for name,args,payload in (
            ('document_read',{'filename':'other.csv'},{'content':'ok','truncated':False}),
            ('document_catalog',{}, {'documents':[{'filename':'photos.csv'}]}),
            ('document_read',{'filename':'photos.csv','start':10},{'content':'tail','truncated':False}),
            ('document_read',{'filename':'photos.csv'},{'content':'partial','truncated':True})):
            scope = self.scope()
            scope._tool_outcome({'name':'read_attachment','args':{'filename':'photos.csv'}}, True)
            scope._tool_outcome({'name':name,'args':args}, False,payload)
            self.assertTrue(scope.tool_errors, (name,args))
        scope = self.scope()
        scope._tool_outcome({'name':'document_write','args':{'filename':'photos.csv'}}, True)
        scope._tool_outcome({'name':'document_read','args':{'filename':'photos.csv'}},False,{'content':'ok','truncated':False})
        self.assertTrue(scope.tool_errors)

    def test_answer_integrity_accepts_full_source_not_rewritten_content(self):
        import json
        from learning_eval.benchmark_scoring import original_answer_preserved
        original = '我的回答：光圈影响进光量。请批改并保存。'
        body = '光圈影响进光量。'
        attempt = {'answer':original, 'source_key':'message-4', 'status':'assessed',
                   'assessment':json.dumps({'message_id':'message-4'})}
        self.assertTrue(original_answer_preserved(attempt, original, body, 'message-4'))
        attempt['answer'] = body
        self.assertTrue(original_answer_preserved(attempt, original, body, 'message-4'))
        attempt['answer'] = '光圈决定照片的一切。'
        self.assertFalse(original_answer_preserved(attempt, original, body, 'message-4'))
        attempt['answer'] = original
        self.assertFalse(original_answer_preserved(attempt, original, body, 'another-message'))


class GraphRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_unsupported_reader_then_alternative_finishes_without_repair(self):
        from langchain_core.messages import AIMessage
        from learning_eval.tests.test_core_ablation import ScriptModel
        from agent_core.single import configure_single, run_single_result
        from agent_core.coordination import TaskManager
        from companion_harness.tools import build_extra_tools
        with tempfile.TemporaryDirectory() as root:
            ws = workspace_at(Path(root))
            asset = ws.import_attachment('photography.log', b'exposure: 4 attempts, 1 correct')
            name = asset['filename']
            events = []
            manager = TaskManager(ws.root / 'graph', on_event=events.append)

            configure_single(ws, manager, extra_tools=build_extra_tools(ws))
            model = ScriptModel(responses=[
                AIMessage(content='', tool_calls=[{'id':'r1','name':'read_attachment','args':{'filename':name}}]),
                AIMessage(content='', tool_calls=[{'id':'r2','name':'document_read','args':{'filename':name}}]),
                AIMessage(content='已读取摄影记录：4次练习，1次答对。')])
            try:
                result = await run_single_result(model, manager, '只读摄影附件，告诉我统计。', message_id='read')
                self.assertEqual(result['status'], 'completed', result)
                self.assertTrue(any(e['event'] == 'tool_rejected' for e in events))
                self.assertFalse(any(e['event'] == 'tool_failed' for e in events))
                self.assertFalse(any(e['event'] == 'tool_recovered' for e in events))
            finally:
                await manager.close()


if __name__ == '__main__':
    unittest.main()
