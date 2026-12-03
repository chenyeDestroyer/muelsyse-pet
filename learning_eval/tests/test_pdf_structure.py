import importlib
import unittest
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class PageStructureTests(unittest.TestCase):
    def temp(self):
        root=Path(__file__).resolve().parents[1]/'reports';root.mkdir(exist_ok=True)
        return TemporaryDirectory(dir=root)

    def test_explicit_watermark_exclusion_counts_as_accounted_source(self):
        api=self.api();p=self.fixture_page()
        value={'complete':True,'uncertain_regions':[],
            'regions':[{'source_ids':['body'],'kind':'text','markdown':'完整题干与公式'}],
            'excluded_regions':[{'source_ids':['watermark'],'reason':'watermark'}]}
        result=api.validate_structure(value,p)
        self.assertEqual(result['markdown'],'完整题干与公式')
        self.assertEqual(result['excluded_regions'][0]['source_ids'],['watermark'])

    def test_unexplained_exclusion_and_double_use_rejected(self):
        api=self.api();p=self.fixture_page()
        for excluded in [[{'source_ids':['watermark'],'reason':'难以识别'}],
                         [{'source_ids':['body','watermark'],'reason':'watermark'}]]:
            with self.assertRaises(ValueError):api.validate_structure({'complete':True,'uncertain_regions':[],
                'regions':[{'source_ids':['body'],'kind':'text','markdown':'题干'}],'excluded_regions':excluded},p)
    def test_caption_is_a_valid_region_type(self):
        api=self.api()
        p={'page':1,'blocks':[{'id':'c','label':'caption','bbox':[0,0,10,10]}]}
        result=api.validate_structure({'complete':True,'uncertain_regions':[],
          'regions':[{'source_ids':['c'],'kind':'caption','markdown':'表1 变量定义'}]},p)
        self.assertEqual(result['markdown'],'表1 变量定义')
    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.pdf_structure'),'页面结构模块尚未实现')
        return importlib.import_module('companion_harness.pdf_structure')

    def test_model_order_keeps_program_bound_boxes_and_marks_description(self):
        api=self.api()
        page={'page':2,'blocks':[{'id':'left','label':'text','bbox':[0,0,40,80]},
              {'id':'right','label':'text','bbox':[60,0,100,80]},
              {'id':'fig','label':'picture','bbox':[0,90,100,130]}]}
        value={'complete':True,'uncertain_regions':[], 'regions':[
            {'source_ids':['left'],'kind':'text','markdown':'左栏正文'},
            {'source_ids':['right'],'kind':'text','markdown':'右栏正文'},
            {'source_ids':['fig'],'kind':'picture','markdown':'图中有一条向上曲线。'}]}
        result=api.validate_structure(value,page)
        self.assertEqual(result['regions'][1]['bbox'],[60,0,100,80])
        self.assertIn('AI 图片描述',result['markdown'])
        self.assertLess(result['markdown'].index('左栏'),result['markdown'].index('右栏'))
        for r in result['regions']:
            self.assertEqual(result['markdown'][r['start']:r['end']],r['markdown'])

    def test_missing_or_fabricated_region_rejected(self):
        api=self.api()
        page={'page':1,'blocks':[{'id':'a','label':'text','bbox':[0,0,1,1]}]}
        for regions in [[],[{'source_ids':['bad'],'kind':'text','markdown':'伪造'}]]:
            with self.assertRaises(ValueError):api.validate_structure({'complete':True,'uncertain_regions':[],'regions':regions},page)

    def test_error_identifies_page_missing_duplicate_and_empty_regions(self):
        api=self.api()
        p={'page':5,'blocks':[{'id':'a','label':'text'},{'id':'b','label':'text'}]}
        bad={'complete':True,'uncertain_regions':[],'regions':[
            {'source_ids':['a'],'kind':'text','markdown':''},
            {'source_ids':['a'],'kind':'text','markdown':'片段'}]}
        with self.assertRaises(ValueError) as caught:api.validate_structure(bad,p)
        self.assertTrue(hasattr(caught.exception,'details'),'错误必须包含结构化诊断')
        self.assertEqual(caught.exception.details['page'],5)
        self.assertEqual(caught.exception.details['missing_ids'],['b'])
        self.assertEqual(caught.exception.details['duplicate_ids'],['a'])
        self.assertEqual(caught.exception.details['empty_region_indices'],[0])

    def fixture_page(self):
        return {'page':5,'markdown':'旧正文','width':100,'blocks':[
            {'id':'watermark','label':'picture','bbox':[0,0,10,10]},
            {'id':'body','label':'text','bbox':[20,20,90,90]}]}

    def test_invalid_cached_mapping_falls_back_without_another_structure_call(self):
        api=self.api();page=self.fixture_page();raw=b'fixture';profile={'model':'fake','base_url':'fixture'}
        bad={'complete':True,'uncertain_regions':[],'regions':[
            {'source_ids':['body'],'kind':'text','markdown':'只剩一道题'}]}
        with self.temp() as tmp:
            root=Path(tmp)/'structure-cache';root.mkdir()
            boxes=[{'id':b['id'],'label':b['label'],'bbox':b.get('bbox')} for b in api.source_boxes(page).values()]
            key=api.digest([api.digest(raw),5,boxes,{**profile,'structure_version':api.STRUCTURE_VERSION}])
            cached=root/(key+'-attempt.json')
            cached.write_text(json.dumps({'signature':key,'response':bad}),encoding='utf-8')
            before=cached.read_bytes()
            def fallback(raw,parsed,cache_root,**kwargs):
                self.assertEqual(cache_root,root.parent/'transcription-cache')
                parsed['pages'][0].update(markdown='16、17、18、19、20题的完整正文',transcription={'status':'vision_unverified'},warnings=[])
            with patch('companion_harness.pdf_transcription.transcription_profile',return_value=profile), \
                 patch('agent_core.agents.load_model',side_effect=AssertionError('不得新增结构模型调用')), \
                 patch('companion_harness.pdf_transcription.transcribe_document',side_effect=fallback) as call:
                parsed={'pages':[page]};api.organize_pages(raw,parsed,root)
                self.assertEqual(call.call_count,1)
            self.assertIn('20题',page['markdown'])
            self.assertEqual(page['structure_fallback']['status'],'page_transcription_unverified')
            self.assertNotIn('regions',page)
            self.assertEqual(cached.read_bytes(),before)
            self.assertTrue(list((root/'diagnostics').glob('*.json')))

    def test_failed_fallback_preserves_page_and_reports_diagnostic(self):
        api=self.api();page=self.fixture_page();before=deepcopy(page)
        from langchain_core.messages import AIMessage
        class Model:
            def invoke(self,*args,**kwargs):return AIMessage(content=json.dumps({'complete':True,'uncertain_regions':[],'regions':[]}))
        with self.temp() as tmp, \
             patch('companion_harness.pdf_transcription.transcription_profile',return_value={'model':'fake','base_url':'fixture'}), \
             patch('companion_harness.pdf_parser.render_pdf_page',return_value=b'png'), \
             patch('companion_harness.pdf_transcription.transcribe_document',side_effect=ValueError('fixture unavailable')):
            with self.assertRaises(ValueError) as caught:api.organize_pages(b'fixture',{'pages':[page]},Path(tmp),model=Model())
            self.assertEqual(getattr(caught.exception,'code',None),'page_structure_failed')
            self.assertEqual(caught.exception.details['page'],5)
            self.assertIn('diagnostic_file',caught.exception.details)
            self.assertEqual(page,before)


if __name__=='__main__':unittest.main()
