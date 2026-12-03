"""Side explanations anchored to a main-session answer, with separate history."""

import json
import re
from uuid import uuid4

from session_repository import now


def _visible_words(value):
    # Markdown syntax may sit between words that are contiguous in rendered HTML.
    return re.sub(r'\s+', '', re.sub(r'[`*_#>~\[\]()]', '', value))


class SideStore:
    MAX_QUOTES = 30
    MAX_SELECTED = 8

    def __init__(self, main_repository):
        self.main = main_repository
        self.user_id = main_repository.user_id
        with self.main.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS side_threads (
                    user_id TEXT NOT NULL, side_id TEXT NOT NULL, parent_session_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, PRIMARY KEY(user_id,side_id),
                    UNIQUE(user_id,parent_session_id), UNIQUE(user_id,thread_id));
                CREATE TABLE IF NOT EXISTS side_messages (
                    user_id TEXT NOT NULL, side_id TEXT NOT NULL, position INTEGER NOT NULL,
                    role TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id,side_id,position));
                CREATE TABLE IF NOT EXISTS side_quotes (
                    user_id TEXT NOT NULL, side_id TEXT NOT NULL, quote_id TEXT NOT NULL,
                    source_position INTEGER NOT NULL, quote TEXT NOT NULL,
                    source_excerpt TEXT NOT NULL, source_question TEXT NOT NULL,
                    created_at TEXT NOT NULL, PRIMARY KEY(user_id,side_id,quote_id));
            ''')

    def ensure(self, parent_session_id):
        self.main.get(parent_session_id)
        with self.main.connect() as db:
            row = db.execute('SELECT * FROM side_threads WHERE user_id=? AND parent_session_id=?',
                             (self.user_id, parent_session_id)).fetchone()
            if row is None:
                side_id = uuid4().hex
                stamp = now()
                db.execute('INSERT OR IGNORE INTO side_threads(user_id,side_id,parent_session_id,thread_id,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                           (self.user_id, side_id, parent_session_id, f'side:{self.user_id}:{side_id}', stamp, stamp))
                row = db.execute('SELECT * FROM side_threads WHERE user_id=? AND parent_session_id=?',
                                 (self.user_id, parent_session_id)).fetchone()
            return dict(row)

    def get(self, side_id):
        with self.main.connect() as db:
            row = db.execute('SELECT * FROM side_threads WHERE user_id=? AND side_id=?', (self.user_id, side_id)).fetchone()
        if row is None:
            raise KeyError('侧栏会话不存在')
        return {**dict(row), 'session_id': side_id, 'title': '侧边追问'}

    def for_parent(self, parent_session_id):
        side = self.ensure(parent_session_id)
        return {'side_id': side['side_id'], 'quotes': self.quotes(side['side_id']),
                'messages': self.messages(side['side_id'])}

    def messages(self, side_id):
        self.get(side_id)
        with self.main.connect() as db:
            return [{**dict(row), 'image_ref': '', 'attachments': []} for row in db.execute(
                'SELECT position,role,text,created_at FROM side_messages WHERE user_id=? AND side_id=? ORDER BY position',
                (self.user_id, side_id))]

    def append(self, side_id, role, text, image_ref='', attachments=None):
        if image_ref or attachments:
            raise ValueError('侧栏当前只支持文本消息')
        self.get(side_id)
        with self.main.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            position = db.execute('SELECT COALESCE(MAX(position),-1)+1 FROM side_messages WHERE user_id=? AND side_id=?',
                                  (self.user_id, side_id)).fetchone()[0]
            stamp = now()
            db.execute('INSERT INTO side_messages(user_id,side_id,position,role,text,created_at) VALUES(?,?,?,?,?,?)',
                       (self.user_id, side_id, position, role, text, stamp))
            db.execute('UPDATE side_threads SET updated_at=? WHERE user_id=? AND side_id=?',
                       (stamp, self.user_id, side_id))

    def quotes(self, side_id):
        self.get(side_id)
        with self.main.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT quote_id,source_position,quote,source_excerpt,source_question,created_at '
                'FROM side_quotes WHERE user_id=? AND side_id=? ORDER BY rowid', (self.user_id, side_id))]

    def add_quote(self, parent_session_id, source_position, quote):
        side = self.ensure(parent_session_id)
        if (isinstance(source_position, bool) or not isinstance(source_position, int) or source_position < 0
                or not isinstance(quote, str) or not 1 <= len(quote.strip()) <= 2000):
            raise ValueError('请选中回答中的 1 到 2000 个字符')
        messages = self.main.messages(parent_session_id)
        if source_position >= len(messages) or messages[source_position]['role'] != '缪尔赛思':
            raise ValueError('只能引用当前会话中已经完成的助手回答')
        source = messages[source_position]['text']
        quote = quote.strip()
        if not _visible_words(quote) or _visible_words(quote) not in _visible_words(source):
            raise ValueError('选中文字与原回答不匹配，请重新选择')
        question = next((item['text'] for item in reversed(messages[:source_position]) if item['role'] == '你'), '')
        with self.main.connect() as db:
            count = db.execute('SELECT COUNT(*) FROM side_quotes WHERE user_id=? AND side_id=?',
                               (self.user_id, side['side_id'])).fetchone()[0]
            if count >= self.MAX_QUOTES:
                raise ValueError(f'当前会话最多保留 {self.MAX_QUOTES} 个侧栏引用')
            quote_id = uuid4().hex
            db.execute('INSERT INTO side_quotes(user_id,side_id,quote_id,source_position,quote,source_excerpt,source_question,created_at) '
                       'VALUES(?,?,?,?,?,?,?,?)', (self.user_id, side['side_id'], quote_id, source_position, quote,
                       source, question, now()))
        return next(item for item in self.quotes(side['side_id']) if item['quote_id'] == quote_id)

    def remove_quote(self, parent_session_id, quote_id):
        side = self.ensure(parent_session_id)
        if not isinstance(quote_id, str) or not quote_id:
            raise ValueError('引用标识无效')
        with self.main.connect() as db:
            deleted = db.execute(
                'DELETE FROM side_quotes WHERE user_id=? AND side_id=? AND quote_id=?',
                (self.user_id, side['side_id'], quote_id),
            ).rowcount
            if not deleted:
                raise ValueError('引用不存在或不属于当前会话')
            db.execute('UPDATE side_threads SET updated_at=? WHERE user_id=? AND side_id=?',
                       (now(), self.user_id, side['side_id']))

    def reference_context(self, parent_session_id, quote_ids):
        side = self.ensure(parent_session_id)
        if not isinstance(quote_ids, list) or len(quote_ids) > self.MAX_SELECTED or any(not isinstance(item, str) for item in quote_ids):
            raise ValueError(f'每次最多引用 {self.MAX_SELECTED} 段文字')
        catalog = {item['quote_id']: item for item in self.quotes(side['side_id'])}
        if len(set(quote_ids)) != len(quote_ids) or any(item not in catalog for item in quote_ids):
            raise ValueError('引用不存在或不属于当前会话')
        selected = []
        messages = self.main.messages(parent_session_id)
        for quote_id in quote_ids:
            item = catalog[quote_id]
            # Earlier versions stored excerpts. Recover full original text from this scoped session.
            index = item['source_position']
            source = messages[index] if 0 <= index < len(messages) else {}
            excerpt, question = item['source_excerpt'], item['source_question']
            if source.get('role') == '缪尔赛思' and _visible_words(item['quote']) in _visible_words(source['text']):
                excerpt = source['text']
                question = next((m['text'] for m in reversed(messages[:index]) if m['role'] == '你'), question)
            selected.append({'quote': item['quote'], 'source_question': question, 'source_excerpt': excerpt})
        recent = [{'role': item['role'], 'text': item['text']} for item in messages[-4:]
                  if item['role'] in ('你', '缪尔赛思')]
        return json.dumps({'selected_quotes': selected, 'main_recent_turns': recent}, ensure_ascii=False)


class SideRepositoryAdapter:
    """Present side history to the existing graph without inserting it into main history."""

    def __init__(self, store, side_id):
        self.store = store
        self.main = store.main
        self.user_id = store.user_id
        self.side_id = side_id

    def get(self, session_id):
        return self.store.get(session_id) if session_id == self.side_id else self.main.get(session_id)

    def get_project(self, project_id):
        """侧栏继承主会话的可信项目登记，不能自行指定数据路径。"""
        return self.main.get_project(project_id)

    def messages(self, session_id):
        return self.store.messages(session_id) if session_id == self.side_id else self.main.messages(session_id)

    def append(self, session_id, role, text, image_ref='', attachments=None):
        if session_id != self.side_id:
            raise ValueError('侧栏不能写入主会话')
        return self.store.append(session_id, role, text, image_ref=image_ref, attachments=attachments)

    def sessions(self):
        return [self.store.get(self.side_id), *self.main.sessions()]
