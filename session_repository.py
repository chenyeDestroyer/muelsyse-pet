"""按用户保存会话目录与显示原文；checkpoint 单独由 LangGraph 管理。"""

from datetime import datetime, timezone
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from companion_harness import store_backend as storage
from uuid import uuid4
from dotenv import load_dotenv
from pet_config import PROJECT_DIR


class _ClosingConnection(storage.Connection):
    """with结束时提交/回滚并关闭连接，避免Windows仍占用SQLite文件。"""
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def configured_repository():
    load_dotenv(PROJECT_DIR / '.env', override=False)
    from companion_harness.project_storage import SessionPaths
    path = SessionPaths.configured(PROJECT_DIR).sessions
    return SessionRepository(path, os.getenv('PET_USER_ID', 'local-user').strip() or 'local-user')


class SessionRepository:
    def __init__(self, path, user_id):
        self.path = Path(path)
        self.user_id = user_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if storage.initialize(self.path, 'sessions', 'session_messages', 'session_attachments', 'session_selection', 'projects'):
            return
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sessions (
                    user_id TEXT NOT NULL, session_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, session_id), UNIQUE(user_id, thread_id));
                CREATE TABLE IF NOT EXISTS session_messages (
                    user_id TEXT NOT NULL, session_id TEXT NOT NULL, position INTEGER NOT NULL,
                    role TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL,
                    image_ref TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(user_id, session_id, position));
                CREATE TABLE IF NOT EXISTS session_attachments (
                    user_id TEXT NOT NULL, session_id TEXT NOT NULL, position INTEGER NOT NULL,
                    attachment_id TEXT NOT NULL, name TEXT NOT NULL, content TEXT NOT NULL,
                    size INTEGER NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, session_id, attachment_id));
                CREATE TABLE IF NOT EXISTS session_selection (
                    user_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL);
            ''')
            if 'delivery_json' not in {row['name'] for row in db.execute('PRAGMA table_info(session_messages)')}:
                db.execute("ALTER TABLE session_messages ADD COLUMN delivery_json TEXT NOT NULL DEFAULT '{}'")
            if 'image_ref' not in {row['name'] for row in db.execute('PRAGMA table_info(session_messages)')}:
                db.execute("ALTER TABLE session_messages ADD COLUMN image_ref TEXT NOT NULL DEFAULT ''")
            if 'archived' not in {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}:
                db.execute('ALTER TABLE sessions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0')
        self._migrate_projects()
        self._migrate_storage()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if 'executor' not in {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}:
                db.execute("ALTER TABLE sessions ADD COLUMN executor TEXT NOT NULL DEFAULT 'multi'")
            if 'title_custom' not in {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}:
                db.execute('ALTER TABLE sessions ADD COLUMN title_custom INTEGER NOT NULL DEFAULT 0')
                db.execute("UPDATE sessions SET title_custom=1 WHERE title NOT IN ('新会话','默认会话','新对话')")

    def set_executor(self, session_id, executor):
        if executor not in ('single', 'multi'):
            raise ValueError('未知的 Agent 架构')
        with self.connect() as db:
            updated = db.execute('UPDATE sessions SET executor=? WHERE user_id=? AND session_id=? AND archived=0',
                                 (executor, self.user_id, session_id))
            if not updated.rowcount:
                raise ValueError('会话不存在或已归档')
        return executor

    def _migrate_storage(self):
        """给旧登记表增加位置字段；有项目数据时先做包含 WAL 的 SQLite 备份。"""
        with closing(self.connect()) as db:
            columns = {r['name'] for r in db.execute('PRAGMA table_info(projects)')}
            if 'storage_path' not in columns and db.execute('SELECT 1 FROM projects LIMIT 1').fetchone():
                backup = self.path.with_name(self.path.name + '.pre-storage-' + uuid4().hex + '.sqlite')
                with closing(storage.connect(backup)) as target:
                    db.backup(target)
            with db:
                db.execute('BEGIN IMMEDIATE')
                columns = {r['name'] for r in db.execute('PRAGMA table_info(projects)')}
                for field in ('storage_path', 'storage_key'):
                    if field not in columns:
                        db.execute(f"ALTER TABLE projects ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")

    def _migrate_projects(self):
        # Back up populated old databases through SQLite, including committed WAL data.
        with closing(self.connect()) as db:
            missing = 'project_id' not in {r['name'] for r in db.execute('PRAGMA table_info(sessions)')}
            if missing and db.execute('SELECT 1 FROM sessions LIMIT 1').fetchone():
                backup = self.path.with_name(self.path.name + '.pre-projects-' + uuid4().hex + '.sqlite')
                with closing(storage.connect(backup)) as target:
                    db.backup(target)
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('''CREATE TABLE IF NOT EXISTS projects (
                    user_id TEXT NOT NULL, project_id TEXT NOT NULL, name TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, project_id))''')
                # Recheck under the write lock: another process may have just migrated.
                if 'project_id' not in {r['name'] for r in db.execute('PRAGMA table_info(sessions)')}:
                    db.execute('ALTER TABLE sessions ADD COLUMN project_id TEXT')
                db.execute('CREATE INDEX IF NOT EXISTS sessions_by_project ON sessions(user_id,project_id,updated_at)')

    @staticmethod
    def _project_name(name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError('项目名称请填写 1 到 80 个字符')
        return name.strip()

    def _project(self, db, project_id):
        if not isinstance(project_id, str) or not project_id or len(project_id) > 128:
            raise ValueError('项目编号无效')
        row = db.execute('SELECT * FROM projects WHERE user_id=? AND project_id=?',
                         (self.user_id, project_id)).fetchone()
        if row is None:
            raise KeyError('项目不存在或不属于当前用户')
        return dict(row)

    def projects(self):
        with closing(self.connect()) as db:
            return [dict(r) for r in db.execute('SELECT * FROM projects WHERE user_id=? ORDER BY created_at, rowid', (self.user_id,))]

    def catalog(self):
        """Read membership and project names at one SQLite snapshot, even across processes."""
        with closing(self.connect()) as db, db:
            db.execute('BEGIN')
            projects = [dict(r) for r in db.execute('SELECT * FROM projects WHERE user_id=? ORDER BY created_at,rowid', (self.user_id,))]
            sessions = [dict(r) for r in db.execute('SELECT * FROM sessions WHERE user_id=? ORDER BY updated_at DESC,rowid DESC', (self.user_id,))]
            return {'projects': projects, 'sessions': sessions}

    def get_project(self, project_id):
        with closing(self.connect()) as db:
            return self._project(db, project_id)

    def create_project(self, name, parent_dir=''):
        name = self._project_name(name)
        if not isinstance(parent_dir, str):
            raise ValueError('保存位置必须是文本路径')
        project_id, stamp = uuid4().hex, now()
        storage_path, storage_key = '', ''
        if parent_dir.strip():
            from companion_harness.project_storage import create_storage
            storage_path, storage_key = create_storage(parent_dir, name, self.user_id, project_id)
        with closing(self.connect()) as db, db:
            db.execute('INSERT INTO projects(user_id,project_id,name,created_at,updated_at,storage_path,storage_key) VALUES(?,?,?,?,?,?,?)',
                       (self.user_id, project_id, name, stamp, stamp, storage_path, storage_key))
            return self._project(db, project_id)

    def rename_project(self, project_id, name):
        name = self._project_name(name)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._project(db, project_id)
            db.execute('UPDATE projects SET name=?,updated_at=? WHERE user_id=? AND project_id=?',
                       (name, now(), self.user_id, project_id))
            return self._project(db, project_id)

    def move_session(self, session_id, project_id):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM sessions WHERE user_id=? AND session_id=?', (self.user_id, session_id)).fetchone()
            if row is None:
                raise KeyError('会话不存在或不属于当前用户')
            if project_id is not None:
                self._project(db, project_id)
            db.execute('UPDATE sessions SET project_id=? WHERE user_id=? AND session_id=?',
                       (project_id, self.user_id, session_id))
            return {**dict(row), 'project_id': project_id}

    def dissolve_project(self, project_id):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._project(db, project_id)
            count = db.execute('UPDATE sessions SET project_id=NULL WHERE user_id=? AND project_id=?',
                               (self.user_id, project_id)).rowcount
            db.execute('DELETE FROM projects WHERE user_id=? AND project_id=?', (self.user_id, project_id))
            return count

    def connect(self):
        db = storage.connect(str(self.path), timeout=10, factory=_ClosingConnection)
        db.row_factory = storage.Row
        return db

    def sessions(self, include_archived=False):
        with self.connect() as db:
            condition = '' if include_archived else ' AND archived=0'
            return [dict(row) for row in db.execute('SELECT * FROM sessions WHERE user_id=?' + condition + ' ORDER BY updated_at DESC, rowid DESC', (self.user_id,))]

    def archive(self, session_id, archived):
        self.get(session_id)
        with self.connect() as db:
            db.execute('UPDATE sessions SET archived=? WHERE user_id=? AND session_id=?',
                       (int(archived), self.user_id, session_id))

    def get(self, session_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM sessions WHERE user_id=? AND session_id=?', (self.user_id, session_id)).fetchone()
            if row is None:
                raise KeyError('会话不存在或不属于当前用户')
            return dict(row)

    def last_selected(self):
        """恢复这个用户最后选择的会话；不把最近收到回答误当成选择。"""
        with self.connect() as db:
            row = db.execute('''
                SELECT sessions.* FROM session_selection
                JOIN sessions ON sessions.user_id=session_selection.user_id
                    AND sessions.session_id=session_selection.session_id
                WHERE session_selection.user_id=? AND sessions.archived=0
            ''', (self.user_id,)).fetchone()
            return dict(row) if row is not None else None

    def remember_selection(self, session_id):
        self.get(session_id)  # 先验证归属；非法 ID 不能覆盖上一次有效选择。
        with self.connect() as db:
            db.execute('''
                INSERT INTO session_selection(user_id,session_id,updated_at) VALUES(?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET
                    session_id=excluded.session_id,updated_at=excluded.updated_at
            ''', (self.user_id, session_id, now()))

    def create(self, title='新会话', thread_id=None, project_id=None):
        session_id = uuid4().hex
        owner = hashlib.sha256(self.user_id.encode()).hexdigest()[:20]
        thread_id = thread_id or f'user-{owner}:session-{session_id}'
        stamp = now()
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if project_id is not None:
                self._project(db, project_id)
            db.execute('INSERT INTO sessions(user_id,session_id,thread_id,title,created_at,updated_at,project_id) VALUES(?,?,?,?,?,?,?)',
                       (self.user_id, session_id, thread_id, title, stamp, stamp, project_id))
        return self.get(session_id)

    def ensure_default(self):
        """Open an existing session or create a fresh namespace, without importing checkpoints."""
        existing = self.sessions(include_archived=True)
        if existing:
            return existing[0]
        return self.create('默认会话')

    def messages(self, session_id):
        self.get(session_id)
        with self.connect() as db:
            messages = [dict(row) for row in db.execute('SELECT position,role,text,created_at,image_ref,delivery_json FROM session_messages WHERE user_id=? AND session_id=? ORDER BY position', (self.user_id, session_id))]
            attachments = db.execute('SELECT position,attachment_id,name,size FROM session_attachments WHERE user_id=? AND session_id=? ORDER BY rowid', (self.user_id, session_id))
            by_position = {}
            for row in attachments:
                by_position.setdefault(row['position'], []).append({'id': row['attachment_id'], 'name': row['name'], 'size': row['size']})
            for message in messages:
                message['attachments'] = by_position.get(message['position'], [])
                metadata = json.loads(message.pop('delivery_json', '{}'))
                message.update({k: metadata[k] for k in ('usage', 'stages') if k in metadata})
            return messages

    def save_delivery(self, session_id, position, usage, stages):
        self.get(session_id)
        with self.connect() as db:
            db.execute('UPDATE session_messages SET delivery_json=? WHERE user_id=? AND session_id=? AND position=?',
                       (json.dumps({'usage': usage, 'stages': stages}, ensure_ascii=False), self.user_id, session_id, position))

    def attachments(self, session_id, attachment_ids):
        self.get(session_id)
        if not attachment_ids:
            return []
        with self.connect() as db:
            rows = db.execute('SELECT attachment_id,name,content,size FROM session_attachments WHERE user_id=? AND session_id=? AND attachment_id IN ('
                              + ','.join('?' for _ in attachment_ids) + ')',
                              (self.user_id, session_id, *attachment_ids)).fetchall()
        found = {row['attachment_id']: dict(row) for row in rows}
        if len(found) != len(attachment_ids):
            raise ValueError('附件不存在或不属于当前会话')
        return [found[attachment_id] for attachment_id in attachment_ids]

    def save_transcript(self, session_id, messages):
        session = self.get(session_id)
        stamp = now()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = {row['position']: dict(row) for row in db.execute('SELECT * FROM session_messages WHERE user_id=? AND session_id=?', (self.user_id, session_id))}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_message_bindings'").fetchone():
                positions = db.execute("SELECT position FROM public_message_bindings WHERE user_id=? AND session_id=? AND kind='session'",
                                       (self.user_id,session_id)).fetchall()
                for row in positions:
                    position = row['position']
                    previous = old.get(position)
                    if position >= len(messages) or previous is None or tuple(messages[position]) != (previous['role'],previous['text']):
                        raise ValueError('不能通过旧保存入口改写或删除已绑定的聊天原文')
            changed = False
            for position, (role, text) in enumerate(messages):
                previous = old.get(position)
                if previous and previous['role'] == role and previous['text'] == text:
                    continue
                changed = True
                db.execute('DELETE FROM session_attachments WHERE user_id=? AND session_id=? AND position=?', (self.user_id, session_id, position))
                db.execute("INSERT INTO session_messages(user_id,session_id,position,role,text,created_at) VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,session_id,position) DO UPDATE SET role=excluded.role,text=excluded.text,image_ref=''",
                           (self.user_id, session_id, position, role, text, stamp))
            if len(old) > len(messages):
                changed = True
                db.execute('DELETE FROM session_messages WHERE user_id=? AND session_id=? AND position>=?', (self.user_id, session_id, len(messages)))
                db.execute('DELETE FROM session_attachments WHERE user_id=? AND session_id=? AND position>=?', (self.user_id, session_id, len(messages)))
            title = session['title']
            if not session['title_custom'] and title in ('新会话', '默认会话', '新对话'):
                first = next((text for role, text in messages if role == '你'), '')
                if first:
                    title = ' '.join(first.split())[:40]
            if changed or title != session['title']:
                db.execute('UPDATE sessions SET title=?,updated_at=? WHERE user_id=? AND session_id=?', (title, stamp, self.user_id, session_id))

    def append(self, session_id, role, text, image_ref='', attachments=None):
        self.get(session_id)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            session = db.execute('SELECT title,title_custom FROM sessions WHERE user_id=? AND session_id=?',
                                 (self.user_id, session_id)).fetchone()
            first_question = not db.execute("SELECT 1 FROM session_messages WHERE user_id=? AND session_id=? AND role='你' LIMIT 1",
                                            (self.user_id, session_id)).fetchone()
            position = db.execute('SELECT COALESCE(MAX(position),-1)+1 FROM session_messages WHERE user_id=? AND session_id=?', (self.user_id, session_id)).fetchone()[0]
            stamp = now()
            db.execute('INSERT INTO session_messages(user_id,session_id,position,role,text,created_at,image_ref) VALUES(?,?,?,?,?,?,?)',
                       (self.user_id, session_id, position, role, text, stamp, image_ref))
            metadata = []
            for file in attachments or []:
                attachment_id = uuid4().hex
                db.execute('INSERT INTO session_attachments(user_id,session_id,position,attachment_id,name,content,size,created_at) VALUES(?,?,?,?,?,?,?,?)',
                           (self.user_id, session_id, position, attachment_id, file['name'], file['content'], file['size'], stamp))
                metadata.append({'id': attachment_id, 'name': file['name'], 'size': file['size']})
            db.execute('UPDATE sessions SET updated_at=? WHERE user_id=? AND session_id=?', (stamp, self.user_id, session_id))
            if (role == '你' and first_question and not session['title_custom']
                    and session['title'] in ('新会话', '默认会话', '新对话')):
                title = ' '.join(text.split())[:40]
                if title:
                    db.execute('UPDATE sessions SET title=? WHERE user_id=? AND session_id=?', (title, self.user_id, session_id))
            return metadata

    def rename(self, session_id, title):
        self.get(session_id)
        title = title.strip()[:80]
        if not title:
            raise ValueError('会话名称不能为空')
        with self.connect() as db:
            db.execute('UPDATE sessions SET title=?,title_custom=1 WHERE user_id=? AND session_id=?', (title, self.user_id, session_id))
