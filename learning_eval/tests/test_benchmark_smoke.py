"""六题评测设施测试：不调用付费模型。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from learning_eval import ablation


class BenchmarkSmokeTests(unittest.TestCase):
    def test_registered_six_and_shared_budget(self):
        from learning_eval.benchmark_cases import IDS, get_case
        self.assertEqual(IDS, ('T01', 'T05', 'T09', 'T13', 'T17', 'T21'))
        self.assertEqual(len(get_case('T13')['turns']), 4)
        self.assertIsNone(ablation.validate_config({'case_id': 'T13'})['max_model_calls'])
        self.assertIsNone(ablation.validate_config({'case_id': 'T13', 'max_model_calls': 9})['max_model_calls'])
        self.assertIn('T02', ablation.CASES)

    def test_fixtures_real_and_isolated(self):
        for identifier in ('T01', 'T05', 'T17', 'T21'):
            with self.subTest(identifier=identifier), tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
                ws, manifest = ablation.prepare_pair(Path(folder), identifier, ['single', 'multi_serial', 'multi'])
                self.assertEqual(len(set(manifest['initial_hashes'].values())), 1)
                a = ws['single']
                plan = a.plan_service.snapshot(a.thread_id)['plan']
                self.assertEqual(bool(plan), identifier == 'T17')
                self.assertEqual(len(a.notes.list()), 0 if identifier == 'T01' else 3)
                if identifier == 'T21':
                    self.assertEqual({x['name'] for x in a.asset_catalog()}, {'练习统计.csv', '周报说明.md'})
                before = ablation.business_snapshot(ws['multi'])
                a.notes.save('隔离', '只在A')
                self.assertEqual(before, ablation.business_snapshot(ws['multi']))

    def test_readonly_and_missing_deliveries_fail(self):
        from learning_eval.benchmark_scoring import hard_checks
        empty = {'tables': {}, 'notes': [], 'plan': None}
        result = {'status': 'completed', 'events': [], 'before_evidence': empty,
                  'turn_evidence': [empty], 'turn_outcomes': [{'answer': '已经全部保存'}]}
        self.assertFalse(hard_checks('T09', result, {'changed_files': [], 'changed_tables': []})['hard_pass'])
        self.assertFalse(hard_checks('T01', result, {'changed_files': ['notes/new.md'], 'changed_tables': []})['hard_pass'])

    def test_verbatim_question_wrong_topic_and_plan_revision(self):
        import copy
        from learning_eval.benchmark_scoring import hard_checks
        before = {'tables': {}, 'notes': [], 'plan': None}
        after = {'tables': {'practice_archives': [{'archive_id': 'p1', 'question': '两只猫的name会互相改变吗？', 'topic': '实例属性'}],
                           'lab_practice_bindings': [{'archive_id': 'p1', 'plan_id': ''}],
                           'learning_records': [{'id': 1, 'topic': '实例属性', 'status': 'review', 'detail': '未复习，尚未作答'}]},
                 'notes': [{'id': 'n1', 'content': '# 练习\n\n两只猫的name会互相改变吗？'}], 'plan': None}
        events = [{'event': 'tool_finished', 'status': 'success', 'tool': 'read_note', 'source_id': 'py-attr', 'sequence': 1},
                  {'event': 'tool_started', 'tool': 'practice_records', 'arguments': {'action': 'create'}, 'sequence': 2}]
        result = {'status': 'completed', 'before_evidence': before, 'turn_evidence': [after], 'events': events}
        changes = {'changed_tables': ['db:practice_archives', 'db:lab_practice_bindings', 'db:learning_records'], 'changed_files': ['project/notes/n1.md']}
        self.assertTrue(hard_checks('T09', result, changes)['hard_pass'])
        for kind in ('rewritten', 'bound_plan', 'source_after_create'):
            bad = copy.deepcopy(result)
            state = bad['turn_evidence'][0]
            if kind == 'rewritten': state['notes'][0]['content'] = '概括一下：猫的名字独立。'
            if kind == 'bound_plan': state['tables']['lab_practice_bindings'][0]['plan_id'] = 'draft'
            if kind == 'source_after_create': bad['events'].reverse()
            self.assertFalse(hard_checks('T09', bad, changes)['hard_pass'], kind)
        after['tables']['learning_records'][0]['topic'] = '实例属性（两个对象）'
        reviewed = hard_checks('T09', result, changes)
        self.assertTrue(reviewed['hard_pass'])
        self.assertEqual(reviewed['semantic_checks_required'][0]['check'], 'same_topic')

    def test_web_presets_and_budget(self):
        from learning_eval.benchmark_cases import presets
        values = {p['id']: p for p in presets()}
        self.assertEqual(set(values), {'T01', 'T02', 'T03', 'T05', 'T09', 'T13', 'T17', 'T21'})
        self.assertEqual(len(values['T13']['turns']), 4)
        self.assertEqual(values['T01']['budget']['max_model_calls'], 12)
        self.assertEqual(values['T21']['fixture'], 'files')

    def test_anonymous_judge_rejects_invented_quotes(self):
        import asyncio
        import json
        from unittest.mock import AsyncMock
        from langchain_core.messages import AIMessage
        from learning_eval.benchmark_cases import get_case
        from learning_eval.benchmark_scoring import judge_answer
        case = get_case('T01')
        result = {'turn_outcomes': [{'answer': '离线模拟答复'}], 'before_evidence': {}, 'turn_evidence': []}
        from learning_eval.judge_protocol import evidence_catalog
        reference = next(iter(evidence_catalog(result, case)))
        for fake_quote in (False, True):
            data = {'criteria': [{'id': q['id'], 'score': 2, 'reason': '测试协议', 'evidence': [reference]} for q in case['rubric']],
                    'hard_results': [{'id': h['id'], 'passed': True, 'reason': '测试协议',
                                      'evidence': ['E不存在' if fake_quote else reference]} for h in case['hard_assertions']]}
            model = MagicMock(model_name='offline')
            model.ainvoke = AsyncMock(return_value=AIMessage(content=json.dumps(data, ensure_ascii=False),
                usage_metadata={'input_tokens': 10, 'output_tokens': 10, 'total_tokens': 20}))
            judgment = asyncio.run(judge_answer(model, result, case))
            self.assertEqual(judgment['status'], 'error' if fake_quote else 'scored')
            self.assertEqual(judgment['total'], None if fake_quote else 100)
            payload = model.ainvoke.call_args.args[0][1]['content']
            self.assertNotIn('multi_serial', payload)

    def test_four_turns_freeze_and_all_three_arms(self):
        from learning_eval.benchmark_cases import get_case
        calls = []
        async def turn(workspace, question, *args, **kwargs):
            calls.append((workspace.base, question))
            return {'status': 'completed', 'answer': '离线模拟', 'usage': {'details': []}}
        async def judge(*args, **kwargs):
            return {'status': 'error', 'total': None, 'model_quality_pass': None,
                    'usage': None, 'usage_complete': False, 'elapsed': 0, 'error': 'offline'}
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            with (patch('agent_core.agents.load_model', return_value=MagicMock(model_name='fake')),
                 patch('companion_harness.request_pipeline.run_turn', side_effect=turn),
                 patch('learning_eval.benchmark_scoring.judge_answer', side_effect=judge)):
                report = ablation.run_pair(get_case('T13')['turns'][0], {'case_id': 'T13', 'comparison_mode': 'abc'}, folder)
            self.assertEqual(len(calls), 12)
            for arm in report['arms'].values():
                self.assertEqual(len(arm['turn_evidence']), 4)
                self.assertFalse(arm['score']['hard_pass'])
            self.assertTrue((Path(report['run_dir']) / 'single-events.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
