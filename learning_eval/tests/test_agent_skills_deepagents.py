"""Deep Agents Skill virtual-file integration without a real model call."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deepagents.middleware.filesystem import _check_fs_permission
from langchain_core.messages import AIMessage, HumanMessage

from agent_core.agents import ScopedTools, _skill_graph_payload, make_runner
from agent_core.skill_registry import SkillRegistry
from agent_core.skill_runtime import SkillRuntime


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _finish_immediate(coroutine):
    """Drive fixture coroutines whose awaited fakes never suspend."""
    try:
        coroutine.send(None)
    except StopIteration as stopped:
        return stopped.value
    raise AssertionError("fixture coroutine unexpectedly suspended")


class _ImmediateTimeout:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class DeepAgentSkillPayloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name) / "skills"
        shutil.copytree(PROJECT_ROOT / "skills", root)
        self.events = []
        self.manager = SimpleNamespace(
            skill_runtime=SkillRuntime(SkillRegistry(root)),
            tasks={},
            log=lambda event, **data: self.events.append({"event": event, **data}),
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_bound_child_gets_only_its_pinned_skill(self):
        self.manager.skill_runtime.activate("learning-plan", "plan task")
        factory, initial = _skill_graph_payload(
            self.manager, ["learning-plan"], pin=True
        )

        self.assertEqual(factory["skills"], ["/skills/project/"])
        self.assertNotIn("pinned_skills", factory)
        self.assertEqual(initial["pinned_skills"], ["learning-plan"])
        self.assertTrue(initial["files"])
        self.assertTrue(
            all(path.startswith("/skills/project/learning-plan/") for path in initial["files"])
        )
        rules = factory["permissions"]
        self.assertEqual(
            _check_fs_permission(rules, "read", "/skills/project/learning-plan/SKILL.md"),
            "allow",
        )
        self.assertEqual(
            _check_fs_permission(rules, "read", "/skills/project/material-ingestion/SKILL.md"),
            "deny",
        )
        self.assertEqual(_check_fs_permission(rules, "read", "/etc/passwd"), "deny")
        self.assertEqual(
            _check_fs_permission(rules, "write", "/skills/project/learning-plan/new.md"),
            "deny",
        )

    def test_unbound_or_disabled_runtime_has_no_skill_graph_fields(self):
        self.assertEqual(_skill_graph_payload(self.manager, [], pin=True), ({}, {}))
        with self.assertRaisesRegex(ValueError, "激活"):
            _skill_graph_payload(self.manager, ["learning-plan"], pin=True)
        self.manager.skill_runtime = None
        self.assertEqual(
            _skill_graph_payload(self.manager, ["learning-plan"], pin=True),
            ({}, {}),
        )

    def test_single_catalog_is_unpinned_and_read_only(self):
        ids = self.manager.skill_runtime.catalog_ids()
        factory, initial = _skill_graph_payload(self.manager, ids, pin=False)
        self.assertEqual(factory["skills"], ["/skills/project/"])
        self.assertNotIn("pinned_skills", initial)
        self.assertEqual(
            {path.split("/")[3] for path in initial["files"]}, set(ids)
        )
        self.assertEqual(
            _check_fs_permission(
                factory["permissions"], "read", "/skills/project/practice-feedback-loop/SKILL.md"
            ),
            "allow",
        )
        self.assertEqual(
            _check_fs_permission(factory["permissions"], "read", "/large_tool_results/x"),
            "deny",
        )

    def test_scoped_tools_auto_activates_single_skill_and_blocks_escape(self):
        scope = ScopedTools([], self.manager, None, actor="single")
        scope.enable_skill_files(self.manager.skill_runtime.catalog_ids(), catalog=True)
        receipt = scope.authorize_skill_read(
            "/skills/project/learning-plan/SKILL.md"
        )
        self.assertEqual(receipt["skill_id"], "learning-plan")
        self.assertEqual(self.manager.skill_runtime.active_ids(), ["learning-plan"])
        self.assertTrue(any(item["event"] == "skill_activated" for item in self.events))

        resource = scope.authorize_skill_read(
            "/skills/project/learning-plan/SKILL.md"
        )
        self.assertEqual(resource["path"], "SKILL.md")
        with self.assertRaisesRegex(ValueError, "允许"):
            scope.authorize_skill_read("/etc/passwd")
        with self.assertRaisesRegex(ValueError, "允许"):
            scope.authorize_skill_read(
                "/skills/project/not-registered/SKILL.md"
            )

    def test_bound_scope_cannot_read_another_skill(self):
        self.manager.skill_runtime.activate("learning-plan", "plan task")
        scope = ScopedTools([], self.manager, "task-one")
        scope.enable_skill_files(["learning-plan"])
        self.assertEqual(
            scope.authorize_skill_read(
                "/skills/project/learning-plan/SKILL.md"
            )["skill_id"],
            "learning-plan",
        )
        with self.assertRaisesRegex(ValueError, "允许"):
            scope.authorize_skill_read(
                "/skills/project/material-ingestion/SKILL.md"
            )

    def test_adaptive_menu_keeps_read_file_visible_for_enabled_skills(self):
        scope = ScopedTools([], self.manager, None, actor="single")
        scope.menu = SimpleNamespace(active=set())
        scope.enable_skill_files(self.manager.skill_runtime.catalog_ids(), catalog=True)
        self.assertIn("read_file", scope.allowed)
        self.assertIn("read_file", scope.menu.active)

    def test_single_activation_rejects_disk_drift_after_virtual_snapshot(self):
        ids = self.manager.skill_runtime.catalog_ids()
        _skill_graph_payload(self.manager, ids, pin=False)
        path = self.manager.skill_runtime.registry.root / "learning-plan" / "SKILL.md"
        path.write_text(path.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
        scope = ScopedTools([], self.manager, None, actor="single")
        scope.enable_skill_files(ids, catalog=True)
        with self.assertRaisesRegex(ValueError, "漂移"):
            scope.authorize_skill_read("/skills/project/learning-plan/SKILL.md")

    def test_real_child_runner_passes_factory_and_invoke_fields_in_correct_places(self):
        activation = self.manager.skill_runtime.activate("learning-plan", "plan task")
        task_id = "task-skill"
        self.manager.tasks = {
            task_id: {
                "task_id": task_id,
                "agent": "research",
                "task": "read current plan",
                "expected_output": "return current plan",
                "tool_scope": [],
                "skill_id": "learning-plan",
                "skill_version": activation["version"],
                "skill_content_sha256": activation["content_sha256"],
            }
        }
        self.manager.task_turns = {}
        self.manager.turn = None
        self.manager.specialist_max_decisions = 2

        self.manager.context = None
        captured = {}

        class FakeGraph:
            async def ainvoke(inner_self, initial, config=None):
                captured["initial"] = initial
                captured["config"] = config
                return {"messages": [AIMessage(content="done")]}

        def fake_create(**kwargs):
            captured["factory"] = kwargs
            return FakeGraph()

        groups = {role: [] for role in ("research", "practice", "learning")}
        with patch("agent_core.tool_catalog.build_tool_catalog", return_value=groups), patch(
            "agent_core.tool_catalog.task_tools", side_effect=lambda tools, *_: tools
        ), patch("agent_core.tool_catalog.turn_tools", side_effect=lambda tools, *_: tools), patch(
            "agent_core.agents.create_deep_agent", side_effect=fake_create
        ):
            runner = make_runner(object(), SimpleNamespace(), self.manager)
            _finish_immediate(runner("research", "read current plan", task_id))

        self.assertEqual(captured["factory"]["skills"], ["/skills/project/"])
        self.assertNotIn("pinned_skills", captured["factory"])
        self.assertEqual(captured["initial"]["pinned_skills"], ["learning-plan"])
        self.assertTrue(
            all(path.startswith("/skills/project/learning-plan/")
                for path in captured["initial"]["files"])
        )

    def test_real_single_runner_exposes_catalog_without_pinning(self):
        from agent_core.single import _run_single

        manager = SimpleNamespace(
            skill_runtime=self.manager.skill_runtime,
            business_tools=[],
            turn=SimpleNamespace(message_id="message-one"),
            workspace=SimpleNamespace(),
            system_prompt="single",
            context=None,
            reference_context="",
            tool_visibility="all",
            
            overall_timeout=10,
            log=lambda *args, **kwargs: None,
            tasks={},
        )
        captured = {}

        class FakeGraph:
            async def ainvoke(inner_self, initial, config=None):
                captured["initial"] = initial
                return {"messages": [AIMessage(content="answer")]}

        def fake_create(**kwargs):
            captured["factory"] = kwargs
            return FakeGraph()

        with patch("agent_core.single.create_deep_agent", side_effect=fake_create), patch(
            "agent_core.single.turn_tools", create=True
        ), patch("agent_core.single.state_message", return_value=HumanMessage(content="state")), patch(
            "agent_core.single.pending_progress", return_value=([], [])
        ), patch("agent_core.single.document_issue", return_value=""), patch(
            "agent_core.single.unresolved_errors", return_value=[]
        ), patch("agent_core.single.asyncio.timeout", side_effect=lambda *_: _ImmediateTimeout()):
            # _run_single imports turn_tools inside the function, so patch its source module.
            with patch("agent_core.tool_catalog.turn_tools", side_effect=lambda tools, *_: tools):
                _finish_immediate(_run_single(object(), manager, "hello", max_decisions=2))

        self.assertEqual(captured["factory"]["skills"], ["/skills/project/"])
        self.assertNotIn("pinned_skills", captured["factory"])
        self.assertNotIn("pinned_skills", captured["initial"])
        self.assertEqual(
            {path.split("/")[3] for path in captured["initial"]["files"]},
            set(self.manager.skill_runtime.catalog_ids()),
        )


if __name__ == "__main__":
    unittest.main()
