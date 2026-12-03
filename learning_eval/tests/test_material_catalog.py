"""Metadata location and actual assembled inputs; isolated, no provider calls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage, AIMessage
from agent_core.material_catalog import normalize_catalog, select_material_candidates
from agent_core.context_assembly import RequestContext
from notes_repository import NotesRepository


class MaterialCatalogTests(unittest.TestCase):
    def setUp(self):
        self.references = {
            'document_catalog': [{'document_id':'doc-a','name':'电学基础.pdf','status':'registered'},
                                 {'document_id':'doc-b','name':'音乐节奏.pdf'}],
            'attachments': [{'document_id':'doc-a','filename':'a-electric.pdf','name':'电学基础.pdf',
                             'text':'SECRET BODY','content':'SECRET BODY','scope':'project'},
                            {'filename':'old.txt','name':'化学实验.txt'}],
            'note_catalog': [{'note_id':'n1','title':'电流方向整理'},
                             {'note_id':'n2','title':'法语发音','tags':['连读']}],
        }

    def select(self, question, **kwargs):
        return select_material_candidates(normalize_catalog(self.references), question, **kwargs)

    def test_normalization_merges_pdf_and_keeps_real_tool_fields_without_bodies(self):
        rows=normalize_catalog(self.references)
        doc=next(r for r in rows if r.get('document_id')=='doc-a')
        self.assertEqual(doc['filename'],'a-electric.pdf')
        self.assertEqual(set(doc['catalogs']),{'attachments','document_catalog'})
        self.assertNotIn('SECRET BODY',json.dumps(rows))
        self.assertEqual(sum(r.get('document_id')=='doc-a' for r in rows),1)

    def test_chat_has_no_catalog_and_current_upload_still_enters(self):
        rows, report=self.select('今天有点累')
        self.assertEqual(rows,[])
        self.assertEqual(report['status'],'no_catalog_match')
        rows,_=self.select('看看这个',current_ids=['old.txt'])
        self.assertEqual([r['resource_id'] for r in rows],['old.txt'])
        self.assertEqual(rows[0]['selection_reasons'][0]['code'],'current_attachment')

    def test_local_import_is_explicit_even_without_title_mention(self):
        self.references['current_local_files']=[{'file_ref':'file-local','filename':'saved.txt','name':'文件.txt','content':'SECRET'}]
        rows,_=self.select('解释一下')
        self.assertEqual([r['file_ref'] for r in rows],['file-local'])
        self.assertNotIn('SECRET',json.dumps(rows))

    def test_id_boundary_and_missing(self):
        rows,_=self.select('读取 n1')
        self.assertEqual([r['resource_id'] for r in rows],['n1'])
        self.assertTrue(any(r['code']=='explicit_id' for r in rows[0]['selection_reasons']))
        rows,_=self.select('读取 n10')
        self.assertEqual(rows,[])

    def test_title_collision_retains_both(self):
        self.references['note_catalog'].append({'note_id':'n3','title':'电流方向整理'})
        rows,_=self.select('读取电流方向整理')
        self.assertTrue({'n1','n3'} <= {r['resource_id'] for r in rows})

    def test_metadata_search_spans_types_and_tags(self):
        self.references['document_catalog'][0]['description']='约定电流方向的教材'
        rows,_=self.select('找以前电流方向的资料')
        self.assertEqual({r['resource_id'] for r in rows},{'doc-a','n1'})
        rows,_=self.select('找连读的资料')
        self.assertEqual([r['resource_id'] for r in rows],['n2'])

    def test_upload_and_old_note_are_combined(self):
        rows,_=self.select('比较刚上传的文件和以前那篇电流方向笔记',current_ids=['old.txt'])
        self.assertTrue({'old.txt','n1'} <= {r['resource_id'] for r in rows})

    def test_ordinal_uses_displayed_order_not_catalog_order(self):
        recent=[{'message_id':'a1','role':'assistant','content':'1. 音乐节奏.pdf\n2. 电学基础.pdf'}]
        rows,report=self.select('解释第二份',recent=recent)
        self.assertEqual([r['resource_id'] for r in rows],['doc-a'])
        self.assertEqual(report['dialogue_status'],'matched')
        reason=next(r for r in rows[0]['selection_reasons'] if r['code']=='conversation_reference')
        self.assertEqual(reason['message_id'],'a1')

    def test_stale_ordinal_and_unrelated_answer_do_not_choose_arbitrarily(self):
        rows,report=self.select('解释第二份',recent=[{'role':'assistant','content':'找到了音乐节奏.pdf和电学基础.pdf'}])
        self.assertEqual(rows,[])
        self.assertEqual(report['dialogue_status'],'unresolved')
        rows,_=self.select('解释第二份',recent=[{'role':'assistant','content':'1. 音乐节奏.pdf\n2. 已删除的资料.pdf'}])
        self.assertEqual(rows,[])

    def test_ambiguous_dialogue_keeps_candidates_and_unrelated_query_does_not_carry(self):
        recent=[{'role':'assistant','content':'找到了电学基础.pdf和音乐节奏.pdf。','message_id':'a2'}]
        rows,report=self.select('解释刚才那份',recent=recent)
        self.assertEqual(len(rows),2)
        self.assertEqual(report['dialogue_status'],'ambiguous')
        rows,_=self.select('今天有点累',recent=recent)
        self.assertEqual(rows,[])

    def test_current_task_binding_and_scope_are_preserved(self):
        self.references['attachments'].append({'filename':'old.txt','name':'角色文件','scope':'character'})
        rows,_=self.select('继续执行计划',bound_ids=['doc-b'])
        self.assertEqual([r['resource_id'] for r in rows],['doc-b'])
        all_rows=normalize_catalog(self.references)
        self.assertEqual(len([r for r in all_rows if r['resource_id']=='old.txt']),2)

    def test_explicit_targets_survive_lexical_limit(self):
        self.references['note_catalog']=[{'note_id':f'n{i}','title':f'电流方向{i}'} for i in range(30)]
        rows,report=self.select('找电流方向资料，包含 n29',limit=2)
        self.assertIn('n29',{r['resource_id'] for r in rows})
        self.assertGreater(report['deferred_count'],0)

    def test_real_repository_history_and_actual_model_messages(self):
        from companion_harness.workspace import ProjectWorkspace
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t','c')
            first=ws.notes.save('声学练习','BODY MUST STAY IN REPOSITORY')
            second=ws.notes.save('音乐节奏','ANOTHER PRIVATE BODY')
            ws.conversation.add_user('t','找以前的音乐资料',message_id='u1')
            ws.conversation.add_assistant('t','u1','1. 声学练习\n2. 音乐节奏',speaker_id='c')
            manager=SimpleNamespace(log=lambda *a,**kw:None)
            context=RequestContext(ws,'读取第二份',{'note_catalog':ws.notes.catalog()},manager)
            context.load_history(exclude_message_id='u2')
            sources=[s for s in context.assembler.sources if s.kind=='material_index']
            self.assertEqual([s.content['note_id'] for s in sources],[second.note_id])
            core=[SystemMessage('rules'),HumanMessage('读取第二份')]
            result=context.assemble(core,actor='research',step=1)
            packet=json.loads(result[1].content.split('\n',1)[1])
            index=next(s for s in packet if s['kind']=='material_index')
            self.assertEqual(index['origin']['selection_reasons'][0]['code'],'conversation_reference')
            self.assertNotIn('PRIVATE BODY',str(result))
            self.assertNotIn('BODY MUST STAY',str(result))
            self.assertEqual(core[-1].content,'读取第二份')
            # No duplicate candidates after repeated history loading/calls.
            context.load_history(exclude_message_id='u2')
            context.assemble(core,actor='supervisor',step=2)
            self.assertEqual(len([s for s in context.assembler.sources if s.kind=='material_index']),1)

    def test_actual_tool_body_is_not_duplicated_in_background(self):
        ws=SimpleNamespace(user_id='u',project_id='p',thread_id='t',character_id='c')
        context=RequestContext(ws,'电流方向',self.references,SimpleNamespace(log=lambda *a,**kw:None))
        payload={'note_id':'n1','content':'UNIQUE BODY','query_status':'found'}
        context.add('tool_evidence','read_note:n1',{'result':payload},priority=750)
        core=[SystemMessage('rules'),HumanMessage('电流方向'),
              AIMessage('',tool_calls=[{'id':'c1','name':'read_note','args':{'note_id':'n1'}}]),
              ToolMessage(json.dumps(payload),tool_call_id='c1')]
        result=context.assemble(core,actor='research',step=2)
        self.assertEqual(str(result).count('UNIQUE BODY'),1)


class MaterialCatalogPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_request_entry_injects_only_relevant_indexes(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.request_pipeline import run_turn
        from learning_eval.context_probe import ProbeModel
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','t')
            wanted=ws.notes.save('音乐节奏','SECRET-NOTE-BODY')
            noise=ws.notes.save('植物分类','SECRET-OTHER-BODY')
            old=ws.import_attachment('声学入门.txt',b'SECRET-ATTACHMENT-BODY')
            for i in range(41):ws.import_attachment(f'unrelated-{i}.txt',b'unrelated')
            model=ProbeModel()
            result=await run_turn(ws,'找到音乐节奏笔记和声学入门附件的目录，暂不读正文。',model,
                {'name':'测试'},{'id':'fixture'},executor='single',message_id='current',
                learn_memory=False,web=False,vision=False)
            self.assertEqual(result['status'],'completed')
            text=model.calls[0]['text']
            self.assertIn(wanted.note_id,text)
            self.assertIn(old['filename'],text)
            self.assertNotIn(noise.note_id,text)
            self.assertNotIn('SECRET-',text)
            event=next(e for e in result['events'] if e['event']=='context_assembled')
            self.assertEqual(event['material_selection']['candidate_count'],2)


class MaterialCatalogBrowserTests(unittest.TestCase):
    def test_catalog_reasons_and_source_route_in_browser(self):
        from contextlib import ExitStack
        from uuid import uuid4
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_context_inspector_ui import setup, REPORTS
        from agent_core.context_inspector import ContextInputCapture
        fixture=setup(self)
        ws=fixture.runtime.harness.workspace(fixture.session)
        note=ws.notes.save('声学资料 <安全显示>', '正文不进入目录包')
        manager=SimpleNamespace(root=ws.root/'requests'/'catalog-browser',request_id='catalog-browser',log=lambda *a,**kw:None)
        context=RequestContext(ws,'查找声学资料',{'note_catalog':ws.notes.catalog()},manager)
        manager.context=context
        capture=ContextInputCapture(manager,ws)
        messages=context.assemble([SystemMessage('规则'),HumanMessage('查找声学资料')],actor='supervisor',step=1)
        identifier=uuid4()
        capture.on_chat_model_start({},[messages],run_id=identifier,metadata={'phase':'supervisor'})
        capture.finish(identifier,'completed',{'input_tokens':1,'output_tokens':1})
        with sync_playwright() as p, ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie},viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url)
            page.locator('#open-context-inspector').click()
            page.get_by_role('button',name='装配来源',exact=True).click()
            expect(page.locator('.ci-materials')).to_contain_text('目录定位：检查 1 项，候选 1 项')
            card=page.locator('.ci-source-card').filter(has_text='声学资料')
            card.locator('summary').first.click()
            expect(card.locator('.ci-catalog-reasons')).to_contain_text('目录内容匹配')
            expect(card.locator('.ci-catalog-reasons')).to_contain_text('标题：')
            expect(card.locator('.ci-source-locations')).to_contain_text('select_material_candidates')
            expect(card.locator('.ci-source-body')).not_to_contain_text('正文不进入目录包')
            expect(card.locator('.ci-catalog-reasons')).to_contain_text('<安全显示>')
            REPORTS.mkdir(exist_ok=True)
            page.screenshot(path=str(REPORTS/'material-catalog-reasons.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':780})
            self.assertLessEqual(page.locator('#context-inspector').evaluate('(e)=>e.scrollWidth'),391)
            self.assertFalse(errors)


if __name__=='__main__':unittest.main()
