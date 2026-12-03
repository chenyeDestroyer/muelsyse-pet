"""自定义主题与预算停止回归：使用临时工作区和模拟模型，不把有文件等同于任务正确。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from langchain_core.messages import HumanMessage, AIMessage
from learning_eval.ablation import run_pair
from agent_core.budget import BudgetConfig, EpisodeBudget, BudgetExceeded, estimate_input_tokens


class CustomRegression(unittest.TestCase):
    def test_custom_defaults_to_empty_identical_background(self):
        observed = []
        async def fake(ws, question, *args, **kwargs):
            observed.append((ws.notes.list(), ws.learning.recent(), ws.plan_service.context(ws.thread_id),
                             ws.memory.context(ws.project_id, ws.character_id)))
            return {'status':'completed','answer':'本轮是相处主题','usage':{'details':[]}}
        with tempfile.TemporaryDirectory() as folder:
            with patch('agent_core.agents.load_model', return_value=MagicMock(model_name='fake')), patch('companion_harness.request_pipeline.run_turn', side_effect=fake), patch('character_profile.get_character', return_value={'name':'test'}):
                report = run_pair('给我一份相处计划和沟通练习', {'comparison_mode':'abc'}, folder)
        self.assertEqual(report['fixture']['profile'], 'empty')
        self.assertEqual(len(observed), 3)
        self.assertTrue(all(not item[0] and not item[1] for item in observed))
        self.assertNotIn('Python', json.dumps(observed, ensure_ascii=False))
        self.assertEqual(len(set(report['fixture']['initial_hashes'].values())), 1)

    def test_token_estimate_does_not_treat_bytes_as_tokens(self):
        # 模拟可用本地tokenizer，测试估算路径，无需访问网络下载词表。
        with patch('agent_core.budget.local_token_count', return_value=1000):
            estimate = estimate_input_tokens([HumanMessage(content='学习目标与相处沟通。'*300)], {})
        self.assertLess(estimate, 1500)
        self.assertGreaterEqual(estimate, 1000)

    def test_budget_denial_has_reason_and_receipts(self):
        from agent_core.budget import budget_stop_result
        with self.assertRaises(BudgetExceeded) as caught:
            EpisodeBudget(BudgetConfig(max_total_tokens=10)).reserve(100)
        result = budget_stop_result(caught.exception, MagicMock(tasks={}, request_id='r'),
                                    receipts=[{'saved':True,'note_id':'note-real','title':'沟通题'}])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['stop_reason'], 'budget_exhausted')
        self.assertEqual(result['errors'][0]['reason'], 'estimated_tokens')
        self.assertIn('note-real', result['answer'])
        self.assertEqual(result['receipts'][0]['note_id'], 'note-real')

    def test_child_budget_result_does_not_claim_other_child_receipts(self):
        from agent_core.budget import budget_stop_result
        manager = MagicMock(request_id='r', tasks={'other':{'request_id':'r','result':{'receipts':[{'saved':True,'note_id':'other'}]}}})
        result = budget_stop_result(BudgetExceeded('model_calls'), manager, receipts=[], include_tasks=False)
        self.assertEqual(result['receipts'], [])


class BudgetRuntimeRegression(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_budget_stop_keeps_completed_child_receipt(self):
        from agent_core.coordination import TaskManager, run_supervisor_result
        class Model:
            def __init__(self):
                self.step = 0
            def bind_tools(self, tools):
                return self
            async def ainvoke(self, messages):
                self.step += 1
                if self.step == 1:
                    return AIMessage(content='', tool_calls=[{'id':'c1','name':'start_task','args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'learning','task':'保存沟通题','key':'save'}}])
                raise BudgetExceeded('estimated_tokens', remaining_tokens=10)
        with tempfile.TemporaryDirectory() as root:
            manager = TaskManager(Path(root))
            async def runner(*args):
                (Path(root)/'题干.md').write_text('如何尊重对方边界？', encoding='utf-8')
                return {'status':'completed','summary':'真实保存','receipts':[{'saved':True,'note_id':'real-note','title':'沟通题'}]}
            manager.runner = runner
            outcome = await run_supervisor_result(Model(), manager, '出沟通题并保存', max_decisions=4)
            self.assertEqual(outcome['status'], 'incomplete')
            self.assertEqual(outcome['stop_reason'], 'budget_exhausted')
            self.assertIn('real-note', outcome['answer'])
            self.assertTrue((Path(root)/'题干.md').exists())


if __name__ == '__main__':
    unittest.main()
