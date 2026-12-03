"""Offline paired contracts and the same disk-backed verifier Harbor uses."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from learning_eval import paired_cases as cases


class CatalogTests(unittest.TestCase):
    def test_cohorts_and_delayed_references(self):
        comparison = cases.case_ids('compare')
        calibration = cases.case_ids('calibrate')
        self.assertEqual(50, len(set(comparison)))
        self.assertFalse(set(calibration) & set(comparison))
        rows = [cases.get_case(cid) for cid in comparison]
        self.assertEqual(25, sum(len(r['turns']) == 1 for r in rows))
        self.assertEqual(25, sum(len(r['turns']) >= 3 for r in rows))
        spans = [r for r in rows if r['multi_span']]
        self.assertEqual(15, len(spans))
        for r in spans:
            self.assertEqual(r['dependencies'], [(1, 4), (2, 4)])
            self.assertNotIn('K-', r['turns'][-1])
            self.assertNotEqual(r['steps'][0]['read'], r['steps'][2]['read'])
        self.assertEqual(25, len(calibration))
        self.assertEqual([r['family'] for r in rows if r['group'] == 'long'],
                         [cases.get_case(cid)['family'] for cid in calibration])

    def test_cross_turn_exclusion(self):
        case = cases.get_case('L02')
        values = [s['answer'] for s in case['steps']]
        final = ' '.join(values[-1] + values[0])
        outcomes = [dict(status='completed', answer=' '.join(facts)) for facts in values]
        outcomes[-1]['answer'] = final
        state = dict(tables={}, notes=[], assets=[])
        result = dict(status='completed', turn_outcomes=outcomes, turn_evidence=[state]*4, events=[],
                      before_evidence=state, changes={})
        self.assertIn('turn4/wrong_alternative:answer', cases._objective(case, result))


class VerifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_storage_scripted_tool_turn_and_tampering(self):
        from langchain_core.messages import AIMessage
        from learning_eval.tests.test_core_ablation import ScriptModel
        from learning_eval.context_compaction_stress import offline_network_guard
        guard = offline_network_guard()
        guard.__enter__()
        self.addCleanup(guard.__exit__, None, None, None)
        encoding = patch('agent_core.budget._local_encoding', return_value=None)
        encoding.start()
        self.addCleanup(encoding.stop)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PET_STORAGE_BACKEND='sqlite'):
            pair = Path(tmp)
            case = cases.get_case('S03')
            title = case['title']
            value = case['steps'][0]['save'][0]['facts'][0]
            signature = dict(strategy='offline', character='muelsyse', protocol=1, skill_runtime_schema=1,
                             skills_enabled=False)
            digest = await cases.prepare(pair, case, signature)
            model = ScriptModel(responses=[AIMessage(content='', tool_calls=[dict(name='write_note', id='t',
                                args=dict(action='create', title=title, content=value, operation_key='create-card'))]), AIMessage(content='已保存。')])
            result, arm = await cases.episode('single', pair, case, model, {'name':'测试'}, {'id':'offline','policy':{}},
                                               digest, signature)
            score = cases.grade(case, result, arm)
            self.assertIs(score['end_to_end'], True, (score, result.get('stop_reason'),result['answer']))
            result['turn_outcomes'][0]['answer'] = '人为替换的回执'
            self.assertIsNone(cases.grade(case, result, arm)['end_to_end'])
            result['turn_outcomes'][0]['answer'] = result['answer']
            note = next((arm / 'workspace').rglob('*.md'))
            note.write_text('伪造正文', encoding='utf-8')
            self.assertIsNone(cases.grade(case, result, arm)['end_to_end'])




    async def test_multi_span_same_thread_with_two_valid_read_routes(self):
        from contextlib import ExitStack
        from langchain_core.messages import AIMessage
        from learning_eval.context_compaction_stress import offline_network_guard
        from learning_eval.tests.test_core_ablation import ScriptModel
        with ExitStack() as stack:
            tmp = stack.enter_context(tempfile.TemporaryDirectory())
            stack.enter_context(offline_network_guard())
            stack.enter_context(patch.dict(os.environ, PET_STORAGE_BACKEND='sqlite'))
            stack.enter_context(patch('agent_core.budget._local_encoding', return_value=None))
            case = cases.get_case('L01')
            first, tag, other = (s['answer'][0] for s in case['steps'][:3])
            name, side = (a['filename'] for a in case['fixture_data']['assets'])
            signature = dict(strategy='offline', character='muelsyse', protocol=1, skill_runtime_schema=1,
                             skills_enabled=False)
            digest = await cases.prepare(Path(tmp), case, signature)
            def call(tool, identifier, **kwargs):
                return AIMessage(content='', tool_calls=[dict(name=tool, id=identifier, args=kwargs)])
            model = ScriptModel(responses=[
                call('read_attachment', 'first', filename=name), AIMessage(content=first), AIMessage(content=tag),
                call('document_read', 'aside', filename=side), AIMessage(content=other),
                call('write_note', 'save', action='create', title=case['title'], content=first + ' ' + tag,
                     operation_key='combine'), AIMessage(content='已保存。')])
            result, arm = await cases.episode('single', Path(tmp), case, model, {'name':'测试'},
                                              {'id':'offline','policy':{}}, digest, signature)
            grade = cases.grade(case, result, arm)
            self.assertIs(grade['end_to_end'], True, grade)
            last_request = str([m.content for m in model.seen[-2]])
            for value in (first, tag, other):
                self.assertIn(value, last_request)
