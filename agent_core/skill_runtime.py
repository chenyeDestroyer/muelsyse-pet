"""Per-request activation, binding and recovery checks for Agent Skills."""

from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from typing import Iterable, Sequence

from .skill_registry import (
    SkillDefinition,
    SkillNotFoundError,
    SkillRegistry,
    SkillVersionMismatchError,
)


class SkillRuntimeError(ValueError):
    """Base class for errors in the per-request Skill lifecycle."""


class SkillActivationError(SkillRuntimeError):
    """A Skill cannot be activated or used in the current request."""


class SkillActivationRejected(SkillActivationError):
    """A known precondition prevented activation, the requested resource read, or task registration."""

    def __init__(self, code, message, active):
        super().__init__(message)
        self.code = code
        self.active = list(active)

    def as_tool_error(self):
        from companion_harness.document_errors import error_feedback
        return error_feedback({
            "code": self.code, "field": "skill_id", "category": "rejected",
            "message": str(self), "active_skill_ids": self.active,
        }, execution_state="not_started")


class SkillBindingError(SkillRuntimeError):
    """A task role or tool request exceeds the activated Skill declaration."""

    def __init__(self, message, *, field="tool_scope", allowed=()):
        super().__init__(message)
        self.field = field
        self.allowed = list(allowed)

    def as_tool_error(self):
        from companion_harness.document_errors import error_feedback
        return error_feedback({
            "code": "skill_binding_invalid", "category": "rejected", "field": self.field,
            "allowed_by_skill": self.allowed,
            "message": "任务尚未登记。核对已激活 Skill 的角色和工具声明；普通任务可省略可选 skill_id。"
                       "重新委派仍须符合原请求授权及角色工具范围。",
        }, execution_state="not_started")


class SkillDriftError(SkillRuntimeError):
    """A restored request refers to Skill content that has since changed."""


