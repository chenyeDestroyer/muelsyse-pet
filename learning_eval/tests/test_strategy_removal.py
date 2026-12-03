"""Regression tests for replacing runtime RSI with a fixed dialogue policy."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BASELINE_POLICY = {
    "teaching": "按学习者已有知识解释问题；先用生活例子，再介绍术语，给出少量步骤并检查理解。",
    "retrieval": "需要资料时先检索当前用户允许的笔记；依据实际检索结果回答并标明来源。资料不足时说明未知。",
    "expression": "保持当前角色的语气，清楚区分事实、推测和建议。尊重会话、角色与用户的记忆边界，未经授权不写入。",
}
BASELINE_SHA256 = "e90c9afb05672dd7f27f0c00c0ec2adb8faa485bf12272c1aa27c28399a5ceff"


def finish_immediate(coroutine):
    """Drive a fixture coroutine that is intentionally free of real async I/O."""
    try:
        coroutine.send(None)
    except StopIteration as stopped:
        return stopped.value
    coroutine.close()
    raise AssertionError("fixture coroutine unexpectedly suspended")


class StaticDialoguePolicyTests(unittest.TestCase):
    def test_snapshot_preserves_the_exact_active_baseline_and_identity(self):
        from agent_core.dialogue_policy import (
            DEFAULT_DIALOGUE_POLICY,
            dialogue_policy_hash,
            static_policy_snapshot,
            validate_dialogue_policy,
        )

        clean = validate_dialogue_policy(BASELINE_POLICY)
        snapshot = static_policy_snapshot()

        self.assertEqual(dict(DEFAULT_DIALOGUE_POLICY), BASELINE_POLICY)
        self.assertEqual(clean, BASELINE_POLICY)
        self.assertEqual(dialogue_policy_hash(clean), BASELINE_SHA256)
        self.assertEqual(snapshot, {
            "id": "v-" + BASELINE_SHA256,
            "sha256": BASELINE_SHA256,
            "policy": BASELINE_POLICY,
        })

    def test_default_and_returned_snapshots_cannot_mutate_global_policy(self):
        from agent_core.dialogue_policy import DEFAULT_DIALOGUE_POLICY, static_policy_snapshot

        with self.assertRaises(TypeError):
            DEFAULT_DIALOGUE_POLICY["teaching"] = "changed"

        first = static_policy_snapshot()
        first["policy"]["teaching"] = "changed"
        first["id"] = "changed"
        second = static_policy_snapshot()

        self.assertEqual(second["policy"], BASELINE_POLICY)
        self.assertEqual(second["id"], "v-" + BASELINE_SHA256)
        self.assertIsNot(first, second)
        self.assertIsNot(first["policy"], second["policy"])

    def test_validation_rejects_missing_extra_and_empty_policy_fields(self):
        from agent_core.dialogue_policy import validate_dialogue_policy

        with self.assertRaises(ValueError):
            validate_dialogue_policy({"teaching": "only one field"})
        with self.assertRaises(ValueError):
            validate_dialogue_policy({**BASELINE_POLICY, "supervisor": "not a static field"})
        with self.assertRaises(ValueError):
            validate_dialogue_policy({**BASELINE_POLICY, "teaching": "  "})

    def test_request_pipeline_has_no_rsi_store_dependency(self):
        source = (PROJECT_ROOT / "companion_harness" / "request_pipeline.py").read_text(encoding="utf-8")

        self.assertNotIn("StrategyStore", source)
        self.assertIsNone(re.search(r"from\s+\.rsi(?:\s|\.|\s+import)", source))

    def test_request_pipeline_returns_static_shape_without_creating_rsi_storage(self):
        from companion_harness.request_pipeline import strategy_snapshot

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = strategy_snapshot(root)

            self.assertEqual(snapshot["id"], "v-" + BASELINE_SHA256)
            self.assertEqual(snapshot["sha256"], BASELINE_SHA256)
            self.assertEqual(snapshot["policy"], BASELINE_POLICY)
            self.assertFalse((root / "rsi").exists())


class RequestAccountingWithoutReplaySnapshotTests(unittest.TestCase):
    def test_normal_request_keeps_usage_and_result_without_pre_snapshot_attempt(self):
        from agent_core.results import execution_result
        from companion_harness.request_accounting import account_request

        events = []
        snapshot_attempts = []

        fake_rsi = ModuleType("companion_harness.rsi")
        fake_rsi.__path__ = []
        fake_pre_snapshot = ModuleType("companion_harness.rsi.pre_snapshot")

        def reject_snapshot_attempt(*args, **kwargs):
            snapshot_attempts.append((args, kwargs))
            raise RuntimeError("normal requests must not capture RSI replay state")

        fake_pre_snapshot.capture_pre_state = reject_snapshot_attempt

        class Conversation:
            def save_delivery_metadata(self, *args, **kwargs):
                return None

        @account_request
        async def request(workspace, question, *, emit=None, message_id=None):
            emit("trace", {"event": "fixture_request"})
            return execution_result("ok")

        with tempfile.TemporaryDirectory() as temp:
            workspace = SimpleNamespace(
                root=Path(temp),
                thread_id="thread-one",
                conversation=Conversation(),
            )
            with patch.dict(sys.modules, {
                "companion_harness.rsi": fake_rsi,
                "companion_harness.rsi.pre_snapshot": fake_pre_snapshot,
            }):
                result = finish_immediate(request(
                    workspace,
                    "hello",
                    emit=lambda kind, data: events.append((kind, data)),
                ))
            folder = workspace.root / "requests" / result["request_id"]

            self.assertTrue((folder / "usage.jsonl").is_file())
            self.assertTrue((folder / "result.json").is_file())
            self.assertFalse((folder / "pre_state.json").exists())
            self.assertEqual(snapshot_attempts, [])
            self.assertNotIn(
                "pre_snapshot_failed",
                [data.get("event") for kind, data in events if kind == "trace"],
            )
            saved = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "completed")
            self.assertEqual(saved["usage"]["request_id"], result["request_id"])


if __name__ == "__main__":
    unittest.main()
