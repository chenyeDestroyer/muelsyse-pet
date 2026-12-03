"""合成资料的 AI 分块契约测试，无真实服务请求。"""
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys


class Planner:
    def __init__(self, fail_on=0):
        self.calls = []; self.fail_on = fail_on

    def __call__(self, payload):
        self.calls.append(payload)
        if len(self.calls) == self.fail_on:
            raise RuntimeError('模拟中断')
        fs = payload['fragments']
        return {'headings': [], 'chunks': [dict(start_id=f['id'], end_id=f['id'],
                title='片段', heading_ids=[]) for f in fs], 'carry_last': not payload['final']}


class AIChunkTests(unittest.TestCase):
    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('companion_harness.ai_chunking'), 'AI分块模块尚未实现')
        return importlib.import_module('companion_harness.ai_chunking')

    def test_fragments_cover_source_and_protect_table_formula(self):
        api = self.api()
        formula = '$$x=' + 'a+' * 100 + 'b$$'
        table = '|名称|数值|\n|---|---|\n|甲|$x$|\n|乙|2|'
        text = '# 标题\n\n正文。\n\n' + formula + '\n\n' + table + '\n\n结尾。'
        fs = api.make_fragments([{'page': 1, 'markdown': text}], target=60)
        self.assertEqual(''.join(f['text'] for f in fs), text)
        self.assertTrue(any(formula in f['text'] for f in fs))
        self.assertTrue(any(table in f['text'] for f in fs))
        for f in fs:
            self.assertEqual(text[f['start']:f['end']], f['text'])

    def test_cross_page_chunk_uses_program_sources(self):
        api = self.api()
        pages = [{'page':1,'markdown':'条件：独立。'}, {'page':2,'markdown':'结论：$$a=b$$'}]
        def model(p):
            return {'headings':[], 'chunks':[{'start_id':p['fragments'][0]['id'],
                    'end_id':p['fragments'][-1]['id'],'title':'条件与结论','heading_ids':[]}], 'carry_last':False}
        with TemporaryDirectory() as tmp:
            result = api.plan_chunks(pages, Path(tmp), planner=model, profile={'model':'fake'})
        c = result['chunks'][0]
        self.assertEqual([s['page'] for s in c['source_spans']], [1,2])
        self.assertEqual(c['text'], '条件：独立。\n\n结论：$$a=b$$')

    def test_invalid_coverage_or_fabricated_heading_rejected(self):
        api = self.api()
        fs = api.make_fragments([{'page':1,'markdown':'第一段。\n\n第二段。'}])
        for bad in [
            {'headings':[], 'chunks':[dict(start_id=fs[-1]['id'],end_id=fs[-1]['id'],title='漏',heading_ids=[])], 'carry_last':False},
            {'headings':[dict(id=fs[0]['id'],title='伪造章节',level=1)],
             'chunks':[dict(start_id=fs[0]['id'],end_id=fs[-1]['id'],title='块',heading_ids=[fs[0]['id']])], 'carry_last':False},
        ]:
            with self.assertRaises(ValueError): api.validate_plan(bad, fs, {}, 4000)

    def test_resume_reuses_batches_and_no_duplicate_coverage(self):
        api = self.api()
        pages = [{'page':i,'markdown':f'第{i}页正文。\n\n接续段落。'} for i in range(1,7)]
        config = api.ChunkConfig(max_pages=2, max_chars=3000, max_input_tokens=6000)
        with TemporaryDirectory() as tmp:
            first = Planner(fail_on=2)
            with self.assertRaises(RuntimeError):
                api.plan_chunks(pages,Path(tmp),planner=first,profile={'model':'fake'},config=config)
            second=Planner()
            result=api.plan_chunks(pages,Path(tmp),planner=second,profile={'model':'fake'},config=config)
            third=Planner()
            replay=api.plan_chunks(pages,Path(tmp),planner=third,profile={'model':'fake'},config=config)
            self.assertEqual(third.calls, [])
            self.assertEqual(result['chunks'],replay['chunks'])
            actual=[i for c in result['chunks'] for i in c['fragment_ids']]
            self.assertEqual(actual,[f['id'] for f in api.make_fragments(pages)])
            self.assertTrue(result['batches'][0]['cache_reused'])
            for batch in result['batches']:
                self.assertLessEqual(batch['page_count'],2)
                self.assertLessEqual(batch['chars'],3000)
                self.assertLessEqual(batch['estimated_input_tokens'],6000)

    def test_heading_has_source_and_persists_between_batches(self):
        api=self.api()
        pages=[{'page':1,'markdown':'# 原文标题\n\n解释。'},{'page':2,'markdown':'接着解释。'}]
        def model(p):
            heading = next((f for f in p['fragments'] if '# 原文标题' in f['text']),None)
            ids=[heading['id']] if heading else [h['id'] for h in p['heading_state']]
            return {'headings':[dict(id=heading['id'],title='原文标题',level=1)] if heading else [],
                    'chunks':[dict(start_id=p['fragments'][0]['id'],end_id=p['fragments'][-1]['id'],title='概括',heading_ids=ids)],'carry_last':False}
        with TemporaryDirectory() as tmp:
            result=api.plan_chunks(pages,Path(tmp),planner=model,profile={'model':'fake'},config=api.ChunkConfig(max_pages=1))
        self.assertEqual(result['chunks'][-1]['heading_path'],'原文标题')
        self.assertEqual(result['chunks'][-1]['heading_sources'][0]['page'],1)

    def test_single_oversize_formula_fails_explicitly(self):
        api=self.api()
        with TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError,'预算|过长'):
            api.plan_chunks([{'page':1,'markdown':'$$'+'x+'*4000+'x$$'}],Path(tmp),planner=Planner(),profile={'model':'fake'},config=api.ChunkConfig(max_chars=1000))

    def test_source_heading_hints_restore_ancestors(self):
        api=self.api()
        pages=[{'page':1,'markdown':'## 2 方法\n\n## 2.1 数据\n\n样本说明。',
                'heading_hints':[{'title':'2 方法','level':1},{'title':'2.1 数据','level':2}]}]
        def model(p):
            fs=p['fragments'];hs=[f for f in fs if f.get('heading_hint')]
            return {'headings':[{'id':f['id'],'title':f['text'].strip(),'level':2} for f in hs],
                    'chunks':[{'start_id':fs[0]['id'],'end_id':fs[-1]['id'],'title':'数据','heading_ids':[hs[-1]['id']]}], 'carry_last':False}
        with TemporaryDirectory() as tmp:
            plan=api.plan_chunks(pages,Path(tmp),planner=model)
        self.assertEqual(plan['chunks'][0]['heading_path'],'2 方法 / 2.1 数据')

    def test_heading_whitespace_is_normalized_but_source_text_is_preserved(self):
        api=self.api();fs=api.make_fragments([{'page':1,'markdown':'### 2.1 数据 来源\n\n正文'}])
        value={'headings':[{'id':fs[0]['id'],'title':'2.1\u3000数据来源','level':2}],
               'chunks':[{'start_id':fs[0]['id'],'end_id':fs[-1]['id'],'title':'数据','heading_ids':[fs[0]['id']]}], 'carry_last':False}
        groups,_=api.validate_plan(value,fs,{},4000)
        self.assertEqual(groups[0]['heading_sources'][0]['title'],'2.1 数据 来源')

    def test_process_exit_keeps_completed_batch_cache(self):
        api=self.api()
        code='''import os,sys
from pathlib import Path
from companion_harness.ai_chunking import plan_chunks,ChunkConfig
from learning_eval.tests.test_ai_chunking import Planner
class Crash(Planner):
 def __call__(self,p):
  if self.calls:os._exit(23)
  return super().__call__(p)
pages=[{'page':i,'markdown':f'页{i}正文。\\n\\n接续。'} for i in range(1,7)]
plan_chunks(pages,Path(sys.argv[1]),planner=Crash(),profile={'model':'crash'},config=ChunkConfig(max_pages=2))
'''
        with TemporaryDirectory() as tmp:
            child=subprocess.run([sys.executable,'-c',code,tmp],capture_output=True,timeout=20,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(child.returncode,23,child.stderr)
            pages=[{'page':i,'markdown':f'页{i}正文。\n\n接续。'} for i in range(1,7)]
            result=api.plan_chunks(pages,Path(tmp),planner=Planner(),profile={'model':'crash'},config=api.ChunkConfig(max_pages=2))
            self.assertTrue(result['batches'][0]['cache_reused'])

    def test_different_source_sections_do_not_get_one_false_heading(self):
        api=self.api()
        pages=[{'page':1,'markdown':'## 1 方法\n\n方法正文。\n\n## 2 结果\n\n结果正文。',
                'heading_hints':[{'title':'1 方法','level':1},{'title':'2 结果','level':1}]}]
        def model(p):
            f=p['fragments'];return {'headings':[],'chunks':[{'start_id':f[0]['id'],'end_id':f[-1]['id'],
                'title':'方法和结果','heading_ids':[]}],'carry_last':False}
        with TemporaryDirectory() as tmp:plan=api.plan_chunks(pages,Path(tmp),planner=model)
        self.assertEqual(len(plan['chunks']),2)
        self.assertEqual([c['heading_path'] for c in plan['chunks']],['1 方法','2 结果'])


if __name__ == '__main__': unittest.main()
