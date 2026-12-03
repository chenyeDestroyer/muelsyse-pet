"""Agent skill registry/runtime contract tests.

These tests intentionally import the implementation modules before they exist:
the first run is the required TDD red phase.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_core.skill_registry import (
    InvalidSkillError,
    SkillRegistry,
    SkillResourceError,
)
from agent_core.skill_runtime import (
    SkillActivationError,
    SkillBindingError,
    SkillDriftError,
    SkillRuntime,
)


def _write_skill(
    root: Path,
    skill_id: str,
    *,
    name: str | None = None,
    role: str = "learning",
    allowed_tools: str = "save_practice_note",
    body: str = "# Private instructions\nNever include this in the catalog.",
    extra_metadata: str = "",
) -> Path:
    skill_dir = root / skill_id
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "references").mkdir(exist_ok=True)
    (skill_dir / "references" / "guide.md").write_text("reference-v1", encoding="utf-8")
    frontmatter = (
        "---\n"
        f"name: {name or skill_id}\n"
        "description: Test skill for registry contracts.\n"
        "metadata:\n"
        '  muelsyse.version: "1"\n'
        f'  muelsyse.roles: "{role}"\n'
        f"{extra_metadata}"
        f"allowed-tools: {allowed_tools}\n"
        "---\n"
    )
    (skill_dir / "SKILL.md").write_text(frontmatter + body + "\n", encoding="utf-8")
    return skill_dir


class SkillRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        _write_skill(self.root, "alpha")
        _write_skill(self.root, "beta", role="practice", allowed_tools="practice_records")
        _write_skill(self.root, "gamma", role="research", allowed_tools="read_attachment")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_catalog_is_progressive_disclosure_without_body(self) -> None:
        registry = SkillRegistry(self.root)
        catalog = registry.catalog()
        self.assertEqual(["alpha", "beta", "gamma"], [item["skill_id"] for item in catalog])
        self.assertNotIn("instructions", catalog[0])
        self.assertNotIn("Private instructions", repr(catalog))

    def test_invalid_name_metadata_and_role_are_rejected(self) -> None:
        cases = (
            ("bad-name", {"name": "different-name"}),
            ("bad-metadata", {"extra_metadata": "  nested: [not-a-string]\n"}),
            ("bad-role", {"role": "untrusted_role"}),
        )
        for skill_id, kwargs in cases:
            with self.subTest(skill_id=skill_id):
                root = self.root / skill_id
                _write_skill(root, skill_id, **kwargs)
                with self.assertRaises(InvalidSkillError):
                    SkillRegistry(root).catalog()

    def test_registry_rejects_a_resolved_skill_root_outside_its_root(self) -> None:
        registry_root = self.root / "registry"
        registry_root.mkdir()
        skill_root = _write_skill(registry_root, "junction-skill")
        outside_root = self.root / "outside" / "junction-skill"
        original_resolve = Path.resolve

        def resolve_outside(path: Path, strict: bool = False) -> Path:
            if path == skill_root or skill_root in path.parents:
                return outside_root / path.relative_to(skill_root)
            return original_resolve(path, strict=strict)

        with patch.object(Path, "resolve", resolve_outside):
            with self.assertRaises(InvalidSkillError):
                SkillRegistry(registry_root).catalog()

    def test_definition_body_and_hash_use_one_package_byte_snapshot(self) -> None:
        registry = SkillRegistry(self.root)
        expected = registry.get("alpha")
        skill_file = self.root / "alpha" / "SKILL.md"
        original_read = SkillRegistry._read_text
        mutated = False

        def read_then_mutate(path: Path, *, resource: bool = False) -> str:
            nonlocal mutated
            content = original_read(path, resource=resource)
            if path == skill_file and not mutated:
                mutated = True
                skill_file.write_text(
                    content.replace("Private instructions", "Changed instructions"),
                    encoding="utf-8",
                )
            return content

        with patch.object(SkillRegistry, "_read_text", side_effect=read_then_mutate):
            observed = registry.get("alpha")
        self.assertEqual(expected.body, observed.body)
        self.assertEqual(expected.content_sha256, observed.content_sha256)

    def test_known_tools_can_be_injected_without_allowing_unknown_tools(self) -> None:
        root = self.root / "injected-tools"
        _write_skill(root, "custom", allowed_tools="custom_tool")
        with self.assertRaises(InvalidSkillError):
            SkillRegistry(root, known_tools={"save_practice_note"}).catalog()
        catalog = SkillRegistry(root, known_tools={"custom_tool"}).catalog()
        self.assertEqual(["custom"], [item["skill_id"] for item in catalog])

    def test_resource_requires_activation_and_blocks_traversal_and_absolute_paths(self) -> None:
        runtime = SkillRuntime(SkillRegistry(self.root))
        with self.assertRaises(SkillActivationError):
            runtime.read_resource("alpha", "references/guide.md")
        runtime.activate("alpha", "read its quality guide")
        self.assertEqual(
            "reference-v1",
            runtime.read_resource("alpha", "references/guide.md")["content"],
        )
        for unsafe in ("../beta/SKILL.md", str((self.root / "alpha" / "SKILL.md").resolve())):
            with self.subTest(unsafe=unsafe), self.assertRaises(SkillResourceError):
                runtime.read_resource("alpha", unsafe)

    def test_virtual_files_are_only_for_the_requested_active_skill(self) -> None:
        runtime = SkillRuntime(SkillRegistry(self.root))
        runtime.activate("alpha", "first workflow")
        runtime.activate("beta", "second workflow")
        files = runtime.virtual_files(["alpha"])
        self.assertTrue(files)
        self.assertTrue(all(path.startswith("/skills/project/alpha/") for path in files))
        self.assertTrue(all(set(value) == {"content", "encoding"} for value in files.values()))
        self.assertFalse(any("/beta/" in path for path in files))


class SkillRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        _write_skill(self.root, "alpha")
        _write_skill(self.root, "beta", role="practice", allowed_tools="practice_records")
        _write_skill(self.root, "gamma", role="research", allowed_tools="read_attachment")
        self.runtime = SkillRuntime(SkillRegistry(self.root))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_activation_is_idempotent_and_supports_three_skills(self) -> None:
        first = self.runtime.activate("alpha", "first reason")
        second = self.runtime.activate("alpha", "repeated reason")
        self.assertEqual(first, second)
        self.assertEqual(["alpha"], self.runtime.active_ids())
        self.runtime.activate("beta", "second skill")
        self.runtime.activate("gamma", "third skill")
        self.assertEqual(["alpha", "beta", "gamma"], self.runtime.active_ids())

    def test_role_and_tool_binding(self) -> None:
        self.runtime.activate("beta", "practice workflow")
        self.runtime.validate_task_binding(
            "beta", role="practice", tool_scope={"practice_records"}
        )
        with self.assertRaises(SkillBindingError):
            self.runtime.validate_task_binding(
                "beta", role="learning", tool_scope={"practice_records"}
            )
        with self.assertRaises(SkillBindingError):
            self.runtime.validate_task_binding(
                "beta", role="practice", tool_scope={"delete_everything"}
            )

    def test_snapshot_hash_detects_skill_drift(self) -> None:
        self.runtime.activate("alpha", "snapshot test")
        snapshot = self.runtime.snapshot()
        (self.root / "alpha" / "references" / "guide.md").write_text(
            "reference-v2", encoding="utf-8"
        )
        restored = SkillRuntime(SkillRegistry(self.root))
        with self.assertRaises(SkillDriftError):
            restored.restore_and_verify(snapshot)

    def test_old_or_empty_snapshot_restores_as_no_active_skills(self) -> None:
        self.runtime.activate("alpha", "will be cleared")
        for snapshot in ({}, {"legacy": "value"}, {"active_skills": {}}):
            with self.subTest(snapshot=snapshot):
                self.runtime.restore_and_verify(snapshot)
                self.assertEqual([], self.runtime.active_ids())
        with self.assertRaises(SkillDriftError):
            self.runtime.restore_and_verify({"active_skills": []})

    def test_active_skill_resource_read_rejects_current_content_drift(self) -> None:
        self.runtime.activate("alpha", "read stable resource")
        (self.root / "alpha" / "references" / "guide.md").write_text(
            "reference-v2", encoding="utf-8"
        )
        with self.assertRaises(SkillDriftError):
            self.runtime.read_resource("alpha", "references/guide.md")

    def test_versions_and_catalog_ids_are_stable_views(self) -> None:
        self.runtime.activate("beta", "stable views")
        self.assertEqual(["alpha", "beta", "gamma"], self.runtime.catalog_ids())
        versions = self.runtime.versions()
        self.assertEqual({"beta"}, set(versions))
        self.assertRegex(versions["beta"], r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
