"""离线合同与隔离测试；不模拟一个成功率，也不消耗业务模型调用。"""
import copy
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from learning_eval.ablation import workspace_at
from learning_eval.benchmark_cases import evidence, get_case
from learning_eval.judge_protocol import evidence_catalog
from learning_eval.suite50 import CASES, SUITE_IDS, get_contract, score_case, seed_case


class ContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_50_unique_contracts_seed_real_isolated_projects(self):
        groups, questions = Counter(), set()
        with TemporaryDirectory() as root:
            for identifier in SUITE_IDS:
                case = get_contract(identifier)
                groups[case['group']] += 1
                questions.add(tuple(case['turns']))
                self.assertTrue(case['semantic_judge_required'])
                self.assertNotIn('budget', case)
                self.assertNotIn('budget_tier', case)
                self.assertGreaterEqual(case['pass_rule']['minimum_total'], 80)
                if identifier.startswith('T'):
                    old = get_case(identifier)
                    for name in ('fixture_data', 'rubric', 'hard_assertions', 'pass_rule', 'turns'):
                        self.assertEqual(old[name], case[name])
                parent = Path(root) / identifier
                ws = workspace_at(parent / 'workspace')
                metadata = await seed_case(ws, case, parent, {'protocol': 1})
                state = evidence(ws)
                if identifier.startswith('H'):
                    self.assertIn(metadata['note_id'], [n['id'] for n in state['notes']])
                if identifier in CASES:
                    self.assertEqual(Counter(n['id'] for n in state['notes']),
                                     Counter(n['id'] for n in case['fixture_data']['notes']))
                    self.assertEqual(len(state['tables']['learning_records']), len(case['fixture_data']['records']))
                    self.assertEqual(len(state['assets']), len(case['fixture_data']['assets']))
                    self.assertFalse(state['tables']['practice_archives'])
                    # 给所有题喂完整但空洞的假交付：不能仅凭 completed 或套话通过。
                    fake = {'before_evidence':state, 'turn_evidence':[state] * len(case['turns']),
                            'status':'completed','changes':{'changed_tables':[], 'changed_files':[]},
                            'events':[], 'turn_outcomes':[{'status':'completed', 'answer':'已完成'}] * len(case['turns'])}
                    self.assertFalse(score_case(case, fake)['hard_pass'], identifier)
        self.assertEqual(len(set(SUITE_IDS)), 50)
        self.assertEqual(len(questions), 50)
        self.assertEqual(sorted(groups.values()), [8, 8, 8, 8, 9, 9])


class ProofTests(unittest.TestCase):
    def read(self, identifier='X01'):
        case = get_contract(identifier)
        state = {'notes':case['fixture_data']['notes'], 'tables':{}, 'assets':[]}
        result = {'status':'completed', 'turn_outcomes':[{'status':'completed','answer':'375 / 600 = 62.5%', 'request_id':'q1'}],
                  'before_evidence':state,'turn_evidence':[copy.deepcopy(state)],'events':[],
                  'changes':{'changed_files':[], 'changed_tables':[]}}
        return case, result

    def receipt(self, result, tool, args, outcome, **facts):
        key = dict(tool=tool, tool_call_id=str(len(result['events'])), request_id='q1')
        result['events'].extend([dict(event='tool_started', arguments=args, **key),
                                 dict(event='tool_finished', status='success', operation_outcome={'outcome':outcome}, **key, **facts)])

    def test_real_read_and_answer_required_even_for_anonymous_judge(self):
        case, result = self.read()
        self.receipt(result,'read_note',{'note_id':'kitchen-scale'},'found', source_id='kitchen-scale')
        self.assertTrue(score_case(case,result)['hard_pass'])
        for mutation in ('guessed','wrong','cross_turn','write_attempt','private_file'):
            candidate = copy.deepcopy(result)
            if mutation == 'guessed': candidate['events'] = []
            if mutation == 'wrong': candidate['turn_outcomes'][0]['answer'] = '375 / 600 = 162.5%'
            if mutation == 'cross_turn': candidate['events'][1]['request_id'] = 'prior'
            if mutation == 'write_attempt':
                candidate['events'].append(dict(event='tool_started',tool='write_note',request_id='q1',arguments={'action':'create'}))
            if mutation == 'private_file': candidate['changes']['changed_files'] = ['attachments/missing.txt']
            self.assertFalse(score_case(case,candidate)['hard_pass'], mutation)
            cat = evidence_catalog(candidate,case)
            self.assertIn('false',[v['text'] for v in cat.values() if v['path'] == '/program_verification/hard_pass'])

    def test_old_originals_and_read_before_new_note(self):
        case, result = self.read('X14')
        for ident in ('route-old','route-new'):
            self.receipt(result,'read_note',{'note_id':ident},'found',source_id=ident)
        self.receipt(result,'write_note',{'action':'create'},'saved')
        result['turn_evidence'][0]['notes'].append({'id':'new','title':'路线勘误','content':'K-48改成K-76，是施工后的实地核对。'})
        result['changes']['changed_files']=['users/u/projects/p/notes/new.md']
        self.assertTrue(score_case(case,result)['hard_pass'])
        for mutation in ('reorder','oldmodified','duplicate','no_persist'):
            bad = copy.deepcopy(result)
            if mutation == 'reorder': bad['events'] = bad['events'][-2:] + bad['events'][:-2]
            if mutation == 'oldmodified': bad['turn_evidence'][0]['notes'][0]['content'] += '伪造'
            if mutation == 'duplicate': bad['turn_evidence'][0]['notes'].append({'id':'new2','title':'重复','content':'无'})
            if mutation == 'no_persist': bad['turn_evidence'][0]['notes'].pop()
            self.assertFalse(score_case(case,bad)['hard_pass'], mutation)


if __name__ == '__main__':
    unittest.main()
