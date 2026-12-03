"""三组配置、真实成果读取、任务时序的离线验收；不调用真实模型。"""
import asyncio
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from learning_eval.ablation import run_pair, validate_config, prepare_pair, business_snapshot, compare_states


class ABCTests(unittest.TestCase):
    def require_new(self):
        self.assertIn('comparison_mode', validate_config({}), '需要可选abc模式并兼容pair')

    def test_config_and_specs(self):
        self.require_new()
        from learning_eval.ablation import arm_specs
        self.assertEqual(validate_config({})['comparison_mode'], 'pair')
        specs = arm_specs(validate_config({'comparison_mode': 'abc', 'concurrency': 3}))
        self.assertEqual([(s['id'], s['executor'], s['concurrency']) for s in specs],
                         [('single', 'single', 1), ('multi_serial', 'multi', 1), ('multi', 'multi', 3)])
        for value in ('invalid', True, None):
            with self.assertRaises(ValueError): validate_config({'comparison_mode': value})
        with self.assertRaises(ValueError): validate_config({'comparison_mode': 'abc', 'concurrency': 1})

    def test_abc_full_simulated_delivery_and_isolation(self):
        self.require_new()
        calls = []
        async def fake_turn(ws, question, model, character, strategy, **kwargs):
            calls.append((kwargs['executor'], kwargs['concurrency'], str(ws.base)))
            note = ws.notes.save('本组保存成果', '这是实际写入隔离笔记文件的内容。')
            kwargs['emit']('trace', {'event': 'tool_finished', 'tool': 'write_note', 'status': 'success'})
            return {'status': 'completed', 'answer': '已保存', 'usage': {'details': []}}
        with tempfile.TemporaryDirectory() as root:
            with patch('agent_core.agents.load_model', return_value=MagicMock(model_name='fake', temperature=0, max_retries=0)), patch('companion_harness.request_pipeline.run_turn', side_effect=fake_turn), patch('character_profile.get_character', return_value={'name': 'test'}):
                report = run_pair('保存一份示例笔记', {'comparison_mode': 'abc'}, root)
            self.assertEqual(set(report['arms']), {'single', 'multi_serial', 'multi'})
            self.assertEqual(sorted((a, b) for a, b, _ in calls), [('multi', 1), ('multi', 2), ('single', 1)])
            self.assertEqual(len({c[2] for c in calls}), 3)
            self.assertEqual(len(set(report['fixture']['initial_hashes'].values())), 1)
            for arm, row in report['arms'].items():
                self.assertTrue(row['deliverables'])
                self.assertTrue(all(d['verified'] for d in row['deliverables']))
                self.assertEqual(row['events'][0]['sequence'], 1)
                self.assertIn('timeline', row)

    def test_one_group_failure_does_not_skip_other_groups(self):
        calls = []
        async def fake_turn(ws, question, model, character, strategy, **kwargs):
            calls.append((kwargs['executor'], kwargs['concurrency']))
            if kwargs['executor'] == 'multi' and kwargs['concurrency'] == 1:
                raise RuntimeError('synthetic failure')
            return {'status': 'completed', 'answer': 'done', 'usage': {'details': []}}
        with tempfile.TemporaryDirectory() as root:
            with patch('agent_core.agents.load_model', return_value=MagicMock(model_name='fake')), patch('companion_harness.request_pipeline.run_turn', side_effect=fake_turn), patch('character_profile.get_character', return_value={'name': 'test'}):
                report = run_pair('只读测试', {'comparison_mode': 'abc'}, root)
        self.assertEqual(len(calls), 3)
        self.assertEqual(report['arms']['multi_serial']['status'], 'failed')
        self.assertEqual(report['arms']['single']['status'], 'completed')
        self.assertEqual(report['arms']['multi']['status'], 'completed')


class DeliverableTests(unittest.TestCase):
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('learning_eval.artifacts'), '成果需要从真实状态独立核验')
        from learning_eval import artifacts
        return artifacts

    def test_note_and_practice_snapshots(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / '20261021-170000-abcdef0123'
            workspaces, _ = prepare_pair(folder)
            ws = workspaces['single']
            before = business_snapshot(ws)
            note = ws.notes.save('新笔记', '# 实例属性\n<svg onload=alert(1)>')
            archive = ws.practice.start(ws.thread_id, 'new-question', 'self表示什么？', 'Python self')
            after = business_snapshot(ws)
            items = module.collect_deliverables(ws, before, after, folder, 'single')
            self.assertTrue(any(d['kind'] == 'note' for d in items))
            self.assertTrue(any(d['kind'] == 'practice' for d in items))
            for item in items:
                entry, content = module.read_artifact(Path(root), folder.name, 'single', item['id'])
                self.assertTrue(entry['verified'])
                self.assertTrue(content)
            self.assertIn(note.note_id, json.dumps(items, ensure_ascii=False))
            self.assertIn(archive, json.dumps(items, ensure_ascii=False))

    def test_no_writes_means_no_deliveries(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as root:
            ws, _ = prepare_pair(Path(root))
            before = business_snapshot(ws['single'])
            self.assertEqual(module.collect_deliverables(ws['single'], before, before, Path(root), 'single'), [])

    def test_two_rows_under_one_plan_have_distinct_links(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as root:
            workspaces, _ = prepare_pair(Path(root))
            ws = workspaces['single']
            before = business_snapshot(ws)
            with closing(sqlite3.connect(ws.root / 'learning.sqlite')) as db:
                db.execute('CREATE TABLE delivery_test (row_id TEXT PRIMARY KEY, plan_id TEXT, body TEXT)')
                db.executemany('INSERT INTO delivery_test VALUES (?, ?, ?)', [('one','plan','第一行'),('two','plan','第二行')])
                db.commit()
            items = module.collect_deliverables(ws, before, business_snapshot(ws), Path(root), 'single')
            records = [d for d in items if d['source'].startswith('delivery_test:')]
            self.assertEqual(len({d['id'] for d in records}), 2)

    def test_read_rejects_unknown_arm_and_traversal(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as root:
            for run, arm, identifier in [('../secret', 'single', 'a'*20),
                    ('20261021-170000-abcdef0123', '../single', 'a'*20),
                    ('20261021-170000-abcdef0123', 'single', '../../.env')]:
                with self.assertRaises((OSError, ValueError)):
                    module.read_artifact(Path(root), run, arm, identifier)


class TaskTimingTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_running_is_distinct_from_queued(self):
        from agent_core.coordination import TaskManager
        for concurrency, expected in ((1, 1), (2, 2)):
            with tempfile.TemporaryDirectory() as root:
                events = []
                manager = TaskManager(Path(root), concurrency=concurrency, on_event=events.append)
                active, peak = 0, 0
                async def runner(*args):
                    nonlocal active, peak
                    active += 1
                    peak = max(peak, active)
                    await asyncio.sleep(.01)  # 合成等待，只验证调度槽位，不冒充真实模型提速。
                    active -= 1
                    return {'status': 'completed', 'summary': 'done'}
                manager.runner = runner
                manager.start('research', 'a', 'a')
                manager.start('research', 'b', 'b')
                await asyncio.gather(*manager.handles.values())
                await manager.close()
                self.assertEqual(peak, expected)
                self.assertEqual(sum(e['event'] == 'task_running' for e in events), 2)
                self.assertIsNotNone(importlib.util.find_spec('learning_eval.presentation'))
                from learning_eval.presentation import execution_view
                view = execution_view(events)
                self.assertEqual(view['max_parallel_tasks'], expected)
                self.assertEqual(len(view['tasks']), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
