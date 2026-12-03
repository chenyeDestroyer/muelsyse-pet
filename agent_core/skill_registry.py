"""Validated, read-only registry for project Agent Skills.

The registry owns package parsing and path safety.  It deliberately exposes a
small catalog without instructions; callers must explicitly load a skill before
using its body.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from typing import Iterable, Sequence

import yaml

from .roles import ROLE_SPECS
from .tool_policy import DERIVED_TOOLS, READ_ACTIONS, READ_TOOLS, WRITE_TOOLS


_SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_MAX_SKILL_FILE_BYTES = 256 * 1024
_MAX_PACKAGE_BYTES = 1024 * 1024


class SkillRegistryError(ValueError):
    """Base error for an invalid or unavailable Skill package."""


class InvalidSkillError(SkillRegistryError):
    """A Skill package does not satisfy the project contract."""

    def as_tool_error(self):
        from companion_harness.document_errors import error_feedback
        return error_feedback({"code":"invalid_skill", "category":"rejected", "message":str(self)},
                              execution_state="not_started")


class SkillNotFoundError(SkillRegistryError):
    """The requested Skill is not present in the fixed registry root."""


class SkillResourceError(SkillRegistryError):
    """A Skill resource path is unsafe, missing, or unreadable."""


class SkillVersionMismatchError(SkillResourceError):
    """The package snapshot no longer matches a caller's pinned version."""


@dataclass(frozen=True)
class SkillDefinition:
    skill_id: str
    description: str
    version: str
    roles: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    body: str
    root: Path
    content_sha256: str


@dataclass(frozen=True)
class _SkillEntry:
    definition: SkillDefinition
    files: tuple[tuple[str, bytes], ...]


def _known_tool_names() -> set[str]:
    """Return names declared by the role and runtime tool-policy catalogs."""

    names = {
        name
        for spec in ROLE_SPECS.values()
        for name in spec.get("tools", ())
        if isinstance(name, str)
    }
    names.update(READ_TOOLS)
    names.update(WRITE_TOOLS)
    names.update(DERIVED_TOOLS)
    names.update(READ_ACTIONS)
    return names


