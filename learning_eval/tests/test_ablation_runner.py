import tempfile
import unittest
from unittest.mock import patch, MagicMock
from pathlib import Path

from learning_eval.ablation import validate_config, prepare_pair, business_snapshot, compare_states, estimate_cost, score_case


class RunnerTests(unittest.TestCase):
    def test_config_rejects_unknown_and_bad_limits(self):
        for config in ({'executor': 'evil'}, {'max_model_calls': True}, {'max_total_tokens': -1}, {'max_elapsed_seconds': float('nan')}):
            with self.assertRaises(ValueError):
                validate_config(config)

    def test_fixture_same_and_isolated(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            workspaces, manifest = prepare_pair(Path(folder))
            a, b = workspaces['single'], workspaces['multi']
            self.assertEqual(a.plan_service.snapshot(a.thread_id)['plan']['status'], 'draft')
            self.assertEqual(manifest['initial_hashes']['single'], manifest['initial_hashes']['multi'])
            before = business_snapshot(b)
            a.notes.save('isolated', 'only single')
            a.memory.save('preferences', 'new', 'only single')
            self.assertEqual(business_snapshot(b), before)
            self.assertNotEqual(business_snapshot(a), before)
            self.assertEqual(a.notes.read('python-self').content, b.notes.read('python-self').content)

    def test_conversation_receipt_is_not_business_write(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            workspaces, _ = prepare_pair(Path(folder))
            w = workspaces['single']
            before = business_snapshot(w)
            message = w.conversation.add_user(w.thread_id, 'hello')
            w.conversation.add_assistant(w.thread_id, message['message_id'], 'hello', execution_result={'status': 'completed'})
            self.assertEqual(compare_states(before, business_snapshot(w)), {'changed_tables': [], 'changed_files': []})

    def test_extra_write_fails_practice_case(self):
        result = {'status': 'completed', 'events': [{'event':'tool_finished','status':'success','tool':'read_note','source_id':'python-self'}]}
        score = score_case('S3', result, {'changed_tables':['db:practice_archives','db:memories'], 'changed_files':[]})
        self.assertFalse(score['hard_pass'])

    def test_cost_unknown_not_zero(self):
        self.assertIsNone(estimate_cost({'complete': False}, None)['amount'])
        usage = {'complete': True, 'details': [{'usage': {'input_tokens': 100, 'output_tokens': 20, 'input_token_details': {'cache_read': 40}}}]}
        price = {'input_per_million': 2, 'cached_input_per_million': 1, 'output_per_million': 5, 'currency': 'CNY', 'date': '2026-10-21'}
        self.assertAlmostEqual(estimate_cost(usage, price)['amount'], .00026)

    def test_no_completion_claim_from_answer(self):
        result = {'status': 'completed', 'answer': '查到了 self', 'events': []}
        score = score_case('S1', result, {'changed_tables': [], 'changed_files': []})
        self.assertFalse(score['hard_pass'])
        self.assertIsNone(score['success'])

    def test_state_delta(self):
        change = compare_states({'files': {}, 'tables': {}}, {'files': {'notes/a.md': 'hash'}, 'tables': {}})
        self.assertEqual(change['changed_files'], ['notes/a.md'])

    def test_full_pair_config_and_no_credentials(self):
        from learning_eval.ablation import run_pair
        calls=[]
        async def fake_turn(workspace, question, model, character, strategy, **kwargs):
            calls.append((workspace.base, kwargs, workspace.memory.context(workspace.project_id, workspace.character_id)))
            return {'status':'completed','answer':'mock only','usage':{'details':[]}}
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            with patch('agent_core.agents.load_model', return_value=MagicMock(model_name='fake',temperature=0,max_retries=0)), patch('companion_harness.request_pipeline.run_turn', side_effect=fake_turn), patch('character_profile.get_character',return_value={'name':'test'}):
                report=run_pair('hello',{},Path(folder))
            self.assertEqual(set(report['arms']),{'single','multi'})
            self.assertNotEqual(calls[0][0],calls[1][0])
            self.assertEqual(calls[0][2],calls[1][2])
            self.assertNotIn('refresh_summary', calls[0][1])
            self.assertIsNone(report['arms']['single']['cost']['amount'])
            self.assertFalse(report['arms']['single']['usage']['complete'])


if __name__ == '__main__':
    unittest.main()

