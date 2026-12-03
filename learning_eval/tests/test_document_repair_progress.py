"""Both normal executors can gather successive document evidence before a plan is verified."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_core.completion import DocumentRepairProgress
from agent_core.task_gaps import remember_attempt
from companion_harness.document_store import save_json
from companion_harness.request_pipeline import run_turn
from companion_harness.workspace import ProjectWorkspace
from .test_resume_execution import PausingModel


class PageModel(PausingModel):
    doc: str = ''
    pages_requested: int = 0
    next_call: int = 0

    async def _agenerate(self, messages, **kwargs):
        names = {t['function']['name'] for t in kwargs.get('tools', [])}
        prompts = sum(isinstance(m, HumanMessage) and '程序核验未通过' in str(m.content) for m in messages)
        name, args = '', {}
        if 'start_task' in names:
            if self.pages_requested < min(4, prompts + 1):
                self.pages_requested += 1
                name, args = 'start_task', {'agent':'research', 'key':f'page-{self.pages_requested}',
                    'task':f'核对第{self.pages_requested}页来源', 'expected_output':'实际页号与来源',
                    'tool_scope':[{'name':'document_page_source','actions':[]}]}
        elif 'submit_task_result' in names:
            replies = [m for m in messages if isinstance(m, ToolMessage)]
            if not replies:
                name, args = 'document_page_source', {'document_id':self.doc, 'page':self.pages_requested}
            elif 'submitted' not in str(replies[-1].content):
                name, args = 'submit_task_result', {'summary':'本页来源已读。','completion':'completed','gaps':[]}
        elif 'document_page_source' in names and self.pages_requested < min(4, prompts + 1):
            self.pages_requested += 1
            name, args = 'document_page_source', {'document_id':self.doc, 'page':self.pages_requested}
        self.next_call += 1
        reply = AIMessage(content='' if name else '本轮先报告查过的来源。', tool_calls=[
            {'id':f'page-call-{self.next_call}', 'type':'tool_call', 'name':name,'args':args}] if name else [])
        return ChatResult(generations=[ChatGeneration(message=reply)])


class DocumentRepairTests(unittest.IsolatedAsyncioTestCase):
    def seed(self, root):
        workspace = ProjectWorkspace(str(root),'bookbinder','press','folio','fixture')
        meta = workspace.documents.register('版画装订.pdf', b'%PDF-1.4 simulated source')
        doc = meta['document_id']
        folder = workspace.documents.root / doc
        save_json(folder/'meta.json', {**meta, 'version':'edition-a','status':'ready'})
        save_json(folder/'document.json', {'document_id':doc,'version':'edition-a', 'sections':[],
                  'pages':[{'page':i,'image_file':f'page-{i}.png','blocks':[]} for i in range(1,5)]})
        workspace.request_document_ids = [doc]
        return workspace, doc

    async def test_each_new_source_page_earns_correction_but_repeated_promises_stop(self):
        for arm in ('single', 'multi'):
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as tmp:
                ws, doc = self.seed(Path(tmp))
                model = PageModel(doc=doc)
                result = await run_turn(ws, '根据这份版画资料给我做三天的学习计划', model,
                        {'name':'Test','persona':'核对来源'}, {'id':'fixture','policy':{}},
                        executor=arm, web=False, vision=False, learn_memory=False,
                        skills_enabled=False)
                self.assertEqual(result['stop_reason'], 'document_plan_unverified', result['errors'])
                pages = [e['arguments']['page'] for e in result['events']
                         if e['event']=='tool_started' and e.get('tool')=='document_page_source']
                self.assertEqual(pages, [1,2,3,4])
                reads = [e for e in result['events'] if e['event']=='tool_finished' and e.get('tool')=='document_page_source']
                self.assertEqual(len(reads), 4)
                self.assertIsNone(ws.plan_service.snapshot(ws.thread_id)['plan'])

    def test_only_current_authorized_source_and_real_current_version_survive_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, doc = self.seed(Path(tmp))
            turn = SimpleNamespace(document_requirement={'required':True,'document_ids':[doc]})
            def proof(doc_id=doc, version='edition-a', scope='project', failed=False, number=1, status='found'):
                store = SimpleNamespace(successful_operations={}, gap_attempts={})
                call = {'id':f'call-{number}', 'name':'document_page_source', 'args':{'document_id':doc_id,'page':number}}
                payload = {'document_id':doc_id, 'version':version, 'query_status':status, 'count':int(status=='found'),
                           'page':number, 'knowledge_scope':scope}
                remember_attempt(store,call,failed,payload)
                return list(store.successful_operations.values())
            guard = DocumentRepairProgress({'stalled':2})
            for invalid in (proof('other'), proof(version='old'), proof(scope='shared'), proof(failed=True),
                            proof(status='empty'), []):
                self.assertFalse(guard.allow(ws,turn,invalid))
            self.assertTrue(guard.allow(ws,turn,proof()))
            guard = DocumentRepairProgress(guard.snapshot())
            for _ in range(2):
                self.assertTrue(guard.allow(ws,turn,proof()))
            self.assertFalse(guard.allow(ws,turn,proof()))
            self.assertTrue(guard.allow(ws,turn,proof(number=2)))

    def test_actual_section_and_content_addressed_analysis_receipts_advance_each_stage_once(self):
        from agent_core.context import TurnContext
        with tempfile.TemporaryDirectory() as tmp:
            ws, doc = self.seed(Path(tmp))
            save_json(ws.documents.root/doc/'document.json', {'document_id':doc, 'version':'edition-a',
                      'pages':[], 'sections':[{'section_id':'plate-a','markdown':'铜版压印的转印方向。'}]})
            turn = TurnContext('bookbinder','folio','proof-turn','请基于这份版画资料制定学习计划',
                               document_requirement={'required':True,'document_ids':[doc]})
            sections = ws.documents.read(doc, 0, turn, 'research')
            saved = ws.documents.submit_analysis(doc,'edition-a',[{'topic':'转印','summary':'核实印迹方向',
                'prerequisites':[], 'section_ids':['plate-a']}], [], [], turn)
            analysis = ws.documents.analysis(saved['analysis_id'], turn, 'learning')
            guard = DocumentRepairProgress({'stalled':2})
            scope = SimpleNamespace(successful_operations={}, gap_attempts={})
            for tool, payload in [('document_read_sections',sections), ('document_analysis_submit',saved),
                                  ('document_analysis_read',dict(analysis,query_status='found'))]:
                remember_attempt(scope,{'id':tool,'name':tool,'args':{}},False,payload)
                self.assertTrue(guard.allow(ws,turn,scope.successful_operations.values()))
                self.assertEqual(guard.stalled,0)
                guard = DocumentRepairProgress(guard.snapshot())
            for i in range(3):
                remember_attempt(scope,{'id':str(i),'name':'document_analysis_submit',
                                  'args':{'operation_key':str(i)}},False,saved)
                self.assertEqual(guard.allow(ws,turn,scope.successful_operations.values()),i<2)