class SkillRegistry:
    """Scan and validate the immediate Skill directories below ``root``."""

    def __init__(self, root: Path, *, known_tools: Iterable[str] | None = None):
        self.root = Path(root).resolve()
        supplied = _known_tool_names() if known_tools is None else set(known_tools)
        if any(not isinstance(name, str) or not _TOOL_NAME.fullmatch(name) for name in supplied):
            raise InvalidSkillError("known_tools 必须只包含合法工具名。")
        self.known_tools = frozenset(supplied)

    def catalog(self) -> list[dict]:
        """Return stable selection metadata without disclosing instructions."""

        return [
            {
                "skill_id": definition.skill_id,
                "name": definition.skill_id,
                "description": definition.description,
                "version": definition.version,
                "roles": list(definition.roles),
                "allowed_tools": list(definition.allowed_tools),
                "content_sha256": definition.content_sha256,
            }
            for definition in self._definitions()
        ]

    def get(self, skill_id: str) -> SkillDefinition:
        """Load one current definition by its exact package identifier."""

        return self._get_entry(skill_id).definition

    def read_resource(
        self,
        skill_id: str,
        relative_path: str,
        *,
        expected_hash: str | None = None,
    ) -> str:
        """Read one UTF-8 file while keeping access inside that Skill root."""

        entry = self._get_entry(skill_id)
        self._verify_expected_hash(entry, expected_hash)
        key = self._resource_key(relative_path)
        files = dict(entry.files)
        if key not in files:
            raise SkillResourceError(f"Skill 资源不存在：{relative_path!r}")
        return self._decode_bytes(files[key], entry.definition.root / key, resource=True)

    def virtual_files(
        self,
        skill_ids: Sequence[str],
        *,
        expected_versions: dict[str, str] | None = None,
    ) -> dict[str, dict]:
        """Build StateBackend files for exactly the requested Skill packages."""

        if isinstance(skill_ids, str):
            requested = [skill_ids]
        else:
            requested = list(skill_ids)
        if len(requested) != len(set(requested)):
            raise SkillResourceError("虚拟 Skill 列表不能包含重复 id。")

        result: dict[str, dict] = {}
        for skill_id in requested:
            entry = self._get_entry(skill_id)
            self._verify_expected_hash(entry, (expected_versions or {}).get(skill_id))
            for relative, content in entry.files:
                virtual_path = f"/skills/project/{skill_id}/{relative}"
                result[virtual_path] = {
                    "content": self._decode_bytes(
                        content, entry.definition.root / relative, resource=True
                    ),
                    "encoding": "utf-8",
                }
        return result

    def signature(self) -> dict[str, str]:
        """Return the current content hash for every valid package."""

        return {
            definition.skill_id: definition.content_sha256
            for definition in self._definitions()
        }

    def _definitions(self) -> list[SkillDefinition]:
        return [entry.definition for entry in self._entries()]

    def _entries(self) -> list[_SkillEntry]:
        if not self.root.is_dir():
            return []
        entries = [
            self._load_directory(path)
            for path in sorted(self.root.iterdir(), key=lambda item: item.name)
            if path.is_dir()
        ]
        ids = [entry.definition.skill_id for entry in entries]
        if len(ids) != len(set(ids)):
            raise InvalidSkillError("Skill id 重复。")
        return entries

    def _get_entry(self, skill_id: str) -> _SkillEntry:
        if not isinstance(skill_id, str) or not _SKILL_NAME.fullmatch(skill_id):
            raise SkillNotFoundError(f"非法 Skill id：{skill_id!r}")
        for entry in self._entries():
            if entry.definition.skill_id == skill_id:
                return entry
        raise SkillNotFoundError(f"未找到 Skill：{skill_id}")

    def _load_directory(self, skill_root: Path) -> _SkillEntry:
        if self._is_reparse_point(skill_root):
            raise InvalidSkillError(f"Skill 目录不能是链接或 reparse point：{skill_root.name}")
        try:
            resolved_root = skill_root.resolve(strict=True)
            resolved_root.relative_to(self.root)
        except (OSError, RuntimeError, ValueError) as error:
            raise InvalidSkillError(f"Skill 目录越出固定 registry root：{skill_root.name}") from error
        if resolved_root.parent != self.root:
            raise InvalidSkillError(f"Skill 必须是 registry root 的直接子目录：{skill_root.name}")

        files = self._snapshot_package(skill_root, resolved_root)
        file_map = dict(files)
        if "SKILL.md" not in file_map:
            raise InvalidSkillError(f"Skill 缺少 SKILL.md：{skill_root.name}")

        raw = self._decode_bytes(file_map["SKILL.md"], resolved_root / "SKILL.md")
        metadata, body = self._parse_frontmatter(raw, skill_root.name)
        name = metadata.get("name")
        if not isinstance(name, str) or not _SKILL_NAME.fullmatch(name) or len(name) > 64:
            raise InvalidSkillError(f"Skill name 格式非法：{name!r}")
        if name != skill_root.name:
            raise InvalidSkillError(
                f"Skill name 必须与目录一致：目录 {skill_root.name!r}，name {name!r}"
            )

        description = metadata.get("description")
        if not isinstance(description, str) or not description.strip():
            raise InvalidSkillError(f"Skill description 不能为空：{name}")
        description = description.strip()
        if len(description) > 1024:
            raise InvalidSkillError(f"Skill description 过长：{name}")

        extension = metadata.get("metadata")
        if not isinstance(extension, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in extension.items()
        ):
            raise InvalidSkillError(f"Skill metadata 必须是 string 到 string 的映射：{name}")
        version = extension.get("muelsyse.version", "").strip()
        role_text = extension.get("muelsyse.roles", "")
        if not version:
            raise InvalidSkillError(f"Skill 缺少字符串 metadata.muelsyse.version：{name}")
        roles = self._parse_roles(name, role_text)
        allowed_tools = self._parse_allowed_tools(name, metadata.get("allowed-tools"))

        return _SkillEntry(
            definition=SkillDefinition(
                skill_id=name,
                description=description,
                version=version,
                roles=roles,
                allowed_tools=allowed_tools,
                body=body,
                root=resolved_root,
                content_sha256=self._snapshot_hash(files),
            ),
            files=files,
        )

    @staticmethod
    def _parse_frontmatter(raw: str, directory_name: str) -> tuple[dict, str]:
        lines = raw.splitlines()
        if not lines or lines[0] != "---":
            raise InvalidSkillError(f"SKILL.md 必须以 YAML frontmatter 开始：{directory_name}")
        try:
            closing = lines.index("---", 1)
        except ValueError as error:
            raise InvalidSkillError(f"SKILL.md frontmatter 未闭合：{directory_name}") from error
        try:
            metadata = yaml.safe_load("\n".join(lines[1:closing]))
        except yaml.YAMLError as error:
            raise InvalidSkillError(f"SKILL.md YAML 非法：{directory_name}") from error
        if not isinstance(metadata, dict):
            raise InvalidSkillError(f"SKILL.md frontmatter 必须是映射：{directory_name}")
        return metadata, "\n".join(lines[closing + 1 :]).strip()

    @staticmethod
    def _parse_roles(skill_id: str, raw: str) -> tuple[str, ...]:
        if not isinstance(raw, str):
            raise InvalidSkillError(f"muelsyse.roles 必须是逗号分隔字符串：{skill_id}")
        roles = tuple(part.strip() for part in raw.split(","))
        if not roles or any(not role for role in roles) or len(roles) != len(set(roles)):
            raise InvalidSkillError(f"muelsyse.roles 格式非法：{skill_id}")
        unknown = [role for role in roles if role not in ROLE_SPECS]
        if unknown:
            raise InvalidSkillError(f"Skill 声明了未知角色 {unknown!r}：{skill_id}")
        return roles

    def _parse_allowed_tools(self, skill_id: str, raw: object) -> tuple[str, ...]:
        if not isinstance(raw, str) or not raw:
            raise InvalidSkillError(f"allowed-tools 必须是非空格分隔字符串：{skill_id}")
        tools = tuple(raw.split(" "))
        if any(not tool or not _TOOL_NAME.fullmatch(tool) for tool in tools):
            raise InvalidSkillError(f"allowed-tools 只接受单空格分隔的工具名：{skill_id}")
        if len(tools) != len(set(tools)):
            raise InvalidSkillError(f"allowed-tools 不能重复：{skill_id}")
        unknown = [tool for tool in tools if tool not in self.known_tools]
        if unknown:
            raise InvalidSkillError(f"Skill 声明了未知工具 {unknown!r}：{skill_id}")
        return tools

    @staticmethod
    def _resource_key(relative_path: str) -> str:
        if not isinstance(relative_path, str) or not relative_path:
            raise SkillResourceError("Skill 资源路径必须是非空相对路径。")
        candidate = Path(relative_path)
        if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
            raise SkillResourceError(f"Skill 资源路径不能越界：{relative_path!r}")
        key = candidate.as_posix()
        if key in ("", "."):
            raise SkillResourceError("Skill 资源路径必须指向文件。")
        return key

    def _snapshot_package(
        self, skill_root: Path, resolved_root: Path
    ) -> tuple[tuple[str, bytes], ...]:
        files: list[tuple[str, bytes]] = []
        total = 0
        for current, directories, filenames in os.walk(
            skill_root, topdown=True, followlinks=False
        ):
            current_path = Path(current)
            directories.sort()
            filenames.sort()
            for directory in directories:
                path = current_path / directory
                if self._is_reparse_point(path):
                    raise InvalidSkillError(f"Skill 包不能包含链接或 reparse point：{path}")
                self._ensure_inside(path, resolved_root)
            for filename in filenames:
                path = current_path / filename
                if self._is_reparse_point(path):
                    raise InvalidSkillError(f"Skill 包不能包含链接或 reparse point：{path}")
                self._ensure_inside(path, resolved_root)
                try:
                    content = path.read_bytes()
                except OSError as error:
                    raise InvalidSkillError(f"无法读取 Skill 文件：{path}") from error
                if len(content) > _MAX_SKILL_FILE_BYTES:
                    raise InvalidSkillError(f"Skill 单文件超过 256 KiB：{path}")
                total += len(content)
                if total > _MAX_PACKAGE_BYTES:
                    raise InvalidSkillError(f"Skill 包超过 1 MiB：{skill_root.name}")
                files.append((path.relative_to(skill_root).as_posix(), content))
        return tuple(sorted(files, key=lambda item: item[0]))

    @staticmethod
    def _snapshot_hash(files: tuple[tuple[str, bytes], ...]) -> str:
        digest = sha256()
        for relative_text, content in files:
            relative = relative_text.encode("utf-8")
            digest.update(len(relative).to_bytes(4, "big"))
            digest.update(relative)
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
        return digest.hexdigest()

    @staticmethod
    def _is_reparse_point(path: Path) -> bool:
        try:
            attributes = getattr(os.lstat(path), "st_file_attributes", 0)
        except OSError as error:
            raise InvalidSkillError(f"无法检查 Skill 路径：{path}") from error
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return path.is_symlink() or bool(reparse_flag and attributes & reparse_flag)

    @staticmethod
    def _ensure_inside(path: Path, resolved_root: Path) -> None:
        try:
            path.resolve(strict=True).relative_to(resolved_root)
        except (OSError, RuntimeError, ValueError) as error:
            raise InvalidSkillError(f"Skill 文件越界：{path}") from error

    @staticmethod
    def _verify_expected_hash(entry: _SkillEntry, expected_hash: str | None) -> None:
        if expected_hash is not None and entry.definition.content_sha256 != expected_hash:
            raise SkillVersionMismatchError(
                f"Skill 内容已漂移：{entry.definition.skill_id}"
            )

    @staticmethod
    def _decode_bytes(content: bytes, path: Path, *, resource: bool = False) -> str:
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError as error:
            error_type = SkillResourceError if resource else InvalidSkillError
            raise error_type(f"Skill 文件必须是 UTF-8 文本：{path}") from error

    @staticmethod
    def _read_text(path: Path, *, resource: bool = False) -> str:
        """Compatibility helper; package loading intentionally uses one byte snapshot."""
        try:
            return SkillRegistry._decode_bytes(path.read_bytes(), path, resource=resource)
        except OSError as error:
            error_type = SkillResourceError if resource else InvalidSkillError
            raise error_type(f"无法读取 Skill 文件：{path}") from error
