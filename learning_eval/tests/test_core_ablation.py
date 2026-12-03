import json
import sys, unittest, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from langchain_core.tools import tool
from agent_core.tool_catalog import union_tools

class CatalogTests(unittest.TestCase):
    def test_shared_and_conflicting_implementation(self):
        @tool
        def read(value: str):
            """Read a value."""
            return value
        @tool('read')
        def other(value: str):
            """Read a value."""
            return 'wrong'
        self.assertEqual(union_tools({'a':[read], 'b':[read]}), [read])
        with self.assertRaises(ValueError):
            union_tools({'a':[read], 'b':[other]})

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatResult, ChatGeneration
from pydantic import Field

class ScriptModel(BaseChatModel):
    responses: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)
    menus: list = Field(default_factory=list)
    @property
    def _llm_type(self): return 'offline-script'
    def bind_tools(self, tools, **kwargs):
        self.menus.append([t.name for t in tools]); return self
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        # The scripted sequence describes execution decisions across turns.
        if str(messages[0].content).startswith('你是最终回复节点'):
            draft = next(m.content for m in reversed(messages) if isinstance(m, AIMessage))
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=draft))])
        self.seen.append(messages)
        response = self.responses.pop(0)
        # 专业Agent现在必须结构化交卷；旧教学脚本的最后文本按“无自报缺口”显式提交。
        # 真实工具错误仍由程序保留；本辅助转换不用于真实模型或单Agent。
        if self.menus and 'submit_task_result' in self.menus[-1] and not response.tool_calls:
            response = AIMessage(content='',tool_calls=[{'name':'submit_task_result','id':'script-submit',
                'type':'tool_call','args':{'summary':response.content or '脚本交卷', 'completion':'completed','gaps':[]}}])
        return ChatResult(generations=[ChatGeneration(message=response)])

class SingleTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_graph_toolmessage_and_replay(self):
        from agent_core.single import run_single_result, configure_single
        from agent_core.coordination import TaskManager
        from agent_core.workspace import Workspace
        with tempfile.TemporaryDirectory(dir=r'E:/LangChain/muelsyse-pet-ablation-tests') as folder:
            workspace=Workspace(Path(folder)/'workspace')
            manager=TaskManager(Path(folder)/'request')

            configure_single(workspace, manager)
            model=ScriptModel(responses=[AIMessage(content='', tool_calls=[{'name':'search_notes','args':{'query':'self'},'id':'c1','type':'tool_call'}]), AIMessage(content='Found the source.')])
            result=await run_single_result(model, manager, '查 self', message_id='one')
            self.assertEqual(result['status'], 'completed', result)
            self.assertTrue(any(isinstance(m, ToolMessage) for m in model.seen[-1]))
            self.assertNotIn('task', model.menus[-1])
            self.assertNotIn('read_file', model.menus[-1])
            self.assertEqual(manager.tasks, {})
            replay=await run_single_result(model, manager, '查 self', message_id='one')
            self.assertTrue(replay['replayed'])
            self.assertEqual(len(model.seen), 2)
    async def test_readonly_and_default_file_tools_blocked(self):
        from agent_core.single import run_single_result, configure_single
        from agent_core.coordination import TaskManager
        from agent_core.workspace import Workspace
        for name,args in [('write_note',{'action':'create','title':'unauthorized','content':'bad'}),('read_file',{'file_path':'/secrets'})]:
            with tempfile.TemporaryDirectory(dir=r'E:/LangChain/muelsyse-pet-ablation-tests') as folder:
                manager=TaskManager(Path(folder)/'request')
                workspace=Workspace(Path(folder)/'workspace'); configure_single(workspace, manager)
                before=list(workspace.notes.list())
                model=ScriptModel(responses=[AIMessage(content='',tool_calls=[{'name':name,'args':args,'id':'c1','type':'tool_call'}]),AIMessage(content='Done')])
                result=await run_single_result(model,manager,'只读查看')
                # A denied operation is recorded; it is not a runtime fault in the current contract.
                self.assertEqual(result['status'],'completed',result)
                outcomes=[o for goal in result['goal_results'] for o in goal['operation_outcomes']]
                self.assertTrue(any(o['outcome']=='denied' and o['execution_state']=='not_started' for o in outcomes),result)
                self.assertEqual(list(workspace.notes.list()),before)
                self.assertTrue(any(isinstance(m,ToolMessage) and m.status=='error' for m in model.seen[-1]))
    async def test_decision_cap(self):
        from agent_core.single import run_single_result, configure_single
        from agent_core.coordination import TaskManager
        from agent_core.workspace import Workspace
        with tempfile.TemporaryDirectory(dir=r'E:/LangChain/muelsyse-pet-ablation-tests') as folder:
            manager=TaskManager(Path(folder)/'request')
            configure_single(Workspace(Path(folder)/'workspace'), manager)
            model=ScriptModel(responses=[AIMessage(content='',tool_calls=[{'name':'search_notes','args':{'query':'self'},'id':'c1','type':'tool_call'}]),AIMessage(content='Done')])
            result=await run_single_result(model,manager,'查self',max_decisions=1)
            self.assertEqual(result['stop_reason'],'decision_limit')
            self.assertEqual(len(model.seen),1)

    async def test_formal_engine_both_arms_same_schema(self):
        from companion_harness.request_pipeline import run_turn
        from companion_harness.workspace import ProjectWorkspace
        schemas=[]
        for arm in ('single','multi'):
            with tempfile.TemporaryDirectory(dir=r'E:/LangChain/muelsyse-pet-ablation-tests') as folder:
                workspace=ProjectWorkspace(folder, 'u', 'p', 't', 'c')
                result=await run_turn(workspace,'hello',ScriptModel(responses=[AIMessage(content='hello')]),
                    {'name':'Test','persona':'清晰'}, {'id':'frozen','policy':{}}, executor=arm,
                    web=False,vision=False,learn_memory=False)
                self.assertEqual(result['status'],'completed', result)
                config=next(e for e in result['events'] if e['event']=='execution_config')
                schemas.append(config['tool_schema_sha256'])
        self.assertEqual(schemas[0],schemas[1])

    async def test_empty_answer_incomplete(self):
        from agent_core.single import run_single_result, configure_single
        from agent_core.coordination import TaskManager
        from agent_core.workspace import Workspace
        with tempfile.TemporaryDirectory(dir=r'E:/LangChain/muelsyse-pet-ablation-tests') as folder:
            manager=TaskManager(Path(folder)/'request')
            configure_single(Workspace(Path(folder)/'workspace'), manager)
            result=await run_single_result(ScriptModel(responses=[AIMessage(content=[])]),manager,'hello')
            self.assertEqual(result['status'],'incomplete')

