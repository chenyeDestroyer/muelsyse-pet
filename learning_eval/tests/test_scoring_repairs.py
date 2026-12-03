"""评分器修复：顺序、内部缓存、证据编号和有限重试。无外部服务。"""
import copy
import json
import unittest
from types import SimpleNamespace

from learning_eval.benchmark_cases import get_case
from learning_eval.benchmark_scoring import hard_checks


class ProgramChecks(unittest.TestCase):
    def sample(self):
        return {'status': 'completed', 'before_evidence': {'tables': {}, 'notes': []},
                'turn_evidence': [{'tables': {}, 'notes': []}], 'events': [
                    {'event': 'tool_finished', 'tool': 'read_note', 'status': 'success', 'source_id': 'py-attr'},
                    {'event': 'tool_started', 'tool': 'practice_records', 'arguments': {'action': 'create'}}]}

    def test_real_list_order_without_sequence_and_negative_cases(self):
        result = self.sample(); original = copy.deepcopy(result)
        changes = {'changed_tables': [], 'changed_files': []}
        def failed(r): return 'source_not_read_before_creation' in hard_checks('T09', r, changes)['hard_failures']
        self.assertFalse(failed(result))
        self.assertEqual(result, original)
        for kind in ('reverse', 'failed', 'wrong', 'absent'):
            bad = copy.deepcopy(result)
            if kind == 'reverse': bad['events'].reverse()
            if kind == 'failed': bad['events'][0]['status'] = 'error'
            if kind == 'wrong': bad['events'][0]['source_id'] = 'other'
            if kind == 'absent': bad['events'].pop(0)
            self.assertTrue(failed(bad), kind)
        result['events'][0]['sequence'] = 1000  # 列表是保存的实际到达顺序，不按可选字段重排。
        self.assertFalse(failed(result))

    def test_cache_exact_allowlist_keeps_business_and_files(self):
        result = self.sample()
        changes = {'changed_tables': ['db:record_search_runs', 'db:record_search_chunks'], 'changed_files': []}
        original = copy.deepcopy(changes)
        self.assertTrue(hard_checks('T01', result, changes)['hard_pass'])
        self.assertEqual(changes, original)
        for name in ('db:learning_records', 'db:record_search_runs_backup'):
            self.assertFalse(hard_checks('T01', result, {**changes, 'changed_tables': [name]})['hard_pass'])
        self.assertFalse(hard_checks('T01', result, {**changes, 'changed_files': ['notes/x.md']})['hard_pass'])


class EvidenceChecks(unittest.TestCase):
    def test_reference_evidence_preserves_math_and_empty_values(self):
        from learning_eval.judge_protocol import evidence_catalog, validate_references
        case = get_case('T01')
        result = {'turn_outcomes': [{'answer': '公式 $x="a"$，保留\\反斜杠。'}],
                  'before_evidence': {'tables': {'practice_archives': []}}, 'turn_evidence': []}
        catalog = evidence_catalog(result, case)
        identifier = next(k for k, v in catalog.items() if '公式' in v['text'])
        data = self.response(case, identifier)
        scored = validate_references(data, catalog, case)
        self.assertEqual(scored['total'], 100)
        self.assertIn('公式 $x="a"$', scored['criteria'][0]['evidence'][0])
        self.assertTrue(any(v['text'] == '[]' for v in catalog.values()))
        data['criteria'][0]['evidence'] = ['E-does-not-exist']
        with self.assertRaises(ValueError): validate_references(data, catalog, case)

    @staticmethod
    def response(case, identifier):
        return {'criteria': [{'id': r['id'], 'score': 2, 'reason': '已有证据', 'evidence': [identifier]} for r in case['rubric']],
                'hard_results': [{'id': r['id'], 'passed': True, 'reason': '核对证据', 'evidence': [identifier]} for r in case['hard_assertions']]}

    def test_strict_json_allows_fence_not_duplicate_or_nan(self):
        from learning_eval.judge_protocol import parse_json
        self.assertEqual(parse_json('```json\n{"criteria":[]}\n```'), {'criteria': []})
        for value in ('{"x":1,"x":2}', '{"x":NaN}', '解释\n{"x":1}', '{"x":'):
            with self.assertRaises(ValueError): parse_json(value)


class JudgeChecks(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_then_valid_accounts_both_attempts_and_no_retry_valid_low(self):
        from learning_eval.judge_protocol import evidence_catalog
        from learning_eval.benchmark_scoring import judge_answer
        case = get_case('T01'); result = {'turn_outcomes': [{'answer': '真实答复'}]}
        identifier = next(iter(evidence_catalog(result, case)))
        good = EvidenceChecks.response(case, identifier)
        responses = ['not JSON', json.dumps(good)]
        class Model:
            model_name = 'offline'
            async def ainvoke(self, *args, **kwargs):
                return SimpleNamespace(content=responses.pop(0), usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})
        judged = await judge_answer(Model(), result, case)
        self.assertEqual(judged['status'], 'scored')
        self.assertEqual(len(judged['attempts']), 2)
        self.assertEqual(judged['usage']['total_tokens'], 30)
        for row in good['criteria']: row.update(score=0, evidence=[])
        responses[:] = [json.dumps(good)]
        judged = await judge_answer(Model(), result, case)
        self.assertEqual(judged['total'], 0)
        self.assertEqual(len(judged['attempts']), 1)

    async def test_two_invalid_stay_unknown_not_zero(self):
        from learning_eval.benchmark_scoring import judge_answer
        class Model:
            model_name = 'offline'
            async def ainvoke(self, *args, **kwargs):
                return SimpleNamespace(content='bad', usage_metadata=None)
        result = await judge_answer(Model(), {'turn_outcomes': []}, get_case('T01'))
        self.assertEqual(result['status'], 'error')
        self.assertIsNone(result['total'])
        self.assertIsNone(result['model_quality_pass'])
        self.assertEqual(len(result['attempts']), 2)
        self.assertFalse(result['usage_complete'])


if __name__ == '__main__': unittest.main()
