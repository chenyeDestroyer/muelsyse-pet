from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from learning_eval.paired_metrics import ablation_metrics, budget_from_calibration, finish_batch


def clean(case, arm, tokens):
    return dict(case_id=case, arm=arm, end_to_end=True, total_tokens=tokens, usage_complete=True,
                trace=dict(attempts=1, repeated_calls=0, invalid_calls=0, known_unparseable_tool_proposals=0,
                           dispatch_errors=0, no_progress_events=0, repeated_failed_calls=0,
                           same_write_arguments_new_key=0, unsuccessful_calls=0))


class PairedMetricsTests(unittest.TestCase):
    def test_calibration_excludes_unclean_whole_trial_and_rounds_up(self):
        rows = [clean("a", "single", 12), clean("a", "multi", 13),
                clean("b", "single", 2000), clean("b", "multi", 11)]
        rows[2]["trace"]["repeated_calls"] = 1
        value = budget_from_calibration(rows, ["a","b"], "m", "s")
        self.assertEqual(value["max_total_tokens"], 20)
        self.assertEqual(len(value["excluded"]), 1)
        with self.assertRaises(ValueError):
            budget_from_calibration(rows[:-1], ["a","b"], "m", "s")

    def test_missing_runs_and_wrong_selection_denominators(self):
        rows = [dict(arm="one", case_id="a", end_to_end=True, measurement_valid=True,
                     prompt_tokens=300, model_calls=3, wrong_tools=1, tool_selections=2),
                dict(arm="one", case_id="b", end_to_end=False, measurement_valid=True,
                     prompt_tokens=500, model_calls=1, wrong_tools=0, tool_selections=0)]
        with TemporaryDirectory() as tmp:
            report = finish_batch("tools", ["a","b","c"], rows, Path(tmp), source_id="v", model="m")
        arm = report["groups"]["tools"]["one"]
        self.assertEqual(arm["end_to_end"]["value"], 1 / 3)
        self.assertEqual(arm["mean_prompt_tokens"]["value"], 200)
        self.assertEqual(arm["wrong_tool_rate"]["value"], .5)
        self.assertEqual(report["groups"]["tools"]["all25"]["unknown"], 3)
        self.assertIsNone(ablation_metrics("tools", [])["wrong_tool_rate"]["value"])


class CloudEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_billed_episode_checks_the_actual_llm_child(self):
        from learning_eval.paired_trial import confirm_cloud_trace
        identifier = uuid4()
        client = Mock()
        client.read_run.return_value = SimpleNamespace(id=identifier, url="https://example.invalid/trace")
        client.list_runs.return_value = [SimpleNamespace(total_tokens=18, prompt_tokens=12)]
        row = await confirm_cloud_trace(client, identifier, True)
        self.assertEqual(row.id, identifier)
        self.assertEqual(client.list_runs.call_args.kwargs["trace_id"], identifier)
        self.assertEqual(client.list_runs.call_args.kwargs["run_type"], "llm")
