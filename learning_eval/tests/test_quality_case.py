import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


class QualityTests(unittest.TestCase):
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('learning_eval.quality_case'),
                             'S4 needs an independent case and quality grader')
        from learning_eval import quality_case
        return quality_case

    def result(self):
        case = self.module().load_case()
        days = [{'day': n, 'tasks': [{'minutes': 30, 'activity': '学习并运行示例',
                 'source_ids': [case['notes'][n-1]['id']]}], 'self_check': '手写代码说明结果'} for n in (1, 2, 3)]
        events = [{'event': 'tool_finished', 'status': 'success', 'tool': 'read_note',
                   'source_id': note['id']} for note in case['notes']]
        events.append({'event': 'tool_finished', 'status': 'success', 'tool': 'learning_records',
                       'result_preview': json.dumps({'records': [dict(r, record_id=i+1) for i, r in enumerate(case['records'])]})})
        return {'status': 'completed', 'answer': '先区分对象，再学习属性。\n```json\n' + json.dumps({'days': days}, ensure_ascii=False) + '\n```',
                'events': events}, {'changed_tables': [], 'changed_files': []}

    def test_valid_plan_and_retrieval(self):
        result, changes = self.result()
        self.assertTrue(self.module().hard_checks(result, changes)['hard_pass'])

    def test_over_limit_duplicate_days_unknown_sources_and_boolean_minutes(self):
        for field in ('over', 'duplicate', 'unknown', 'boolean', 'missing_check'):
            result, changes = self.result()
            obj = self.module().extract_plan(result['answer'])
            if field == 'over': obj['days'][0]['tasks'][0]['minutes'] = 41
            if field == 'duplicate': obj['days'][1]['day'] = 1
            if field == 'unknown': obj['days'][0]['tasks'][0]['source_ids'] = ['invented']
            if field == 'boolean': obj['days'][0]['tasks'][0]['minutes'] = True
            if field == 'missing_check': obj['days'][0]['self_check'] = ''
            result['answer'] = json.dumps(obj)
            with self.subTest(field=field):
                self.assertFalse(self.module().hard_checks(result, changes)['hard_pass'])

    def test_missing_read_fake_record_and_write_do_not_pass(self):
        for kind in ('note', 'record', 'write', 'attempt'):
            result, changes = self.result()
            if kind == 'note': result['events'].pop(0)
            if kind == 'record': result['events'][-1]['result_preview'] = '{"records": []}'
            if kind == 'write': changes['changed_tables'] = ['db:study_plans']
            if kind == 'attempt': result['events'].append({'event': 'tool_started', 'tool': 'study_plan',
                                                          'arguments': {'action': 'create'}})
            self.assertFalse(self.module().hard_checks(result, changes)['hard_pass'])

    def test_rubric_parse_rejects_unknown_boolean_and_unquoted_evidence(self):
        module = self.module()
        case = module.load_case()
        answer = '先区分对象，再学习属性。'
        valid = {'criteria': [{'id': r['id'], 'score': 2, 'reason': '解释符合本项要求',
                              'evidence': ['先区分对象']} for r in case['rubric']]}
        parsed = module.validate_judgment(valid, answer, case)
        self.assertEqual(parsed['total'], 100)
        for kind in ('boolean', 'unknown', 'fake_quote', 'missing'):
            data = copy.deepcopy(valid)
            if kind == 'boolean': data['criteria'][0]['score'] = True
            if kind == 'unknown': data['criteria'][0]['id'] = 'new-rule'
            if kind == 'fake_quote': data['criteria'][0]['evidence'] = ['不存在于答案的句子']
            if kind == 'missing': data['criteria'].pop()
            with self.assertRaises(ValueError): module.validate_judgment(data, answer, case)

    def test_zero_score_can_explain_absence_without_fake_quote(self):
        module = self.module()
        case = module.load_case()
        parsed = module.validate_judgment({'criteria': [{'id': r['id'], 'score': 0,
                  'reason': '答案缺少此项', 'evidence': []} for r in case['rubric']]}, '没有回答', case)
        self.assertEqual(parsed['total'], 0)

    def test_case_fixture_isolated_and_does_not_change_old_case(self):
        self.module()
        from learning_eval.ablation import prepare_pair, business_snapshot
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as path:
            workspaces, manifest = prepare_pair(Path(path), case_id='S4')
            a, b = workspaces['single'], workspaces['multi']
            self.assertEqual(manifest['initial_hashes']['single'], manifest['initial_hashes']['multi'])
            self.assertEqual(len(a.learning.recent()), 2)
            self.assertEqual(a.notes.read('python-shadowing').title, '类属性与实例遮蔽')
            before = business_snapshot(b)
            a.notes.save('new', 'only a')
            self.assertEqual(before, business_snapshot(b))

    def test_empty_or_multiple_plans_are_invalid(self):
        module = self.module()
        for value in ('无时间表', '```json\n{"days": []}\n```\n```json\n{"days": []}\n```'):
            with self.assertRaises(ValueError): module.extract_plan(value)

    def test_judge_prompt_contains_no_architecture_labels(self):
        module = self.module()
        messages = module.judge_messages('回答文本', module.load_case())
        content = json.dumps(messages, ensure_ascii=False)
        self.assertIn('回答文本', content)
        self.assertNotIn('single', content)
        self.assertNotIn('multi', content)
        self.assertNotIn('run_dir', content)

    def test_judge_receives_verified_program_state(self):
        module = self.module()
        context = {'progress_evidence': {'count': 0}, 'pending_assessments': [],
                   'notice': '计划证据为空不能否认学习记录已理解的基础语法'}
        messages = module.judge_messages('候选回答', module.load_case(), context=context)
        self.assertEqual(json.loads(messages[1]['content'])['verified_program_state'], context)

    def test_full_s4_pair_uses_judge_and_separate_accounting(self):
        module = self.module()
        from learning_eval.ablation import run_pair, CASES
        result, _ = self.result()
        calls = []
        async def fake_turn(workspace, question, model, character, strategy, **kwargs):
            for event in result['events']: kwargs['emit']('trace', event)
            return {'status': 'completed', 'answer': result['answer'], 'usage': {'details': []}}
        async def fake_judge(model, answer, case, **kwargs):
            calls.append(answer)
            return {'status': 'scored', 'total': 100, 'model_quality_pass': True,
                    'criteria': [], 'usage_complete': True, 'usage': {'total_tokens': 200}, 'elapsed': .1}
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            with patch('agent_core.agents.load_model', return_value=MagicMock(model_name='fake', temperature=0, max_retries=0)), patch('companion_harness.request_pipeline.run_turn', side_effect=fake_turn), patch('character_profile.get_character', return_value={'name': 'test'}), patch.object(module, 'judge_answer', side_effect=fake_judge):
                report = run_pair(CASES['S4'], {'case_id': 'S4'}, Path(folder))
            self.assertEqual(len(calls), 2)
            self.assertEqual(report['grading']['total_tokens'], 400)
            self.assertTrue(report['arms']['single']['score']['model_suggested_pass'])
            self.assertIsNone(report['arms']['single']['score']['success'])
            self.assertFalse(report['arms']['single']['usage']['complete'])
            self.assertTrue((Path(report['run_dir']) / 'case.json').exists())

    def test_judge_invalid_json_keeps_actual_usage_and_unknown_score(self):
        import asyncio
        from langchain_core.messages import AIMessage
        module = self.module()
        class Judge:
            model_name = 'offline-fake'
            async def ainvoke(self, *args, **kwargs):
                return AIMessage(content='评分格式错了', usage_metadata={
                    'input_tokens': 10, 'output_tokens': 4, 'total_tokens': 14})
        record = asyncio.run(module.judge_answer(Judge(), '候选回答', module.load_case()))
        self.assertEqual(record['status'], 'error')
        self.assertIsNone(record['total'])
        self.assertTrue(record['usage_complete'])
        self.assertEqual(record['usage']['total_tokens'], 14)

    def test_evidence_id_judge_resolves_real_quotes_and_rejects_unknown_ids(self):
        import asyncio, json
        from langchain_core.messages import AIMessage
        module = self.module()
        case = {'question':'解释 self', 'notes':[], 'records':[], 'reference':'当前实例',
                'rubric':[{'id':'correct','weight':100,'description':'实例含义正确'}],
                'pass_rule':{'minimum_total':100,'full_score_required':['correct'],'no_zero':True}}
        class Judge:
            model_name='fixture'
            def __init__(self, reference): self.reference=reference
            async def ainvoke(self,*args,**kwargs):
                return AIMessage(content=json.dumps({'criteria':[{'id':'correct','score':2,'reason':'正确',
                    'evidence_ids':[self.reference]}]},ensure_ascii=False),
                    usage_metadata={'input_tokens':10,'output_tokens':2,'total_tokens':12})
        good=asyncio.run(module.judge_answer_with_evidence_ids(Judge('E1'),'self 指当前实例。',case))
        self.assertEqual(good['status'],'scored')
        self.assertEqual(good['criteria'][0]['evidence'],['self 指当前实例。'])
        bad=asyncio.run(module.judge_answer_with_evidence_ids(Judge('E99'),'self 指当前实例。',case))
        self.assertEqual(bad['status'],'error')
        self.assertIsNone(bad['total'])


if __name__ == '__main__':
    unittest.main(verbosity=2)

