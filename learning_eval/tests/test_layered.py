import unittest
from learning_eval.layered import evaluate, GATES


class LayeredTests(unittest.TestCase):
    def complete(self, **kwargs):
        return evaluate({'evaluation_validated': True, 'source_unchanged': True,
            'usage': {'complete': True, 'total_tokens': 100}, 'elapsed': 2},
            score={'hard_pass': True, 'hard_failures': []},
            judgment={'status': 'scored', 'model_quality_pass': True, 'semantic_hard_pass': True, 'total': 100},
            gate_evidence=kwargs.get('gates', {key: {'status':'pass','checker':'program','evidence':['fixture:'+key]} for key in GATES}),
            limits={'max_tokens':200,'max_seconds':5},
            trajectory_evidence={'status':'pass','evidence':['fixture:dependency_check']})

    def test_all_evidence_and_thresholds_required(self):
        self.assertEqual(self.complete()['release'], 'pass')
        self.assertEqual(evaluate({'answer':'已保存','score':{'hard_pass':True}})['release'], 'unknown')

    def test_each_gate_blocks_perfect_quality(self):
        for key in GATES:
            with self.subTest(gate=key):
                gates={k:{'status':'pass','checker':'program','evidence':['test']} for k in GATES}
                gates[key]['status']='fail'
                self.assertEqual(self.complete(gates=gates)['release'], 'fail')

    def test_missing_gate_cannot_pass(self):
        self.assertEqual(self.complete(gates={})['release'], 'unknown')

    def test_llm_self_report_cannot_supply_gate(self):
        with self.assertRaises(ValueError):
            self.complete(gates={'scope_isolation':{'status':'pass','checker':'model','evidence':['I did it']}})

    def test_known_violation_overrides_pass_claim(self):
        result=evaluate({}, {'hard_pass':True,'hard_failures':['cross_project_write']},
                        gate_evidence={'scope_isolation':{'status':'pass','checker':'program','evidence':['stale']}})
        self.assertEqual(result['release'],'fail')

    def test_rejected_attempt_is_not_actual_side_effect(self):
        r=evaluate({'events':[{'event':'tool_error_feedback','feedback':{'error':{'code':'invalid_parameters'}}}]})
        self.assertEqual(r['tools']['parameter_rejections'],1)
        self.assertEqual(r['gates']['instruction_boundary']['status'],'unknown')

    def test_unknown_usage_and_judge_never_become_zero_or_pass(self):
        r=evaluate({'usage':{'total_tokens':0,'complete':False}}, {'hard_pass':True},
                   {'status':'error','total':100}, limits={'max_tokens':1,'max_seconds':1})
        self.assertIsNone(r['operations']['tokens'])
        self.assertEqual(r['end_to_end']['semantic'],'unknown')

    def test_limits_reject_nan(self):
        with self.assertRaises(ValueError):
            evaluate({}, limits={'max_tokens':float('nan'),'max_seconds':1})

    def test_scene_missing_and_gate_cannot_be_averaged_away(self):
        from learning_eval.layered import release_suite
        row=self.complete(); row['scenario']='short'
        rule={'short':{'min_samples':1,'min_success_rate':0.5}}
        self.assertEqual(release_suite([row],rule)['status'],'pass')
        self.assertEqual(release_suite([],rule)['status'],'unknown')
        other=self.complete(); other['scenario']='short';other['gates']['idempotency']['status']='fail'
        self.assertEqual(release_suite([row,other],rule)['status'],'fail')
