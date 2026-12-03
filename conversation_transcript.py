"""正式公共正文来源。项目账本只记引用；独立实验账本不依赖本模块。

正文、稳定身份和执行结果在全局库同一事务提交；项目索引允许随后幂等修复。
source_json 是程序创建的持久引用，不是模型可提交的文件读取工具。
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
from companion_harness import store_backend as storage

from session_repository import now


# 表名只由程序枚举选择，不能取自模型参数。
TABLES = {'session': ('session_messages', 'session_id', 'sessions'),
          'side': ('side_messages', 'side_id', 'side_threads')}


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _source_row(db, source, user_id, thread_id):
    table, key, catalog = TABLES[source['kind']]
    row = db.execute(f'SELECT m.* FROM {table} m JOIN {catalog} s '
                     f'ON s.user_id=m.user_id AND s.{key}=m.{key} '
                     f'WHERE m.user_id=? AND m.{key}=? AND m.position=? AND s.thread_id=?',
                     (user_id, source['session_id'], source['position'], thread_id)).fetchone()
    if row is None:
        raise ValueError('聊天原文来源不存在或不属于当前用户与会话')
    return row


def resolve_message_rows(rows):
    """按源库分组只读回查并校验原文，旧行直接返回；不会偷偷新建缺失源库。"""
    result = [dict(row) for row in rows]
    groups = {}
    for row in result:
        if row.get('source_json'):
            source = json.loads(row['source_json'])
            groups.setdefault(source['database'], []).append((row, source))
    for database, items in groups.items():
        try:
            with closing(storage.connect(Path(database).as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
                db.row_factory = storage.Row
                db.execute('BEGIN')
                for row, source in items:
                    original = _source_row(db, source, row['user_id'], row['thread_id'])
                    role = 'user' if original['role'] == '你' else 'assistant'
                    if role != row['role'] or original['role'] == '系统' or _digest(original['text']) != source['sha256']:
                        raise ValueError('聊天原文来源校验失败，不能用已变更的文字替代原文')
                    row['content'] = original['text']
        except (OSError, *storage.Error) as error:
            raise ValueError('聊天原文来源暂不可读，请检查会话数据库位置') from error
    return result


def result_from_reference(source_json, user_id, thread_id, message_id):
    source = json.loads(source_json)
    try:
        with closing(storage.connect(Path(source['database']).as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
            row = db.execute('SELECT result_json FROM public_message_bindings WHERE user_id=? AND thread_id=? '
                             'AND kind=? AND session_id=? AND in_reply_to=? AND position=?',
                             (user_id, thread_id, source['kind'], source['session_id'], message_id, source['position'])).fetchone()
            return json.loads(row[0]) if row and row[0] else None
    except storage.Error as error:
        raise ValueError('聊天执行结果来源暂不可读') from error


class PublicTranscript:
    """从可信仓库绑定主聊天或侧栏；所有 SQL 固定用户、会话及 thread。"""
    def __init__(self, repository, session_id):
        self.repository = repository
        self.session_id = session_id
        self.kind = 'side' if getattr(repository, 'side_id', None) == session_id else 'session'
        self.main = repository.main if self.kind == 'side' else repository
        self.path = self.main.path.resolve()
        self.user_id = repository.user_id
        self.thread_id = repository.get(session_id)['thread_id']
        with self.main.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS public_message_bindings (
                user_id TEXT NOT NULL, thread_id TEXT NOT NULL, message_id TEXT NOT NULL,
                kind TEXT NOT NULL, session_id TEXT NOT NULL, position INTEGER NOT NULL,
                role TEXT NOT NULL, in_reply_to TEXT, speaker_id TEXT NOT NULL DEFAULT '',
                result_json TEXT, text_sha256 TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(user_id,thread_id,message_id),
                UNIQUE(user_id,thread_id,in_reply_to),
                UNIQUE(user_id,kind,session_id,position));''')
            db.execute('BEGIN IMMEDIATE')
            if 'text_sha256' not in {r['name'] for r in db.execute('PRAGMA table_info(public_message_bindings)')}:
                db.execute("ALTER TABLE public_message_bindings ADD COLUMN text_sha256 TEXT NOT NULL DEFAULT ''")

    def _scope(self, thread_id):
        if thread_id != self.thread_id:
            raise ValueError('不能写入未绑定的聊天会话')
        return self.user_id, self.thread_id

    def _binding(self, db, thread_id, message_id=None, in_reply_to=None):
        field, value = ('message_id', message_id) if message_id is not None else ('in_reply_to', in_reply_to)
        return db.execute(f'SELECT * FROM public_message_bindings WHERE user_id=? AND thread_id=? AND {field}=?',
                          (*self._scope(thread_id), value)).fetchone()

    def _source(self, position, text):
        return {'database':str(self.path), 'kind':self.kind, 'session_id':self.session_id,
                'position':position, 'sha256':_digest(text)}

    def save(self, thread_id, message_id, role, text, *, in_reply_to=None, speaker_id='',
             execution_result=None, source_position=None):
        """登记既有用户原文/导入引用，或幂等保存助手正文及无 answer 的结果。"""
        scope = self._scope(thread_id)
        # 序列化必须在正文提交前完成；格式错误不能留下孤立的“成功回答”。
        result_json = None
        if execution_result is not None:
            if execution_result.get('answer', text) != text:
                raise ValueError('执行结果 answer 必须与交付正文一致')
            result_json = json.dumps({k:v for k,v in execution_result.items() if k != 'answer'}, ensure_ascii=False)
        table, key, catalog = TABLES[self.kind]
        ui_role = '你' if role == 'user' else '缪尔赛思'
        with self.main.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # 再次核对持久会话归属，不能仅相信构造时的快照。
            current = db.execute(f'SELECT thread_id FROM {catalog} WHERE user_id=? AND {key}=?',
                                 (self.user_id,self.session_id)).fetchone()
            if current is None or current[0] != thread_id:
                raise ValueError('原文来源会话不存在或身份已变化')
            old = self._binding(db, thread_id, message_id=message_id) if role == 'user' else self._binding(db, thread_id, in_reply_to=in_reply_to)
            if old:
                source = self._source(old['position'], text)
                original = _source_row(db, source, self.user_id, thread_id)
                original_role = 'user' if original['role'] == '你' else 'assistant'
                if (old['role'] != role or original_role != role or original['role'] == '系统' or original['text'] != text
                        or (old['text_sha256'] and old['text_sha256'] != _digest(text))):
                    raise ValueError('不能覆盖已绑定的聊天原文或回答')
                return old['message_id'], source
            position = source_position
            if role == 'user':
                if not message_id.startswith('ui-') or not message_id[3:].isdigit():
                    raise ValueError('正式用户消息必须引用已保存的 ui-<position> 原文')
                position = int(message_id[3:])
            else:
                if not in_reply_to or not in_reply_to.startswith('ui-') or not in_reply_to[3:].isdigit():
                    raise ValueError('助手回答必须关联真实的公共用户原文')
                user_position = int(in_reply_to[3:])
                user_row = _source_row(db,self._source(user_position,''),self.user_id,thread_id)
                if user_row['role'] != '你' or (position is not None and position <= user_position):
                    raise ValueError('助手回答必须位于对应用户原文之后')
            stamp = now()
            if position is not None:
                original = _source_row(db, self._source(position, text), self.user_id, thread_id)
                role_matches = (original['role'] == '你' if role == 'user' else original['role'] not in ('你','系统'))
                if not role_matches or original['text'] != text:
                    raise ValueError('待登记内容与公共聊天原文不一致')
            else:
                position = db.execute(f'SELECT COALESCE(MAX(position),-1)+1 FROM {table} WHERE user_id=? AND {key}=?',
                                      (self.user_id,self.session_id)).fetchone()[0]
                db.execute(f'INSERT INTO {table}(user_id,{key},position,role,text,created_at) VALUES(?,?,?,?,?,?)',
                           (self.user_id,self.session_id,position,ui_role,text,stamp))
                db.execute(f'UPDATE {catalog} SET updated_at=? WHERE user_id=? AND {key}=?',
                           (stamp,self.user_id,self.session_id))
            db.execute('INSERT INTO public_message_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (*scope,message_id,self.kind,self.session_id,position,role,in_reply_to,speaker_id,result_json,_digest(text)))
            return message_id, self._source(position, text)

    def reply(self, thread_id, message_id):
        with self.main.connect() as db:
            row = self._binding(db, thread_id, in_reply_to=message_id)
            if row is None:
                return None
            source = self._source(row['position'], '')
            original = _source_row(db, source, self.user_id, thread_id)
            if (original['role'] in ('你','系统')
                    or (row['text_sha256'] and row['text_sha256'] != _digest(original['text']))):
                raise ValueError('聊天原文来源校验失败')
            return {**dict(row), 'content':original['text']}

    def delivery(self, thread_id, message_id, usage, stages, context_manifest_ids):
        with self.main.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._binding(db, thread_id, in_reply_to=message_id)
            if row is None or row['result_json'] is None:
                return
            result = json.loads(row['result_json'])
            result.update(usage=usage, stages=stages)
            if context_manifest_ids is not None:
                result['context_manifest_ids'] = context_manifest_ids
            db.execute('UPDATE public_message_bindings SET result_json=? WHERE user_id=? AND thread_id=? AND message_id=?',
                       (json.dumps(result,ensure_ascii=False),self.user_id,thread_id,row['message_id']))
