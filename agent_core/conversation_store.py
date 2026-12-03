"""Original conversation ledger; event compaction is managed by the request context."""
import json
from companion_harness import store_backend as storage
import uuid
from contextlib import contextmanager
from pathlib import Path



RECENT_LIMIT = 12
CLIP_MARKER = '…[已裁剪；完整原文在数据库]'


def _clip(text, limit):
    """输入正文和最大字符数；返回带明确裁剪标记的展示副本，不修改原文。"""
    if len(text) <= limit:
        return text
    return text[:max(0, limit - len(CLIP_MARKER))] + CLIP_MARKER


class ConversationStore:
    """输入实验数据库路径和用户编号；保存该用户各 thread 的完整消息。"""

    def __init__(self, path, user_id):
        """输入路径、非空用户编号；创建 lab_ 表，返回可读写的会话仓库对象。"""
        self.path = Path(path)
        self.user_id = self._identifier(user_id, 'user_id')
        self.transcript = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if storage.initialize(self.path, 'lab_conversation_messages', 'lab_conversation_imports', 'agent_turn_results', 'supervisor_turn_history'):
            return
        with self._connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS lab_conversation_messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    in_reply_to TEXT,
                    UNIQUE(user_id, thread_id, message_id),
                    UNIQUE(user_id, thread_id, in_reply_to)
                );
                CREATE INDEX IF NOT EXISTS lab_conversation_scope_seq
                    ON lab_conversation_messages(user_id, thread_id, seq);
                CREATE TABLE IF NOT EXISTS lab_conversation_imports (
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    PRIMARY KEY(user_id, thread_id)
                );
                CREATE TABLE IF NOT EXISTS agent_turn_results (
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    user_message_id TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    PRIMARY KEY(user_id, thread_id, user_message_id)
                );
                CREATE TABLE IF NOT EXISTS supervisor_turn_history (
                    reply_seq INTEGER PRIMARY KEY,
                    user_id TEXT NOT NULL, project_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    speaker_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    events TEXT NOT NULL, compact TEXT,
                    UNIQUE(user_id, project_id, thread_id, speaker_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS supervisor_recent_turns
                    ON supervisor_turn_history(user_id, project_id, thread_id, speaker_id, reply_seq)
                    WHERE compact IS NULL;
            ''')
            db.execute('BEGIN IMMEDIATE')  # 首次升级时串行核对列，避免并发会话重复ALTER。
            columns = {row['name'] for row in db.execute('PRAGMA table_info(lab_conversation_messages)')}
            if 'speaker_id' not in columns:
                db.execute("ALTER TABLE lab_conversation_messages ADD COLUMN speaker_id TEXT NOT NULL DEFAULT ''")
            if 'source_json' not in columns:
                db.execute("ALTER TABLE lab_conversation_messages ADD COLUMN source_json TEXT NOT NULL DEFAULT ''")

    def bind_transcript(self, transcript):
        if transcript.user_id != self.user_id:
            raise ValueError('聊天正文来源必须属于当前用户')
        self.transcript = transcript

    @staticmethod
    def _resolve(rows):
        from conversation_transcript import resolve_message_rows
        return resolve_message_rows(rows)

    @staticmethod
    def _identifier(value, name):
        """输入编号及字段名；返回验证后的编号，拒绝空值和异常长编号。"""
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise ValueError(f'{name} 必须是1到200字符的非空字符串')
        return value

    @staticmethod
    def _text(value):
        """输入消息正文；仅验证它是字符串，返回完整原文，保留空格和换行。"""
        if not isinstance(value, str):
            raise ValueError('消息正文必须是字符串')
        return value

    @contextmanager
    def _connection(self):
        """输入无；临时提供 SQLite 连接，结束时提交或回滚并关闭，防止长持连接。"""
        db = storage.connect(self.path, timeout=10)
        db.row_factory = storage.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _message(row):
        """输入数据库消息行；返回业务字典，显式保留角色、原文及递增序号。"""
        return {key: row[key] for key in ('message_id', 'thread_id', 'role', 'content', 'seq', 'speaker_id')}

    def _find(self, db, thread_id, message_id):
        """输入连接、会话编号、消息编号；返回本用户本会话的消息行或 None。"""
        row = db.execute('''SELECT * FROM lab_conversation_messages
                             WHERE user_id=? AND thread_id=? AND message_id=?''',
                          (self.user_id, thread_id, message_id)).fetchone()
        return self._resolve([row])[0] if row is not None else None

    def _insert(self, db, thread_id, message_id, role, text, in_reply_to=None, speaker_id='',
                execution_result=None, source_position=None):
        """输入事务连接及完整消息；插入不可变原文并返回新行，不自行提交事务。"""
        source_json = ''
        if self.transcript:
            message_id, source = self.transcript.save(thread_id, message_id, role, text,
                in_reply_to=in_reply_to, speaker_id=speaker_id, execution_result=execution_result,
                source_position=source_position)
            source_json = json.dumps(source, ensure_ascii=False)
        db.execute('''INSERT INTO lab_conversation_messages
                      (user_id, thread_id, message_id, role, content, in_reply_to, speaker_id, source_json)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                   (self.user_id, thread_id, message_id, role, '' if source_json else text,
                    in_reply_to, speaker_id, source_json))
        return self._message(self._find(db, thread_id, message_id))

    def add_user(self, thread_id, text, message_id=None):
        """输入会话、用户原文和可选稳定编号；返回保存的 user 消息字典。

        同一个编号重复送达就像重复递交同一张收据：相同原文复用，改写正文拒绝。
        这里没有模型参与，之后原文批改和确认计划均应读取这份持久事实。
        """
        thread_id = self._identifier(thread_id, 'thread_id')
        text = self._text(text)
        message_id = self._identifier(message_id, 'message_id') if message_id is not None else uuid.uuid4().hex
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')  # 查重和插入在同一短事务，避免并发重复写入。
            existing = self._find(db, thread_id, message_id)
            if existing is not None:
                if existing['role'] != 'user' or existing['content'] != text:
                    raise ValueError('相同 message_id 不能改变角色或用户原文')
                return self._message(existing)
            return self._insert(db, thread_id, message_id, 'user', text)

    def add_assistant(self, thread_id, message_id, text, speaker_id='', execution_result=None, *, source_position=None,
                      supervisor_history=None):
        """输入会话、该轮 user 消息编号、助手原文；返回独立编号的 assistant 消息。

        message_id 指向用户问题，助手另有内部唯一编号。相同问题只保存一份回答；
        幂等重试可复用同文，异文不能悄悄覆盖已经交付给用户的回答。
        """
        thread_id = self._identifier(thread_id, 'thread_id')
        message_id = self._identifier(message_id, 'message_id')
        text = self._text(text)
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            original = self._find(db, thread_id, message_id)
            if original is None or original['role'] != 'user':
                raise ValueError('助手回答必须关联本用户本会话的 user 消息')
            existing = db.execute('''SELECT * FROM lab_conversation_messages
                                     WHERE user_id=? AND thread_id=? AND in_reply_to=?''',
                                  (self.user_id, thread_id, message_id)).fetchone()
            if existing is not None:
                existing = self._resolve([existing])[0]
                if existing['content'] != text:
                    raise ValueError('相同用户消息不能覆盖已经保存的助手回答')
                return self._message(existing)
            reply = self._insert(db, thread_id, 'assistant:' + uuid.uuid4().hex,
                                 'assistant', text, message_id, speaker_id, execution_result, source_position)
            if supervisor_history is not None:
                from .supervisor_history import write_turn
                write_turn(db, self.user_id, thread_id, speaker_id, reply['seq'], message_id, supervisor_history)
            if execution_result is not None and not self.transcript:
                # 与助手正文共用事务：两者全部保存成功，或者全部回滚。
                db.execute('INSERT INTO agent_turn_results VALUES (?, ?, ?, ?)',
                           (self.user_id, thread_id, message_id,
                            json.dumps(execution_result, ensure_ascii=False)))
            return reply

    def save_delivery_metadata(self, thread_id, user_message_id, usage, stages, *, context_manifest_ids=None):
        if self.transcript:
            self.transcript.delivery(thread_id, user_message_id, usage, stages, context_manifest_ids)
        with self._connection() as db:
            row = db.execute('SELECT result_json FROM agent_turn_results WHERE user_id=? AND thread_id=? AND user_message_id=?',
                             (self.user_id, thread_id, user_message_id)).fetchone()
            if row:
                result = json.loads(row['result_json'])
                result.update(usage=usage, stages=stages)
                if context_manifest_ids is not None:
                    result['context_manifest_ids'] = context_manifest_ids
                db.execute('UPDATE agent_turn_results SET result_json=? WHERE user_id=? AND thread_id=? AND user_message_id=?',
                           (json.dumps(result, ensure_ascii=False), self.user_id, thread_id, user_message_id))

    def result_for(self, thread_id, user_message_id):
        """输入会话及原问题编号；返回持久化执行结果，旧记录没有状态则返回 None。"""
        thread_id = self._identifier(thread_id, 'thread_id')
        user_message_id = self._identifier(user_message_id, 'user_message_id')
        with self._connection() as db:
            row = db.execute('''SELECT result_json FROM agent_turn_results
                                WHERE user_id=? AND thread_id=? AND user_message_id=?''',
                             (self.user_id, thread_id, user_message_id)).fetchone()
            if row:
                return json.loads(row['result_json'])
            if self.transcript:
                saved = self.transcript.reply(thread_id,user_message_id)
                if saved and saved['result_json'] is not None:
                    return {**json.loads(saved['result_json']), 'answer':saved['content']}
            reply = db.execute("SELECT * FROM lab_conversation_messages WHERE user_id=? AND thread_id=? AND in_reply_to=?",
                               (self.user_id,thread_id,user_message_id)).fetchone()
            if reply is not None and reply['source_json']:
                from conversation_transcript import result_from_reference
                result = result_from_reference(reply['source_json'],self.user_id,thread_id,user_message_id)
                if result is not None:
                    return {**result, 'answer':self._resolve([reply])[0]['content']}
            return None

    def read_message(self, thread_id, message_id):
        """输入会话及消息编号；返回完整原文，缺失或越过用户/会话范围时抛 ValueError。"""
        thread_id = self._identifier(thread_id, 'thread_id')
        message_id = self._identifier(message_id, 'message_id')
        with self._connection() as db:
            row = self._find(db, thread_id, message_id)
            if row is None:
                raise ValueError('当前用户和会话中没有该原始消息')
            return self._message(row)

    def read_exchange(self, thread_id, user_message_id):
        """Read one linked historical exchange in a read transaction, following public-body references."""
        self._identifier(thread_id, 'thread_id')
        self._identifier(user_message_id, 'user_message_id')
        with self._connection() as db:
            db.execute('BEGIN')
            rows = db.execute('SELECT * FROM lab_conversation_messages WHERE user_id=? AND thread_id=? '
                              'AND (message_id=? OR in_reply_to=?) ORDER BY seq',
                              (self.user_id, thread_id, user_message_id, user_message_id)).fetchall()
            if not any(row['message_id'] == user_message_id and row['role'] == 'user' for row in rows):
                return []
            return [{**dict(row), 'truncated': False} for row in self._resolve(rows)]

    def reply_for(self, thread_id, user_message_id):
        """输入会话和用户消息编号；返回已保存的完整助手消息，没有回复时返回 None。

        就像先翻查收据是否已有办理回执：请求重复送达时，协调器可以直接复用回答，
        避免再次执行出题等写操作。查询同时固定 user_id、thread_id 和原问题编号，
        同名编号也不能拿到另一个用户或另一个会话的助手回答。
        """
        thread_id = self._identifier(thread_id, 'thread_id')
        user_message_id = self._identifier(user_message_id, 'user_message_id')
        with self._connection() as db:
            row = db.execute('''SELECT * FROM lab_conversation_messages
                                 WHERE user_id=? AND thread_id=? AND in_reply_to=? AND role='assistant' ''',
                              (self.user_id, thread_id, user_message_id)).fetchone()
            if row is not None:
                return self._message(self._resolve([row])[0])
        # 全局正文/结果已提交而项目索引失败：按稳定回复关系补回索引，绝不再追加正文。
        if self.transcript:
            saved = self.transcript.reply(thread_id, user_message_id)
            if saved:
                return self.add_assistant(thread_id,user_message_id,saved['content'],speaker_id=saved['speaker_id'])
        return None

    def context(self, thread_id, exclude_message_id=None, budget=12000, *, unbounded_view=False):
        """Return original rows; model calls use the full view and existing event compaction."""
        thread_id = self._identifier(thread_id, 'thread_id')
        if type(budget) is not int or budget < 512:
            raise ValueError('上下文 budget 必须是至少512的整数字符数')
        if exclude_message_id is not None:
            self._identifier(exclude_message_id, 'exclude_message_id')
        with self._connection() as db:
            db.execute('BEGIN')
            scope = (self.user_id, thread_id)
            total = db.execute('SELECT COUNT(*) FROM lab_conversation_messages WHERE user_id=? AND thread_id=?', scope).fetchone()[0]
            excluded = db.execute('SELECT COUNT(*) FROM lab_conversation_messages WHERE user_id=? AND thread_id=? AND message_id=?',
                                  (*scope, exclude_message_id)).fetchone()[0] if exclude_message_id else 0
            rows = db.execute('''SELECT * FROM lab_conversation_messages
                WHERE user_id=? AND thread_id=? AND (? IS NULL OR message_id != ?)
                ORDER BY seq DESC''' + ('' if unbounded_view else ' LIMIT ?'),
                (*scope, exclude_message_id, exclude_message_id, *(() if unbounded_view else (RECENT_LIMIT,)))).fetchall()[::-1]
            rows = self._resolve(rows)
        remaining = sum(len(r['content']) for r in rows) if unbounded_view else budget
        original_remaining = sum(len(r['content']) for r in rows)
        recent, clipped = [], False
        for position, row in enumerate(rows):
            share = len(row['content']) if original_remaining <= remaining else remaining // (len(rows) - position)
            content = _clip(row['content'], share)
            remaining -= len(content)
            original_remaining -= len(row['content'])
            changed = content != row['content']
            clipped |= changed
            recent.append({'role': row['role'], 'content': content, 'speaker_id': row['speaker_id'],
                           'in_reply_to': row['in_reply_to'], 'message_id': row['message_id'],
                           'seq': row['seq'], 'truncated': changed})
        omitted = max(0, total - excluded - len(recent))
        return {'recent': recent, 'truncated': bool(clipped or omitted),
                'total_messages': total, 'omitted_messages': omitted}

    def import_legacy(self, thread_id, history_path):
        """输入会话和旧 history.json 路径；默认 lab-thread 首次导入返回条数，否则0。

        先验证整个列表再开启写事务；所有现存原文一并保存，不删旧 JSON。
        旧程序曾只保留40条，已经丢弃的更早历史无法通过迁移恢复。
        """
        thread_id = self._identifier(thread_id, 'thread_id')
        if thread_id != 'lab-thread':
            return 0
        with self._connection() as db:
            if db.execute('''SELECT 1 FROM lab_conversation_imports WHERE user_id=? AND thread_id=?''',
                          (self.user_id, thread_id)).fetchone():
                return 0
        history_path = Path(history_path)
        if not history_path.exists():
            return 0
        try:
            old = json.loads(history_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('旧聊天历史无法解析，未导入任何消息') from None
        if not isinstance(old, list) or any(not isinstance(row, dict)
                or row.get('role') not in ('user', 'assistant') or not isinstance(row.get('text'), str)
                for row in old):
            raise ValueError('旧聊天历史必须是包含 role 和 text 字符串的用户/助手消息列表')
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('''SELECT 1 FROM lab_conversation_imports WHERE user_id=? AND thread_id=?''',
                          (self.user_id, thread_id)).fetchone():
                return 0
            previous_user = None
            for row in old:
                identity = 'legacy:' + uuid.uuid4().hex
                self._insert(db, thread_id, identity, row['role'], row['text'],
                             previous_user if row['role'] == 'assistant' else None)
                previous_user = identity if row['role'] == 'user' else None
            db.execute('''INSERT INTO lab_conversation_imports(user_id, thread_id) VALUES (?, ?)''',
                       (self.user_id, thread_id))
        return len(old)
