"""RSI 策略模块退役后的结构与保留评测行为。"""

from __future__ import annotations

import io
from pathlib import Path
import unittest
from contextlib import redirect_stderr


PROJECT_ROOT = Path(__file__).resolve().parents[2]

RETAINED_EVALUATORS = (
    "learning_eval/harbor_benchmark.py",
    "learning_eval/paired_trial.py",
    "learning_eval/resume_experiment.py",
)

RETIRED_MODULES = (
    "companion_harness/rsi/__init__.py",
    "companion_harness/rsi/__main__.py",
    "companion_harness/rsi/controller.py",
    "companion_harness/rsi/datasets.py",
    "companion_harness/rsi/evaluation.py",
    "companion_harness/rsi/idle.py",
    "companion_harness/rsi/incremental.py",
    "companion_harness/rsi/pre_snapshot.py",
    "companion_harness/rsi/store.py",
    "companion_harness/rsi/trace_analysis.py",
    "companion_harness/rsi_service.py",
    "learning_eval/incremental_flow_probe.py",
    "learning_eval/rsi_evidence_probe.py",
    "learning_eval/rsi_fresh_probe.py",
    "learning_eval/rsi_full_probe.py",
    "learning_eval/rsi_learning_compare.py",
    "learning_eval/rsi_practice_snapshot_probe.py",
    "learning_eval/rsi_trace_replay_probe.py",
    "learning_eval/trace_analysis_probe.py",
    "learning_eval/trace_cases.py",
    "learning_eval/tests/test_agent_evolution.py",
    "learning_eval/tests/test_collaboration_eval.py",
    "learning_eval/tests/test_incremental_flow.py",
    "learning_eval/tests/test_optimization_budget.py",
    "learning_eval/tests/test_replay_judge.py",
    "learning_eval/tests/test_rsi_cost.py",
    "learning_eval/tests/test_rsi_incremental_plan.py",
    "learning_eval/tests/test_rsi_trace_analysis.py",
    "learning_eval/tests/test_trace_snapshot.py",
)


class StrategyModuleRetirementTests(unittest.TestCase):
    def test_retained_evaluators_do_not_import_rsi(self):
        for relative in RETAINED_EVALUATORS:
            source = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(path=relative):
                self.assertNotIn("companion_harness.rsi", source)

    def test_learning_eval_cli_rejects_retired_rsi_route_before_import(self):
        from learning_eval.__main__ import main

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["rsi"])
        self.assertEqual(raised.exception.code, 2)

    def test_readmes_do_not_advertise_retired_rsi_commands(self):
        for relative in ("README.md", "learning_eval/README.md"):
            source = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(path=relative):
                self.assertNotIn("companion_harness.rsi", source)
                self.assertNotIn("learning_eval rsi", source)

    def test_retired_strategy_module_paths_are_absent(self):
        remaining = [relative for relative in RETIRED_MODULES if (PROJECT_ROOT / relative).exists()]
        self.assertEqual(remaining, [])

    def test_neutral_read_sequence_diagnostic_preserves_repeat_evidence(self):
        from learning_eval.tests.trace_diagnostics import analyze_read_sequence

        events = [
            {"event": "tool_started", "tool": "read_note", "tool_call_id": "a",
             "arguments": {"note_id": "n1", "token": "secret-value"}},
            {"event": "tool_finished", "tool_call_id": "a", "status": "success",
             "result_preview": '{"content_sha256":"same"}'},
            {"event": "tool_started", "tool": "read_note", "tool_call_id": "b",
             "arguments": {"note_id": "n1", "token": "secret-value"}},
            {"event": "tool_finished", "tool_call_id": "b", "status": "success",
             "result_preview": '{"content_sha256":"same"}'},
        ]

        rows = analyze_read_sequence("request", events)

        self.assertEqual(rows[1]["classification"], "suspected_duplicate")
        self.assertEqual(rows[1]["prior_event_id"], "request:E1")
        self.assertIn("[已隐去]", rows[0]["arguments"])
        self.assertNotIn("secret-value", rows[0]["arguments"])


if __name__ == "__main__":
    unittest.main()