class SkillRuntime:
    """Hold activated project Skills for one request."""



    def __init__(self, registry: SkillRegistry):
        self.registry = registry
        self._active: OrderedDict[str, dict] = OrderedDict()

    def catalog_prompt(self) -> str:
        """Render only selection metadata, never full Skill instructions."""

        lines = ["可按需激活以下项目 Skill："]
        for item in self.registry.catalog():
            lines.append(
                f"- {item['skill_id']} (v{item['version']}): {item['description']}"
            )
        return "\n".join(lines)

    def activate(
        self,
        skill_id: str,
        reason: str = "",
        *,
        expected_hash: str | None = None,
    ) -> dict:
        """Activate a Skill idempotently and return its full instructions."""

        if skill_id in self._active:
            if expected_hash and self._active[skill_id]["content_sha256"] != expected_hash:
                raise SkillDriftError(f"Skill 内容已漂移：{skill_id}")
            return dict(self._active[skill_id])
        try:
            definition = self.registry.get(skill_id)
        except SkillNotFoundError as error:
            raise SkillActivationRejected("skill_not_found", "目录没有匹配的 Skill。请使用本轮目录中的 skill_id。",
                                          self._active) from error
        if expected_hash and definition.content_sha256 != expected_hash:
            raise SkillDriftError(f"Skill 内容已漂移：{skill_id}")
        receipt = {
            "skill_id": definition.skill_id,
            "version": definition.version,
            "content_sha256": definition.content_sha256,
            "roles": list(definition.roles),
            "allowed_tools": list(definition.allowed_tools),
            "instructions": definition.body,
            "reason": str(reason).strip(),
            "activated_step": max((r["activated_step"] for r in self._active.values()), default=0) + 1,
        }
        self._active[skill_id] = receipt
        return dict(receipt)

    def read_resource(self, skill_id: str, path: str) -> dict:
        """Read a resource only after its owning Skill has been activated."""

        if skill_id not in self._active:
            raise SkillActivationRejected("skill_not_active", "读取资源前须先激活所属 Skill。",
                                          self._active)
        try:
            content = self.registry.read_resource(
                skill_id,
                path,
                expected_hash=self._active[skill_id]["content_sha256"],
            )
        except SkillVersionMismatchError as error:
            raise SkillDriftError(f"Skill 内容已漂移：{skill_id}") from error
        return {
            "skill_id": skill_id,
            "path": path,
            "content": content,
            "encoding": "utf-8",
            "content_sha256": sha256(content.encode("utf-8")).hexdigest(),
        }

    def validate_task_binding(
        self,
        skill_id: str,
        role: str,
        tool_scope: Iterable[object] | None,
    ) -> dict:
        """Validate Skill declarations without replacing later permission checks."""

        if skill_id not in self._active:
            raise SkillActivationRejected("skill_not_active", "任务尚未登记。绑定前须先用 activate_skill"
                                          " 激活目录中的 Skill；普通任务也可省略 skill_id。", self._active)
        definition = self.registry.get(skill_id)
        receipt = self._active[skill_id]
        if definition.content_sha256 != receipt["content_sha256"]:
            raise SkillDriftError(f"Skill 内容已漂移：{skill_id}")
        if role not in receipt["roles"]:
            raise SkillBindingError(
                f"角色 {role!r} 不在 Skill {skill_id!r} 的声明角色中。",
                field="agent", allowed=receipt["roles"],
            )
        tools = self._tool_names(tool_scope)
        undeclared = sorted(tools.difference(receipt["allowed_tools"]))
        if receipt["allowed_tools"] and undeclared:
            raise SkillBindingError(
                f"工具 {undeclared!r} 不在 Skill {skill_id!r} 的 allowed-tools 中。",
                allowed=receipt["allowed_tools"],
            )
        return {
            "skill_id": skill_id,
            "role": role,
            "tools": sorted(tools),
            "version": receipt["version"],
            "content_sha256": receipt["content_sha256"],
        }

    def snapshot(self) -> dict:
        """Return the active versions needed for safe checkpoint recovery."""

        return {
            "active_skills": {
                skill_id: {
                    "version": receipt["version"],
                    "content_sha256": receipt["content_sha256"],
                    "activated_step": receipt["activated_step"],
                    "reason": receipt["reason"],
                }
                for skill_id, receipt in self._active.items()
            }
        }

    def restore_and_verify(self, snapshot: dict) -> None:
        """Restore only when every referenced package still has the same hash."""

        if not isinstance(snapshot, dict):
            raise SkillDriftError("Skill 快照格式非法。")
        saved = snapshot.get("active_skills", {})
        if not isinstance(saved, dict):
            raise SkillDriftError("Skill 快照格式非法。")
        ordered: list[tuple[str, dict, SkillDefinition]] = []
        for skill_id, state in saved.items():
            if not isinstance(state, dict):
                raise SkillDriftError(f"Skill 快照条目非法：{skill_id}")
            try:
                if hasattr(self.registry, "pin"):
                    self.registry.pin(skill_id, state.get("content_sha256"), state.get("version"))
                definition = self.registry.get(skill_id)
            except Exception as error:
                raise SkillDriftError(f"恢复失败，Skill 已缺失：{skill_id}") from error
            if (
                state.get("content_sha256") != definition.content_sha256
                or state.get("version") != definition.version
            ):
                raise SkillDriftError(f"恢复失败，Skill 内容或版本已漂移：{skill_id}")
            step = state.get("activated_step")
            if not isinstance(step, int) or step < 1:
                raise SkillDriftError(f"Skill 激活顺序非法：{skill_id}")
            ordered.append((skill_id, state, definition))

        ordered.sort(key=lambda item: item[1]["activated_step"])
        if len({state["activated_step"] for _, state, _ in ordered}) != len(ordered):
            raise SkillDriftError("Skill 激活顺序重复。")

        restored: OrderedDict[str, dict] = OrderedDict()
        for skill_id, state, definition in ordered:
            restored[skill_id] = {
                "skill_id": skill_id,
                "version": definition.version,
                "content_sha256": definition.content_sha256,
                "roles": list(definition.roles),
                "allowed_tools": list(definition.allowed_tools),
                "instructions": definition.body,
                "reason": str(state.get("reason", "")),
                "activated_step": state["activated_step"],
            }
        self._active = restored

    def active_ids(self) -> list[str]:
        return list(self._active)

    def versions(self) -> dict[str, str]:
        return {
            skill_id: receipt["content_sha256"]
            for skill_id, receipt in self._active.items()
        }

    def catalog_ids(self) -> list[str]:
        return [item["skill_id"] for item in self.registry.catalog()]

    def virtual_files(self, skill_ids: Sequence[str]) -> dict[str, dict]:
        requested = [skill_ids] if isinstance(skill_ids, str) else list(skill_ids)
        expected = {
            skill_id: self._active[skill_id]["content_sha256"]
            for skill_id in requested
            if skill_id in self._active
        }
        try:
            return self.registry.virtual_files(
                requested, expected_versions=expected
            )
        except SkillVersionMismatchError as error:
            raise SkillDriftError("虚拟 Skill 文件与已激活版本不一致。") from error

    @staticmethod
    def _tool_names(tool_scope: Iterable[object] | None) -> set[str]:
        names: set[str] = set()
        for item in tool_scope or ():
            if isinstance(item, str):
                name = item
            elif isinstance(item, dict):
                name = item.get("name")
            else:
                name = getattr(item, "name", None)
            if not isinstance(name, str) or not name:
                raise SkillBindingError("tool_scope 必须由工具名或带 name 的授权项组成。")
            names.add(name)
        return names


def configure_skill_runtime(
    manager,
    *,
    skills_enabled: bool = True,
    skills_root: Path | None = None,
) -> list[dict]:
    """Build one request-local runtime from the tools actually configured.

    This helper intentionally runs after the single- or multi-Agent tool catalog
    has been assembled.  A Skill may organize those tools, but cannot make an
    absent tool appear or widen a role's permissions.
    """

    if not skills_enabled:
        manager.skill_runtime = None
        return []
    groups = getattr(manager, "business_groups", None)
    if groups is None:
        groups = getattr(manager, "tool_groups", {})
    known_tools = {
        item.name
        for group in groups.values()
        for item in group
        if isinstance(getattr(item, "name", None), str)
    }
    root = Path(skills_root or Path(__file__).resolve().parents[1] / "skills")
    workspace = getattr(manager, 'workspace', None)
    if workspace is not None and skills_root is None:
        from .project_skills import ProjectSkills
        registry = ProjectSkills(workspace, root, known_tools=known_tools)
    else:
        registry = SkillRegistry(root, known_tools=known_tools)
    runtime = SkillRuntime(registry)
    catalog = runtime.registry.catalog()
    manager.skill_runtime = runtime
    return catalog
