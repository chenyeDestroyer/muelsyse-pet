"""Project-owned Markdown skills. Each request reads a snapshot; edits append revisions."""
from contextlib import closing
import json
from pathlib import Path
from companion_harness import store_backend as storage

from .roles import ROLE_SPECS
from .skill_registry import (InvalidSkillError, SkillDefinition, SkillRegistry, _SkillEntry,
                             _SKILL_NAME, _MAX_SKILL_FILE_BYTES, _known_tool_names)


class ProjectSkills(SkillRegistry):
    def __init__(self, workspace, root=None, *, known_tools=None):
        super().__init__(root or Path(__file__).resolve().parents[1] / 'skills', known_tools=_known_tool_names().union(known_tools or ()))
        project_root = workspace if isinstance(workspace, Path) else workspace.root
        project_root.mkdir(parents=True, exist_ok=True)
        self.db = project_root / 'skills.sqlite'
        with closing(storage.connect(self.db)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS skill_versions (
                name TEXT NOT NULL, revision INTEGER NOT NULL, markdown TEXT NOT NULL,
                roles TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(name,revision))''')
            rows = db.execute('''SELECT v.* FROM skill_versions v JOIN
                (SELECT name,MAX(revision) revision FROM skill_versions GROUP BY name) latest
                USING(name,revision)''').fetchall()
        self.custom = {row[0]: self._entry(row) for row in rows}

    def _entry(self, row):
        name, revision, markdown, roles_json, digest = row
        meta, body = self._parse_frontmatter(markdown, name)
        files = (('SKILL.md', markdown.encode()),)
        allowed = self._parse_allowed_tools(name, meta['allowed-tools']) if 'allowed-tools' in meta else ()
        return _SkillEntry(SkillDefinition(name, meta['description'], str(revision),
                           tuple(json.loads(roles_json)), allowed, body, self.root/name, digest), files)

    def _entries(self):
        return super()._entries() + list(self.custom.values())

    def pin(self, name, digest, version=None):
        current = self.get(name)
        if current.content_sha256 == digest and (version is None or current.version == version):
            return
        with closing(storage.connect(self.db)) as db:
            row = db.execute('SELECT * FROM skill_versions WHERE name=? AND digest=? AND (? IS NULL OR revision=?) ORDER BY revision DESC LIMIT 1',
                             (name, digest, version, version)).fetchone()
        if not row:
            raise InvalidSkillError(f'Skill 版本不存在或已变更：{name}')
        self.custom[name] = self._entry(row)

    def preview(self, markdown, roles=None):
        markdown = markdown.removeprefix('\ufeff').replace('\r\n','\n')
        if len(markdown.encode()) > _MAX_SKILL_FILE_BYTES:
            raise InvalidSkillError('SKILL.md 超过 256 KiB')
        meta, body = self._parse_frontmatter(markdown, 'SKILL.md')
        name = meta.get('name')
        if not isinstance(name,str) or len(name)>64 or not _SKILL_NAME.fullmatch(name):
            raise InvalidSkillError('name 应为小写字母、数字及短横线，最长 64 字符')
        description = meta.get('description')
        if not isinstance(description,str) or not description.strip() or len(description)>1024 or not body:
            raise InvalidSkillError('请填写 description（最长 1024 字符）和技能正文')
        if name in {e.definition.skill_id for e in super()._entries()}:
            raise InvalidSkillError('项目技能与内置技能重名')
        if 'allowed-tools' in meta:
            self._parse_allowed_tools(name, meta['allowed-tools'])
        if roles is None:
            extension = meta.get('metadata', {})
            if not isinstance(extension, dict):
                raise InvalidSkillError('metadata 应为映射')
            roles = self._parse_roles(name, extension.get('muelsyse.roles', ','.join(ROLE_SPECS)))
        if not roles or any(role not in ROLE_SPECS for role in roles):
            raise InvalidSkillError('请至少选择一个有效的专业角色')
        return {'name': name, 'description': description.strip(), 'roles':sorted(set(roles)), 'markdown':markdown}

    def save(self, markdown, roles=None, *, expected_hash=None):
        draft = self.preview(markdown, roles)
        name, markdown = draft['name'], draft['markdown']
        role_json = json.dumps(draft['roles'])
        digest = self._snapshot_hash((('SKILL.md', markdown.encode()), ('roles', role_json.encode())))
        with closing(storage.connect(self.db)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM skill_versions WHERE name=? ORDER BY revision DESC LIMIT 1', (name,)).fetchone()
            if old and old[4] == digest:
                row = old
            else:
                if expected_hash != (old[4] if old else None):
                    raise InvalidSkillError('名称已存在或版本已更新。请重新打开后编辑')
                row = (name, old[1]+1 if old else 1, markdown, role_json, digest)
                db.execute('INSERT INTO skill_versions VALUES(?,?,?,?,?)', row)
        self.custom[name] = self._entry(row)
        return next(item for item in self.catalog() if item['name']==name)