class DocumentProofTests(unittest.TestCase):
    def test_single_requires_current_actual_read_for_analysis_and_plan(self):
        from companion_harness.document_store import DocumentStore, save_json
        from companion_harness.document_errors import DocumentError
        from agent_core.context import TurnContext
        with tempfile.TemporaryDirectory(dir=r'E:/LangChain/muelsyse-pet-ablation-tests') as folder:
            store=DocumentStore(folder)
            doc=store.register('test.pdf',b'%PDF-test')['document_id']
            save_json(store._folder(doc)/'document.json', {'version':'v1','sections':[{'section_id':'s1','markdown':'real source'}]})
            meta=store.metadata(doc); meta['status']='ready'; save_json(store._folder(doc)/'meta.json',meta)
            turn=TurnContext('u','t','m','制定计划')
            findings=[{'topic':'x','summary':'x','section_ids':['s1']}]
            with self.assertRaises(DocumentError) as caught:
                store.submit_analysis(doc,'v1',findings,[],[],turn)
            self.assertEqual(caught.exception.code,'unread_sources')
            store.read(doc,0,turn,'single')
            result=store.submit_analysis(doc,'v1',findings,[],[],turn)
            stages=[{'day':1,'source_sections':['s1']}]
            with self.assertRaises(DocumentError) as caught:
                store.validate_plan(result['analysis_id'], stages,1,turn,{})
            self.assertEqual(caught.exception.code,'analysis_not_read')
            store.analysis(result['analysis_id'],turn,'single')
            self.assertEqual(store.validate_plan(result['analysis_id'],stages,1,turn,{})['coverage'],1.0)
            with self.assertRaises(DocumentError):
                store.submit_analysis(doc,'v1',findings,[],[],TurnContext('u','t','new','制定计划'))

if __name__ == '__main__': unittest.main()



