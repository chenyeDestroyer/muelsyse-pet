"""Agent Skill 激活、任务绑定与断点恢复的离线回归。"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_harness.jobs import JobConflict
from agent_core.coordination import TaskManager, manager_tools
from agent_core.results import task_outcomes
from agent_core.skill_registry import SkillRegistry
from agent_core.skill_runtime import SkillRuntime
from agent_core.tool_contracts import tool


PROJECT_ROOT = Path(__file__).resolve().parents[2]


@tool
def read_note(note_id: str) -> dict:
    """Offline fixture tool."""
    return {"note_id": note_id}


class _Durable:
    fresh_continuation = False

    def __init__(self, saved):
        self.saved = saved

    def load(self, key, default=None):
        return self.saved if key == "manager" else default

    def save(self, *args):
        return None


class _ClosedTask:
    """Synchronous test double: close the coroutine instead of scheduling it."""

    def __init__(self, coroutine):
        coroutine.close()

    def cancel(self):
        return True


def _finish_immediate(coroutine):
    """Run an async function known not to contain an await expression."""

    try:
        coroutine.send(None)
    except StopIteration as stopped:
        return stopped.value
    raise AssertionError("fixture coroutine unexpectedly suspended")


class SkillTaskBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.skills_root = self.root / "skills"
        shutil.copytree(PROJECT_ROOT / "skills", self.skills_root)
        self.events = []
        self.manager = TaskManager(self.root / "request", on_event=self.events.append)
        self.manager.skill_runtime = SkillRuntime(SkillRegistry(self.skills_root))

        async def runner(*args):
            return {"status": "completed", "summary": "ok", "errors": []}

        self.manager.runner = runner
        self.create_task = patch(
            "agent_core.coordination.asyncio.create_task", side_effect=_ClosedTask
        )
        self.create_task.start()

    def tearDown(self):
        self.create_task.stop()
        self.temp.cleanup()

    def _saved(self):
        return {
            "request_id": self.manager.request_id,
            "requirements": "fixture",
            "tasks": json.loads(json.dumps(self.manager.tasks)),
            "keys": dict(self.manager.keys),
            "turns": {},
            "skills": self.manager.skill_runtime.snapshot(),
        }

    def test_start_task_schema_has_optional_bounded_skill_id(self):
        tool = next(item for item in manager_tools(self.manager) if item.name == "start_task")
        schema = tool.get_input_schema()
        self.assertIn("skill_id", schema.model_fields)
        base = {
            "agent": "research",
            "task": "read",
            "key": "one",
            "expected_output": "return evidence",
        }
        schema.model_validate(base)
        with self.assertRaises(Exception):
            schema.model_validate({**base, "skill_id": "x" * 65})

    def test_skill_controls_only_exist_when_runtime_is_configured(self):
        names = {item.name for item in manager_tools(self.manager)}
        self.assertTrue({"activate_skill", "read_skill_resource"} <= names)
        plain = TaskManager(self.root / "plain")
        self.assertFalse(
            {"activate_skill", "read_skill_resource"}
            & {item.name for item in manager_tools(plain)}
        )

    def test_unactivated_skill_is_rejected_without_creating_task(self):
        with self.assertRaisesRegex(ValueError, "激活"):
            self.manager.start(
                "research", "read", "one", skill_id="learning-plan"
            )
        self.assertFalse(self.manager.tasks)

    def test_activated_skill_binding_is_pinned_and_reported(self):
        activation = self.manager.skill_runtime.activate("learning-plan", "plan request")
        receipt = self.manager.start(
            "research", "read", "one", skill_id="learning-plan"
        )
        item = self.manager.tasks[receipt["task_id"]]
        self.assertEqual(item["skill_id"], "learning-plan")
        self.assertEqual(item["skill_version"], activation["version"])
        self.assertEqual(item["skill_content_sha256"], activation["content_sha256"])
        outcome = task_outcomes(self.manager)[0]
        self.assertEqual(outcome["skill_id"], "learning-plan")
        self.assertEqual(outcome["skill_version"], activation["version"])
        self.assertEqual(outcome["skill_content_sha256"], activation["content_sha256"])
        started = next(event for event in self.events if event["event"] == "task_started")
        self.assertEqual(started["skill_id"], "learning-plan")

    def test_wrong_role_and_skill_rebinding_are_rejected(self):
        self.manager.skill_runtime.activate("learning-plan", "plan request")
        with self.assertRaisesRegex(ValueError, "角色"):
            self.manager.start(
                "practice", "practice", "wrong-role", skill_id="learning-plan"
            )
        first = self.manager.start(
            "research", "read", "same", skill_id="learning-plan"
        )
        self.manager.skill_runtime.activate("material-ingestion", "material request")
        with self.assertRaisesRegex(ValueError, "Skill"):
            self.manager.start(
                "research", "read", "same", skill_id="material-ingestion"
            )

    def test_tool_declared_by_role_but_not_skill_is_rejected(self):
        self.manager.tool_groups = {
            "research": [read_note],
            "learning": [],
            "practice": [],
        }
        self.manager.skill_runtime.activate("learning-plan", "plan request")
        with self.assertRaisesRegex(ValueError, "allowed-tools"):
            self.manager.start(
                "research",
                "read note",
                "wrong-tool",
                skill_id="learning-plan",
                tool_scope=[{"name": "read_note", "actions": []}],
            )
        self.assertFalse(self.manager.tasks)

    def test_legacy_task_without_skill_remains_supported(self):
        receipt = self.manager.start("research", "read", "legacy")
        item = self.manager.tasks[receipt["task_id"]]
        self.assertIsNone(item.get("skill_id"))

    def test_tools_activate_and_read_only_after_activation(self):
        tools = {item.name: item for item in manager_tools(self.manager)}
        activated = _finish_immediate(
            tools["activate_skill"].coroutine(
                skill_id="material-ingestion", reason="quality check"
            )
        )
        self.assertEqual(activated["skill_id"], "material-ingestion")
        resource = _finish_immediate(
            tools["read_skill_resource"].coroutine(
                skill_id="material-ingestion", path="references/quality-rules.md"
            )
        )
        self.assertIn("content", resource)
        self.assertTrue(any(event["event"] == "skill_activated" for event in self.events))
        self.assertTrue(any(event["event"] == "skill_resource_read" for event in self.events))

    def test_persist_and_restore_same_active_hash(self):
        self.manager.skill_runtime.activate("learning-plan", "resume")
        receipt = self.manager.start(
            "research", "read", "one", skill_id="learning-plan"
        )
        saved = self._saved()

        restored = TaskManager(self.root / "restored")
        restored.skill_runtime = SkillRuntime(SkillRegistry(self.skills_root))
        restored.restore_durable(_Durable(saved))
        self.assertEqual(restored.skill_runtime.active_ids(), ["learning-plan"])
        self.assertEqual(
            restored.tasks[receipt["task_id"]]["skill_content_sha256"],
            saved["skills"]["active_skills"]["learning-plan"]["content_sha256"],
        )

    def test_active_skill_drift_becomes_job_conflict_before_task_restore(self):
        self.manager.skill_runtime.activate("learning-plan", "resume")
        saved = self._saved()
        path = self.skills_root / "learning-plan" / "SKILL.md"
        path.write_text(path.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
        restored = TaskManager(self.root / "drifted")
        restored.skill_runtime = SkillRuntime(SkillRegistry(self.skills_root))
        with self.assertRaises(JobConflict):
            restored.restore_durable(_Durable(saved))
        self.assertFalse(restored.tasks)

    def test_inactive_skill_change_does_not_block_restore(self):
        self.manager.skill_runtime.activate("learning-plan", "resume")
        saved = self._saved()
        path = self.skills_root / "practice-feedback-loop" / "SKILL.md"
        path.write_text(path.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
        restored = TaskManager(self.root / "inactive-change")
        restored.skill_runtime = SkillRuntime(SkillRegistry(self.skills_root))
        restored.restore_durable(_Durable(saved))
        self.assertEqual(restored.skill_runtime.active_ids(), ["learning-plan"])


class RequestPipelineSkillFlagTests(unittest.TestCase):
    def test_pre_skill_configuration_only_resumes_with_skills_disabled(self):
        from agent_core.durable import compatible_configuration
        from companion_harness.request_pipeline import resume_skill_flag

        old = {"strategy": "sha", "character": "muelsyse", "protocol": 1}
        disabled = {**old, "skills_enabled": False, "skill_runtime_schema": 1}
        enabled = {**old, "skills_enabled": True, "skill_runtime_schema": 1}
        changed_strategy = {**disabled, "strategy": "other"}

        self.assertTrue(compatible_configuration(old, disabled))
        self.assertFalse(compatible_configuration(old, enabled))
        self.assertFalse(compatible_configuration(old, changed_strategy))
        legacy = SimpleNamespace(load=lambda key: old if key == "configuration" else None)
        modern = SimpleNamespace(load=lambda key: enabled if key == "configuration" else None)
        self.assertFalse(resume_skill_flag(legacy, True))
        self.assertTrue(resume_skill_flag(modern, True))

    def test_feature_flag_builds_or_disables_runtime_from_real_tool_names(self):
        from agent_core.skill_runtime import configure_skill_runtime

        names = {
            "knowledge_manage", "document_prepare", "document_outline",
            "document_read_sections", "document_page_source",
            "document_formula_read", "document_analysis_submit",
            "document_analysis_read", "read_attachment", "study_plan",
            "practice_records", "save_practice_note", "learning_progress",
        }
        fake_tools = [SimpleNamespace(name=name) for name in names]
        enabled = SimpleNamespace(tool_groups={"learning": fake_tools})
        catalog = configure_skill_runtime(
            enabled, skills_enabled=True, skills_root=PROJECT_ROOT / "skills"
        )
        self.assertIsInstance(enabled.skill_runtime, SkillRuntime)
        self.assertTrue(any(item["skill_id"] == "learning-plan" for item in catalog))

        disabled = SimpleNamespace(tool_groups={"learning": fake_tools})
        self.assertEqual(
            configure_skill_runtime(
                disabled, skills_enabled=False, skills_root=PROJECT_ROOT / "skills"
            ),
            [],
        )
        self.assertIsNone(disabled.skill_runtime)


if __name__ == "__main__":
    unittest.main()
