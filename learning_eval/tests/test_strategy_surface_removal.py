"""Workbench contracts after retiring runtime strategy iteration surfaces."""

import builtins
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_harness.service import HarnessService


ROOT = Path(__file__).resolve().parents[2]
RETIRED_ACTIONS = (
    'analyze_pending',
    'analyze_recent',
    'failure',
    'idle_optimization',
    'optimize',
    'rollback',
    'rsi_reports',
    'trace_case_draft',
    'trace_case_read',
    'trace_case_save',
    'trace_case_suggest',
    'train',
)


def block_rsi_imports():
    """Fail the test if workbench code reaches the retired package."""
    original = builtins.__import__

    def guarded(name, globals=None, locals=None, fromlist=(), level=0):
        if name.startswith('companion_harness.rsi') or (level and name == 'rsi'):
            raise AssertionError('workbench imported the retired RSI package')
        return original(name, globals, locals, fromlist, level)

    return patch('builtins.__import__', side_effect=guarded)


class StrategyBackendRemovalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix='strategy-surface-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        outputs = self.root / 'outputs'
        outputs.mkdir()
        self.workspace = SimpleNamespace(
            project_id='project-one',
            thread_id='session-one',
            character_id='character-one',
            notes=SimpleNamespace(list=lambda: []),
            knowledge=SimpleNamespace(list=lambda: [], graph=lambda: {'nodes': [], 'edges': []}),
            character_knowledge=SimpleNamespace(list=lambda: []),
            library=SimpleNamespace(catalog=lambda project_id: []),
            memory=SimpleNamespace(context=lambda project_id, character_id: {}),
            report=lambda: {'learning_records': []},
            outputs=outputs,
            asset_catalog=lambda: [],
            documents=SimpleNamespace(catalog=lambda: []),
            read_note=Mock(return_value={'title': '学习笔记', 'content': '普通工作台动作仍可用'}),
        )
        repository = SimpleNamespace(
            get=lambda session_id: {'project_id': 'project-one', 'title': '测试会话'},
            get_project=lambda project_id: {'name': '测试项目'},
        )
        runtime = SimpleNamespace(repository=repository, active_session_id='session-one', busy=False)
        self.service = HarnessService(runtime, root=self.root / 'harness')
        self.service.workspace = Mock(return_value=self.workspace)

    def test_state_has_no_strategy_fields_and_does_not_import_rsi(self):
        with patch('companion_harness.service.selected_character',
                   return_value=('character-one', {'name': '测试角色'})), block_rsi_imports():
            state = self.service.state()

        self.assertEqual(state['project_name'], '测试项目')
        self.assertEqual(state['session_title'], '测试会话')
        self.assertEqual(state['shared_library'], [])
        for field in ('rsi', 'training_job', 'latest_incremental',
                      'latest_trace_analysis', 'idle_optimization'):
            with self.subTest(field=field):
                self.assertNotIn(field, state)

    def test_service_does_not_start_or_keep_idle_strategy_worker_state(self):
        for field in ('job', '_idle_stop', '_idle_thread', '_pending_analysis_usage'):
            with self.subTest(field=field):
                self.assertFalse(hasattr(self.service, field))

    def test_retired_strategy_actions_are_rejected_before_workspace_or_rsi_access(self):
        self.service.workspace.reset_mock()
        with block_rsi_imports():
            for action in RETIRED_ACTIONS:
                with self.subTest(action=action):
                    with self.assertRaisesRegex(ValueError, '^策略迭代功能已移除$'):
                        self.service.action({'action': action})
        self.service.workspace.assert_not_called()

    def test_ordinary_workbench_action_still_works_without_rsi(self):
        with block_rsi_imports():
            result = self.service.action({'action': 'note_read', 'id': 'note-one'})

        self.assertEqual(result['content'], '普通工作台动作仍可用')
        self.workspace.read_note.assert_called_once_with('note-one')


class StrategyFrontendRemovalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harness_html = (ROOT / 'web' / 'harness.html').read_text(encoding='utf-8')
        cls.harness_js = (ROOT / 'web' / 'harness.js').read_text(encoding='utf-8')
        cls.navigation_js = (ROOT / 'web' / 'app-navigation.js').read_text(encoding='utf-8')
        cls.index_html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
        cls.run_view_js = (ROOT / 'web' / 'run-view.js').read_text(encoding='utf-8')

    def test_strategy_tab_section_and_navigation_route_are_absent(self):
        self.assertNotIn('data-tab="rsi"', self.harness_html)
        self.assertNotIn('id="rsi"', self.harness_html)
        self.assertNotRegex(self.navigation_js.lower(), r'\brsi\b')
        self.assertNotRegex(self.harness_js.lower(), r'\brsi\b')

    def test_strategy_action_calls_are_absent(self):
        for action in RETIRED_ACTIONS:
            with self.subTest(action=action):
                self.assertNotRegex(
                    self.harness_js,
                    rf"action\s*:\s*['\"]{action}['\"]",
                )

    def test_ordinary_workbench_navigation_remains(self):
        for tab in ('trace', 'knowledge', 'shared', 'memory', 'learning'):
            with self.subTest(tab=tab):
                self.assertIn(f'data-tab="{tab}"', self.harness_html)
                self.assertIn(f'id="{tab}"', self.harness_html)
                self.assertRegex(self.navigation_js, rf"['\"]{tab}['\"]")

    def test_user_facing_labels_describe_runs_and_fixed_prompt_configuration(self):
        self.assertNotIn('知识、记忆与策略管理', self.index_html)
        self.assertIn('知识、记忆与运行管理', self.index_html)
        self.assertNotIn('策略版本', self.run_view_js)
        self.assertNotIn('固定请求身份与策略', self.run_view_js)
        self.assertIn('固定提示配置', self.run_view_js)


if __name__ == '__main__':
    unittest.main()
