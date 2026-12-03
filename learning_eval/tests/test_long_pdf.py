"""长文管线与按页入库；全部生成合成PDF，不包含用户书本。"""
from contextlib import closing
import asyncio
import hashlib
import importlib.util
import inspect
import json
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf
from companion_harness.knowledge import KnowledgeStore


def make_pdf(pages):
    with pymupdf.open() as doc:
        for n in range(pages):
            page=doc.new_page(width=200,height=120)
            page.insert_text((20,45),f'Synthetic page {n+1}; formula x = y + 1')
        return doc.tobytes()


class LongPDFTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.calls=[]
        self.fail_start=None

    def pipeline(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.pdf_pipeline'),'缺少分批持久化解析管线')
        from companion_harness.pdf_pipeline import parse_document
        return parse_document

    def worker(self, source, output, start, end, use_formula_ocr, check=None):
        self.calls.append((start,end))
        if start==self.fail_start:
            raise ValueError('synthetic batch failure')
        output.parent.mkdir(parents=True,exist_ok=True)
        (output.parent/'assets').mkdir(exist_ok=True)
        pages=[]
        with pymupdf.open(source) as doc:
            for index in range(start,end):
                file=f'assets/page-{index+1:04d}.png'
                (output.parent/file).write_bytes(doc[index].get_pixmap().tobytes('png'))
                pages.append({'page':index+1,'markdown':f'Synthetic page {index+1}','blocks':[],
                              'warnings':[],'_image_file':file})
        output.write_text(json.dumps({'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
            'pages':pages,'outline':[],'formula_count':0,
            'formula_ocr_count':0,'warnings':[],'elapsed_seconds':.01}),encoding='utf-8')

    def test_source_limit_accepts_book_and_worker_has_page_range(self):
        from companion_harness import pdf_parser
        self.assertGreaterEqual(pdf_parser.MAX_PAGES,412,'100页限制拒绝了用户书本')
        self.assertIn('page_start',inspect.signature(pdf_parser._parse_pdf_in_process).parameters)

    def test_upload_container_is_not_falsely_marked_truncated_over_300_pages(self):
        from companion_harness.documents import extract_document
        result=extract_document('synthetic-book.pdf',make_pdf(301))
        self.assertFalse(result['truncated'])
        self.assertIn('301物理页',result['text'])

    def test_formula_source_tool_is_available_to_specialists(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.document_tools import document_tools
        ws=ProjectWorkspace(self.root/'ws','u','p','t')
        names={t.name for t in document_tools(ws,'research')}
        self.assertIn('document_formula_read',names,'缺少按需公式读取入口')

    def test_formula_source_preserves_bbox_and_rejects_out_of_page(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.formula_tools'),'缺少公式证据适配层')
        from companion_harness.formula_tools import formula_source
        from companion_harness.document_store import DocumentStore
        store=DocumentStore(self.root/'docs')
        identifier=store.register('s.pdf',make_pdf(1))['document_id']
        source=formula_source(store,identifier,1,[10,20,195,80],'')
        self.assertEqual(source['bbox'],[10,20,195,80])
        self.assertIn('Synthetic page 1',source['native_text'])
        self.assertTrue(store.artifact(identifier,source['image_file']).is_file())
        with self.assertRaises(ValueError):formula_source(store,identifier,1,[-1,0,30,30],'')


    def test_batching_preserves_original_page_numbers_and_reuses_cache(self):
        parse=self.pipeline();raw=make_pdf(45)
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            r=parse(raw,'synthetic.pdf',self.root/'cache',batch_size=20)
            self.assertEqual([p['page'] for p in r['pages']],list(range(1,46)))
            self.assertEqual(self.calls,[(0,20),(20,40),(40,45)])
            r2=parse(raw,'synthetic.pdf',self.root/'cache',batch_size=20)
            self.assertEqual(len(self.calls),3)

    def test_same_original_reuses_all_committed_batches(self):
        parse=self.pipeline(); raw=make_pdf(45)
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            parse(raw,'s.pdf',self.root/'cache',batch_size=20)
            parse(raw,'s.pdf',self.root/'cache',batch_size=20)
        self.assertEqual(len(self.calls),3)

    def test_failed_batch_resumes_from_last_completed_range(self):
        parse=self.pipeline(); raw=make_pdf(45); self.fail_start=20
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            with self.assertRaisesRegex(ValueError,'21.*40'):
                parse(raw,'s.pdf',self.root/'cache',batch_size=20)
            self.fail_start=None
            r=parse(raw,'s.pdf',self.root/'cache',batch_size=20)
        self.assertEqual(self.calls.count((0,20)),1)
        self.assertEqual(len(r['pages']),45)

    def test_cancel_keeps_completed_batch_and_does_not_start_next(self):
        parse=self.pipeline(); raw=make_pdf(45)
        def check():
            if self.calls:raise InterruptedError('cancelled fixture')
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            with self.assertRaises(InterruptedError):
                parse(raw,'s.pdf',self.root/'cache',batch_size=20,check=check)
            r=parse(raw,'s.pdf',self.root/'cache',batch_size=20)
        self.assertEqual(self.calls.count((0,20)),1)
        self.assertEqual(len(r['pages']),45)

    def test_progress_reports_real_completed_pages(self):
        parse=self.pipeline(); progress=[]
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            parse(make_pdf(25),'s.pdf',self.root/'cache',batch_size=20,progress=progress.append)
        self.assertEqual([p['completed_pages'] for p in progress],[20,25])
        self.assertTrue(all(p['total_pages']==25 for p in progress))

    def test_corrupt_receipt_or_missing_image_rebuilds_only_damaged_batch(self):
        parse=self.pipeline();raw=make_pdf(25);cache=self.root/'cache'
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            parse(raw,'s.pdf',cache)
            receipt=next(cache.rglob('batch-0021-0025.json'))
            receipt.write_text('{broken',encoding='utf-8')
            parse(raw,'s.pdf',cache)
            receipt=next(cache.rglob('batch-0001-0020.json'))
            bundle=json.loads(receipt.read_text(encoding='utf-8'))
            (receipt.parent/bundle['directory']/bundle['result']['pages'][0]['_image_file']).unlink()
            parse(raw,'s.pdf',cache)
        self.assertEqual(self.calls,[(0,20),(20,25),(20,25),(0,20)])

    def test_incomplete_worker_result_is_never_committed(self):
        parse=self.pipeline();raw=make_pdf(2)
        def incomplete(source,output,start,end,use_formula_ocr,check):
            self.worker(source,output,start,end,use_formula_ocr,check)
            data=json.loads(output.read_text(encoding='utf-8'));data['pages'].pop()
            output.write_text(json.dumps(data),encoding='utf-8')
        with patch('companion_harness.pdf_pipeline.run_batch',incomplete):
            with self.assertRaisesRegex(ValueError,'不完整'):
                parse(raw,'s.pdf',self.root/'cache')
        self.assertEqual(list((self.root/'cache').rglob('batch-*.json')),[])

    def test_partial_cache_source_is_repaired_and_wrong_source_receipt_rebuilt(self):
        parse=self.pipeline();raw=make_pdf(3);cache=self.root/'cache'
        with patch('companion_harness.pdf_pipeline.run_batch',self.worker):
            parse(raw,'s.pdf',cache,batch_size=2)
            source=next(cache.rglob('source.pdf'));source.write_bytes(b'%PDF-partial fixture')
            receipt=next(cache.rglob('batch-0003-0003.json'))
            data=json.loads(receipt.read_text(encoding='utf-8'));data['result']['source_sha256']='f'*64
            receipt.write_text(json.dumps(data),encoding='utf-8')
            parse(raw,'s.pdf',cache,batch_size=2)
        self.assertEqual(source.read_bytes(),raw)
        self.assertEqual(self.calls,[(0,2),(2,3),(2,3)])

    def test_cancel_during_worker_kills_child_and_store_records_cancelled(self):
        from companion_harness.pdf_pipeline import run_batch
        from companion_harness.document_store import DocumentStore
        store=DocumentStore(self.root/'store');identifier=store.register('s.pdf',make_pdf(1))['document_id']
        def cancel():raise asyncio.CancelledError()
        children=[];popen=subprocess.Popen
        def capture(*args,**kwargs):
            child=popen(*args,**kwargs);children.append(child);return child
        source=self.root/'s.pdf';source.write_bytes(make_pdf(1))
        with patch('companion_harness.pdf_pipeline.subprocess.Popen',capture):
            with self.assertRaises(asyncio.CancelledError):
                run_batch(source,self.root/'out.json',0,1,False,cancel)
        self.assertIsNotNone(children[0].poll())
        with patch('companion_harness.pdf_parser.parse_pdf',side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):store.prepare(identifier)
        self.assertEqual(store.metadata(identifier)['status'],'cancelled')

    def test_real_process_restart_reuses_committed_batch(self):
        source=self.root/'s.pdf';source.write_bytes(make_pdf(3));output=self.root/'probe'
        command=[sys.executable,'-m','learning_eval.tests.long_pdf_probe',str(source),str(output),'--batch-size','1']
        process=subprocess.Popen(command+['--pause-after','1'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            deadline=time.monotonic()+60
            while not (output/'paused.marker').exists():
                if process.poll() is not None:self.fail('探针在提交第一批前退出')
                if time.monotonic()>deadline:self.fail('等待真实第一批超时')
                time.sleep(.1)
            receipt=next(output.rglob('batch-0001-0001.json'))
            before=receipt.read_bytes();mtime=receipt.stat().st_mtime_ns
            process.kill();process.wait(timeout=10)
            resumed=subprocess.run(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=90,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(resumed.returncode,0,resumed.stderr.decode(errors='replace')[-1000:])
            summary=json.loads((output/'completed.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['physical_pages'],[1,2,3])
            self.assertEqual(receipt.read_bytes(),before);self.assertEqual(receipt.stat().st_mtime_ns,mtime)
            events=[json.loads(line) for line in (output/'events.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertTrue(events[1]['cache_reused'])
        finally:
            if process.poll() is None:process.kill()
            process.wait(timeout=10)

    def test_pagewise_knowledge_import_exceeds_old_whole_document_limit(self):
        kb=KnowledgeStore(self.root/'kb')
        self.assertTrue(callable(getattr(kb,'replace_pdf',None)),'缺少按页PDF原子入库')
        pages=[{'page':i,'markdown':'正文'+str(i)+'甲'*2000} for i in range(1,413)]
        result=kb.replace_pdf('doc-'+'a'*24,'synthetic book','version-one',pages)
        self.assertTrue(result['saved'])
        self.assertEqual(result['pages'],412)
        self.assertEqual(result['id'],'doc-'+'a'*24)
        matches=kb.search('正文412')['matches']
        self.assertTrue(any('p0412' in m['document_id'] for m in matches))
        self.assertIn('物理页 412',kb.read('doc-'+'a'*24+':p0412')['content'])

    def test_pdf_reimport_is_idempotent_and_shrinking_removes_stale_pages(self):
        kb=KnowledgeStore(self.root/'kb')
        self.assertTrue(callable(getattr(kb,'replace_pdf',None)))
        identifier='doc-'+'b'*24
        pages=[{'page':1,'markdown':'first'},{'page':2,'markdown':'second'}]
        kb.replace_pdf(identifier,'book','v1',pages)
        with closing(kb.connect()) as db,db:
            db.execute('UPDATE chunks SET vector=?,signature=? WHERE document_id=?',('[1,0]','s',identifier+':p0001'))
        result=kb.replace_pdf(identifier,'book','v1',pages)
        self.assertTrue(result['duplicate'])
        with closing(kb.connect()) as db:
            self.assertEqual(db.execute('SELECT vector FROM chunks WHERE document_id=?',(identifier+':p0001',)).fetchone()[0],'[1,0]')
        kb.replace_pdf(identifier,'book','v2',pages[:1])
        with self.assertRaises(ValueError):kb.read(identifier+':p0002')

    def test_pdf_group_delete_removes_children_but_keeps_other_knowledge(self):
        kb=KnowledgeStore(self.root/'kb');identifier='doc-'+'c'*24
        kb.replace_pdf(identifier,'book','v1',[{'page':1,'markdown':'one'}])
        other=kb.add('other','separate note')['id'];kb.delete(identifier)
        self.assertEqual([d['id'] for d in kb.list()],[other])

    def test_pdf_import_replaces_legacy_whole_book_without_duplicate_source(self):
        kb=KnowledgeStore(self.root/'kb');identifier='doc-'+'d'*24
        old=kb.add('old book','legacy text','document:'+identifier)['id']
        kb.replace_pdf(identifier,'book','v1',[{'page':1,'markdown':'new text'}])
        with self.assertRaises(ValueError):kb.read(old)
        self.assertEqual(len(kb.list()),2)

    def test_failed_page_write_rolls_back_the_whole_book(self):
        import sqlite3
        kb=KnowledgeStore(self.root/'kb');identifier='doc-'+'e'*24
        original=[{'page':1,'markdown':'original one'},{'page':2,'markdown':'original two'}]
        kb.replace_pdf(identifier,'book','v1',original)
        with closing(kb.connect()) as db,db:
            db.execute("CREATE TRIGGER reject_fixture BEFORE INSERT ON chunks "
                       "WHEN NEW.text LIKE '%FAIL_FIXTURE%' BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            kb.replace_pdf(identifier,'book','v2',[{'page':1,'markdown':'changed one'},{'page':2,'markdown':'FAIL_FIXTURE'}])
        self.assertIn('original one',kb.read(identifier+':p0001')['content'])
        self.assertIn('original two',kb.read(identifier+':p0002')['content'])


class FormulaVisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_tool_upload_prepare_import_read_and_reimport(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.tools import build_extra_tools
        from agent_core.context import TurnContext,bind_turn
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as tmp:
            ws=ProjectWorkspace(Path(tmp),'synthetic-user','synthetic-project','synthetic-thread')
            asset=ws.import_attachment('sample.pdf',make_pdf(2),add_knowledge=True)
            tools={tool.name:tool for tool in build_extra_tools(ws)['learning']}
            turn=TurnContext('synthetic-user','synthetic-thread','m1','请将上传的学习资料保存到知识库')
            from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
            from langchain_core.messages import AIMessage
            model=FakeMessagesListChatModel(responses=[AIMessage(content=json.dumps({
                'markdown':f'Synthetic page {page}; formula $x=y+1$','complete':True,'uncertain_regions':[]})) for page in (1,2)])
            def boundaries(payload):
                fs=payload['fragments']
                return {'headings':[], 'chunks':[{'start_id':fs[0]['id'],'end_id':fs[-1]['id'],
                        'title':'合成资料','heading_ids':[]}], 'carry_last':False}
            with bind_turn(turn),patch('agent_core.agents.load_model',return_value=model), \
                 patch('companion_harness.ai_chunking.model_planner',return_value=(boundaries,{'model':'fixture'})), \
                 patch('companion_harness.knowledge_ingestion.embedding_backend',return_value=(None,'')):
                first=await tools['knowledge_manage'].ainvoke({'action':'import','filename':asset['filename']})
                second=await tools['knowledge_manage'].ainvoke({'action':'import','filename':asset['filename']})
                image=await tools['document_formula_read'].ainvoke({'document_id':first['document_id'],'page':2})
            self.assertTrue(first['saved']);self.assertTrue(second['duplicate'])
            self.assertEqual(first['pages'],2);self.assertEqual(image['status'],'source_only')
            self.assertEqual(ws.documents.metadata(first['document_id'])['status'],'ready')
            self.assertIn('Synthetic page 2',ws.knowledge.read(first['document_id']+':p0002')['content'])

    async def test_vision_usage_goes_to_request_ledger_and_cache_adds_no_call(self):
        from companion_harness.formula_tools import read_formula
        from companion_harness.document_store import DocumentStore
        from agent_core.usage import UsageLedger,UsageCallback,CURRENT_USAGE
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
        from langchain_core.messages import AIMessage
        model=FakeMessagesListChatModel(responses=[AIMessage(content=json.dumps({
            'latex':'x=y+1','uncertain_symbols':[]}),usage_metadata={
            'input_tokens':20,'output_tokens':10,'total_tokens':30})],callbacks=[UsageCallback(model='fixture-vision')])
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as tmp:
            store=DocumentStore(Path(tmp));identifier=store.register('s.pdf',make_pdf(1))['document_id']
            ledger=UsageLedger();token=CURRENT_USAGE.set(ledger)
            try:
                await read_formula(store,identifier,1,method='vision',vision_model=model)
                await read_formula(store,identifier,1,method='vision',vision_model=model)
            finally:CURRENT_USAGE.reset(token)
            self.assertEqual(len(ledger.calls),1)
            call=next(iter(ledger.calls.values()))
            self.assertEqual(call['label'],'formula_vision');self.assertEqual(call['usage']['total_tokens'],30)
            self.assertEqual(call['status'],'completed')

    async def test_invalid_vision_output_still_counts_provider_tokens(self):
        from companion_harness.formula_tools import read_formula
        from companion_harness.document_store import DocumentStore
        from agent_core.usage import UsageLedger,UsageCallback,CURRENT_USAGE
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
        from langchain_core.messages import AIMessage
        model=FakeMessagesListChatModel(responses=[AIMessage(content='invalid JSON fixture',usage_metadata={
            'input_tokens':20,'output_tokens':10,'total_tokens':30})],callbacks=[UsageCallback(model='fixture-vision')])
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as tmp:
            store=DocumentStore(Path(tmp));identifier=store.register('s.pdf',make_pdf(1))['document_id']
            ledger=UsageLedger();token=CURRENT_USAGE.set(ledger)
            try:
                with self.assertRaisesRegex(ValueError,'视觉公式转写失败'):
                    await read_formula(store,identifier,1,method='vision',vision_model=model)
            finally:CURRENT_USAGE.reset(token)
            self.assertEqual(ledger.snapshot()['total_tokens'],30)
            self.assertEqual(ledger.snapshot()['calls'],1)
            self.assertEqual(list(store._folder(identifier).glob('formula-draft-*.json')),[])

    async def test_vision_transcription_stays_unverified_and_reuses_cache(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.formula_tools'))
        from companion_harness.formula_tools import read_formula
        from companion_harness.document_store import DocumentStore
        from langchain_core.messages import AIMessage
        class Vision:
            model_name='synthetic-vision'
            calls=0
            async def ainvoke(self,messages,**kwargs):
                self.calls+=1
                return AIMessage(content=json.dumps({'latex':'x=y+1','uncertain_symbols':['下标不清晰'],'notes':'fixture'}))
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as tmp:
            store=DocumentStore(Path(tmp));identifier=store.register('s.pdf',make_pdf(1))['document_id']
            model=Vision()
            first=await read_formula(store,identifier,1,bbox=[10,20,195,80],method='vision',vision_model=model)
            second=await read_formula(store,identifier,1,bbox=[10,20,195,80],method='vision',vision_model=model)
            self.assertEqual(first['status'],'vision_unverified')
            self.assertTrue(first['uncertain_symbols'])
            self.assertEqual(model.calls,1)
            self.assertTrue(second['cache_reused'])

    async def test_empty_vision_model_uses_deepseek_default_with_same_provider_key(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.formula_tools'))
        from companion_harness.formula_tools import read_formula
        from companion_harness.document_store import DocumentStore
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as tmp:
            store=DocumentStore(Path(tmp));identifier=store.register('s.pdf',make_pdf(1))['document_id']
            from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
            from langchain_core.messages import AIMessage
            model=FakeMessagesListChatModel(responses=[AIMessage(content=json.dumps({'latex':'x+y','uncertain_symbols':[]}))])
            with patch.dict('os.environ',{'VISION_MODEL':'','VISION_BASE_URL':'','VISION_API_KEY':'',
                    'OPENAI_BASE_URL':'https://api.deepseek.com','OPENAI_API_KEY':'fixture-key'},clear=False),\
                    patch('settings_store.load_settings_environment'),patch('agent_core.agents.load_model',return_value=model):
                result=await read_formula(store,identifier,1,method='vision')
            self.assertTrue(result['available'])
            self.assertEqual(result['status'],'vision_unverified')


if __name__=='__main__':unittest.main()
