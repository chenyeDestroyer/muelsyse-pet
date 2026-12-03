"""页面视觉转写：仅合成数据与模拟模型，不读取用户资料、不访问网络。"""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage


class VisionConfigTests(unittest.TestCase):
    def resolver(self):
        self.assertIsNotNone(importlib.util.find_spec('vision_config'),'缺少统一的视觉默认配置')
        from vision_config import resolve_vision_config
        return resolve_vision_config

    def test_empty_vision_model_defaults_to_official_deepseek(self):
        resolve=self.resolver()
        cfg=resolve({'OPENAI_BASE_URL':'https://api.deepseek.com','OPENAI_API_KEY':'fixture-main',
                     'OPENAI_MODEL':'some-text-model','VISION_MODEL':''})
        self.assertEqual(cfg['model'],'deepseek-flash')
        self.assertEqual(cfg['base_url'],'https://api.deepseek.com')
        self.assertEqual(cfg['api_key'],'fixture-main')

    def test_explicit_provider_overrides_default(self):
        cfg=self.resolver()({'VISION_MODEL':'fixture-vision','VISION_BASE_URL':'https://vision.example/v1',
                             'VISION_API_KEY':'fixture-custom','OPENAI_API_KEY':'fixture-main'})
        self.assertEqual((cfg['model'],cfg['base_url'],cfg['api_key']),
                         ('fixture-vision','https://vision.example/v1','fixture-custom'))

    def test_other_provider_main_key_is_not_sent_to_default_deepseek(self):
        with self.assertRaisesRegex(ValueError,'密钥'):
            self.resolver()({'OPENAI_BASE_URL':'https://other.example/v1','OPENAI_API_KEY':'other-key'})

    def test_custom_base_does_not_inherit_different_provider_key(self):
        with self.assertRaisesRegex(ValueError,'密钥'):
            self.resolver()({'VISION_MODEL':'custom','VISION_BASE_URL':'https://vision.example/v1',
                             'OPENAI_BASE_URL':'https://api.deepseek.com','OPENAI_API_KEY':'main-key'})


class PDFTranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.pdf_transcription'),
                             '缺少把整页文字和LaTeX写回正文的管线')
        from companion_harness import pdf_transcription
        return pdf_transcription

    def model(self,outputs):
        class Model:
            model_name='fixture-vision'
            calls=0
            payloads=[]
            def invoke(self,messages,**kwargs):
                self.payloads.append(messages)
                response=outputs[self.calls];self.calls+=1
                if isinstance(response,Exception):raise response
                return response
        return Model()

    def reply(self,text='下列公式为 $X+Y$。\n\n$$\\sigma_2^2(1-\\rho^2)$$',**extra):
        return AIMessage(content=json.dumps({'markdown':text,'complete':True,'uncertain_regions':[]},
            ensure_ascii=False),usage_metadata={'input_tokens':20,'output_tokens':10,'total_tokens':30},**extra)

    def page(self,number=1):
        from PIL import Image
        from io import BytesIO
        image=BytesIO();Image.new('RGB',(200,100),'white').save(image,format='PNG')
        return {'page':number,'markdown':'下列公式 �+�','image_bytes':image.getvalue(),
            'blocks':[{'id':f'p{number:04d}-b0001','label':'formula','text':'�+�',
                       'native_text':'�+�','latex':'bad-draft','bbox':[0,0,10,10]}],
            'warnings':[]}

    def test_page_text_and_latex_are_written_back_and_json_roundtrips(self):
        module=self.module();model=self.model([self.reply()]);parsed={'pages':[self.page()]}
        module.transcribe_document(b'fixture-source',parsed,self.root,model=model,all_pages=True)
        page=parsed['pages'][0]
        self.assertIn('下列公式为 $X+Y$',page['markdown'])
        self.assertIn('\\sigma_2^2',page['markdown'])
        self.assertNotIn('�',json.dumps(parsed,ensure_ascii=False,default=str))
        self.assertEqual(json.loads(json.dumps(page['markdown'])),page['markdown'])
        self.assertEqual(page['transcription']['status'],'vision_unverified')
        self.assertFalse(page['transcription']['verified'])
        self.assertEqual(model.payloads[0][1].content[1]['type'],'image_url')

    def test_cache_reuses_successful_page_without_second_model_call(self):
        module=self.module();model=self.model([self.reply()])
        for _ in range(2):
            parsed={'pages':[self.page()]}
            module.transcribe_document(b'fixture-source',parsed,self.root,model=model,all_pages=True)
        self.assertEqual(model.calls,1)
        self.assertTrue(parsed['pages'][0]['transcription']['cache_reused'])

    def test_invalid_or_truncated_output_is_not_published_or_cached(self):
        module=self.module()
        for index,reply in enumerate([self.reply('坏字 �'),self.reply('未配对 $x+y'),
            self.reply(response_metadata={'finish_reason':'length'}),AIMessage(content='not-json')]):
            parsed={'pages':[self.page()]};model=self.model([reply])
            with self.subTest(index=index),self.assertRaises(ValueError):
                module.transcribe_document(b'fixture-source',parsed,self.root/str(index),model=model,all_pages=True)
            self.assertIn('�',parsed['pages'][0]['markdown'])
            self.assertEqual(list((self.root/str(index)).glob('page-*.json')),[])

    def test_failed_page_retry_keeps_first_successful_page_cached(self):
        module=self.module();model=self.model([self.reply(),ValueError('fixture timeout'),self.reply('第二页 $a=b$')])
        with self.assertRaises(ValueError):
            module.transcribe_document(b'fixture-source',{'pages':[self.page(1),self.page(2)]},self.root,
                                       model=model,all_pages=True)
        parsed={'pages':[self.page(1),self.page(2)]}
        module.transcribe_document(b'fixture-source',parsed,self.root,model=model,all_pages=True)
        self.assertEqual(model.calls,3)
        self.assertTrue(parsed['pages'][0]['transcription']['cache_reused'])

    def test_valid_text_page_is_not_sent_to_model_in_auto_mode(self):
        module=self.module();model=self.model([])
        parsed={'pages':[{'page':1,'markdown':'普通中文段落。','blocks':[],'warnings':[]}]}
        module.transcribe_document(b'fixture-source',parsed,self.root,model=model)
        self.assertEqual(model.calls,0)

    def test_inline_math_is_transcribed_even_when_layout_did_not_label_formula(self):
        module=self.module();model=self.model([self.reply('下列 $X+Y$ 是一个表达式。')])
        page=self.page();page.update(markdown='下列 X+Y 是一个表达式。',blocks=[])
        module.transcribe_document(b'fixture-source',{'pages':[page]},self.root,model=model)
        self.assertEqual(model.calls,1)
        self.assertIn('$X+Y$',page['markdown'])

    def test_cancelled_run_does_not_start_another_page(self):
        module=self.module();model=self.model([self.reply()])
        def check():
            if model.calls:raise InterruptedError('fixture cancel')
        with self.assertRaises(InterruptedError):
            module.transcribe_document(b'fixture-source',{'pages':[self.page(1),self.page(2)]},self.root,
                                       model=model,all_pages=True,check=check)
        self.assertEqual(model.calls,1)

    def test_failed_validation_still_accounts_for_model_usage(self):
        module=self.module()
        from agent_core.usage import UsageLedger,UsageCallback,CURRENT_USAGE
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
        model=FakeMessagesListChatModel(responses=[self.reply('坏字 �')],callbacks=[UsageCallback(model='fixture')])
        ledger=UsageLedger();token=CURRENT_USAGE.set(ledger)
        try:
            with self.assertRaises(ValueError):
                module.transcribe_document(b'fixture-source',{'pages':[self.page()]},self.root,model=model,all_pages=True)
        finally:CURRENT_USAGE.reset(token)
        self.assertEqual(ledger.snapshot()['total_tokens'],30)
        self.assertEqual(ledger.snapshot()['calls'],1)

    def test_known_garbled_page_is_rejected_before_knowledge_write(self):
        from companion_harness.knowledge import KnowledgeStore
        store=KnowledgeStore(self.root/'kb');identifier='doc-'+'a'*24
        store.replace_pdf(identifier,'fixture','old',[{'page':1,'markdown':'旧正文正常'}])
        with self.assertRaisesRegex(ValueError,'乱码'):
            store.replace_pdf(identifier,'fixture','new',[{'page':1,'markdown':'坏公式 �+�'}])
        self.assertIn('旧正文正常',store.read(identifier+':p0001')['content'])

    def test_store_publishes_the_same_vision_body_in_json_sections_and_markdown(self):
        from copy import deepcopy
        from companion_harness.document_store import DocumentStore
        from learning_eval.tests.test_long_pdf import make_pdf
        module=self.module();real_transcribe=module.transcribe_document
        store=DocumentStore(self.root/'store');identifier=store.register('fixture.pdf',make_pdf(1))['document_id']
        model=self.model([self.reply()])
        parsed={'pages':[self.page()],'outline':[],'warnings':[],'parser':{'version':'fixture'}}
        def transcribe(raw,result,cache_root,**kwargs):
            return real_transcribe(raw,result,cache_root,model=model,**kwargs)
        profile={'version':'fixture-vision','model':'fixture','base_url':'provided-model'}
        with patch('companion_harness.pdf_parser.parse_pdf',side_effect=lambda *a,**k:deepcopy(parsed)),\
             patch('companion_harness.pdf_parser.parser_profile',return_value={'version':'fixture'}),\
             patch('companion_harness.pdf_transcription.transcription_profile',return_value=profile),\
             patch('companion_harness.pdf_transcription.transcribe_document',side_effect=transcribe):
            first=store.prepare(identifier)
            second=store.prepare(identifier)
        manifest=store.manifest(identifier);body=manifest['pages'][0]['markdown']
        self.assertIn('$X+Y$',body)
        self.assertEqual(manifest['sections'][0]['markdown'],body)
        self.assertIn(body,(store._folder(identifier)/'document.md').read_text(encoding='utf-8'))
        self.assertNotIn('�',json.dumps(manifest,ensure_ascii=False))
        self.assertEqual(first['version'],second['version'])
        self.assertEqual(model.calls,1)

    def test_store_keeps_previous_published_body_if_vision_call_fails(self):
        from companion_harness.document_store import DocumentStore,save_json
        from learning_eval.tests.test_long_pdf import make_pdf
        store=DocumentStore(self.root/'store');identifier=store.register('fixture.pdf',make_pdf(1))['document_id']
        folder=store._folder(identifier)
        previous={'document_id':identifier,'version':'old','pages':[{'page':1,'markdown':'旧正文'}]}
        save_json(folder/'document.json',previous);(folder/'document.md').write_text('旧正文',encoding='utf-8')
        parsed={'pages':[self.page()],'outline':[],'warnings':[],'parser':{'version':'fixture'}}
        with patch('companion_harness.pdf_parser.parse_pdf',return_value=parsed),\
             patch('companion_harness.pdf_transcription.transcribe_document',side_effect=ValueError('fixture failure')):
            with self.assertRaises(ValueError):store.prepare(identifier)
        self.assertEqual(store.manifest(identifier),previous)
        self.assertEqual((folder/'document.md').read_text(encoding='utf-8'),'旧正文')

    def test_forced_cache_rebuild_does_not_change_content_version(self):
        from copy import deepcopy
        from companion_harness.document_store import DocumentStore
        from learning_eval.tests.test_long_pdf import make_pdf
        module=self.module();real_transcribe=module.transcribe_document
        store=DocumentStore(self.root/'store');identifier=store.register('fixture.pdf',make_pdf(1))['document_id']
        model=self.model([self.reply()]);calls=[]
        def parse(*args,**kwargs):
            calls.append(True)
            return {'pages':[self.page()],'outline':[],'warnings':[],'parser':{'version':'fixture'},
                    'elapsed_seconds':len(calls)*.5}
        def transcribe(raw,result,cache_root,**kwargs):
            return real_transcribe(raw,result,cache_root,model=model,**kwargs)
        with patch('companion_harness.pdf_parser.parse_pdf',side_effect=parse),\
             patch('companion_harness.pdf_parser.parser_profile',return_value={'version':'fixture'}),\
             patch('companion_harness.pdf_transcription.transcription_profile',return_value={'version':'fixture'}),\
             patch('companion_harness.pdf_transcription.transcribe_document',side_effect=transcribe):
            first=store.prepare(identifier)
            second=store.prepare(identifier,force=True)
        self.assertEqual(first['version'],second['version'])
        self.assertEqual(model.calls,1)


if __name__=='__main__':unittest.main()
