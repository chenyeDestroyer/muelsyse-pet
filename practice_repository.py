"""练习档案：保存实际题目、作答与 AI 回复，不修改用户自述状态。"""
from resource_errors import MissingRecordError

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from companion_harness import store_backend as storage


STATUS_LABELS = {'waiting': '待作答', 'assessed': '已批改', 'closed': '已结束',
                 'cancelled': '已取消', 'replaced': '被新题替换（未完成）'}


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class PracticeRepository:
    def __init__(self, path, user_id):
        self.path = Path(path)
        self.user_id = user_id.strip()
        if not self.user_id:
            raise ValueError('练习档案用户不能为空')

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = storage.connect(self.path, timeout=10)
        db.row_factory = storage.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS practice_archives (
                    user_id TEXT NOT NULL, archive_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL, source_key TEXT NOT NULL,
                    question TEXT NOT NULL, topic TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('waiting','assessed','closed','cancelled','replaced')),
                    assessment TEXT NOT NULL DEFAULT '{}', end_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, archive_id), UNIQUE(user_id,thread_id,source_key));
                CREATE TABLE IF NOT EXISTS practice_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                    archive_id TEXT NOT NULL, source_key TEXT NOT NULL,
                    kind TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id,archive_id,source_key),
                    FOREIGN KEY(user_id,archive_id) REFERENCES practice_archives(user_id,archive_id));
                CREATE INDEX IF NOT EXISTS practice_owner_recent ON practice_archives(user_id,created_at);
                CREATE TABLE IF NOT EXISTS practice_attempts (
                    user_id TEXT NOT NULL, archive_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
                    source_key TEXT NOT NULL, attempt_number INTEGER NOT NULL,
                    answer TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','assessed','failed')),
                    feedback TEXT NOT NULL DEFAULT '', assessment TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id,attempt_id),
                    UNIQUE(user_id,archive_id,source_key), UNIQUE(user_id,archive_id,attempt_number),
                    FOREIGN KEY(user_id,archive_id) REFERENCES practice_archives(user_id,archive_id));
            ''')
            with db:
                yield db
        finally:
            db.close()

    def _get(self, db, archive_id):
        row = db.execute('SELECT * FROM practice_archives WHERE user_id=? AND archive_id=?',
                         (self.user_id, archive_id)).fetchone()
        if row is None:
            raise MissingRecordError('练习档案不存在或不属于当前用户')
        return row

    def start(self, thread_id, source_key, question, topic):
        if not thread_id or not source_key or not question.strip():
            raise ValueError('练习缺少会话来源或题目')
        archive_id = hashlib.sha256(json.dumps([self.user_id, thread_id, source_key],
                                              ensure_ascii=False).encode('utf-8')).hexdigest()[:24]
        now = stamp()
        with self._connect() as db:
            existing = db.execute('SELECT archive_id FROM practice_archives WHERE user_id=? AND archive_id=?',
                                  (self.user_id, archive_id)).fetchone()
            if existing:
                return existing['archive_id']
            # 同会话新题结束旧练习；不删除旧题或把未作答判成错误。
            db.execute("UPDATE practice_archives SET status=CASE WHEN status='waiting' THEN 'replaced' ELSE 'closed' END, end_reason='开始了新练习',updated_at=? WHERE user_id=? AND thread_id=? AND status IN ('waiting','assessed')",
                       (now, self.user_id, thread_id))
            db.execute('INSERT INTO practice_archives(user_id,archive_id,thread_id,source_key,question,topic,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                       (self.user_id, archive_id, thread_id, source_key, question, topic, 'waiting', now, now))
            db.execute('INSERT INTO practice_entries(user_id,archive_id,source_key,kind,role,text,created_at) VALUES(?,?,?,?,?,?,?)',
                       (self.user_id, archive_id, source_key + ':question', 'question', 'AI', question, now))
        return archive_id

    def _append(self, db, archive_id, source_key, kind, role, text):
        row = self._get(db, archive_id)
        if row['status'] not in ('waiting', 'assessed'):
            raise ValueError('这份练习已结束，请开始新练习')
        if not source_key or not isinstance(text, str) or not text.strip():
            raise ValueError('练习内容或来源为空')
        cursor = db.execute('INSERT OR IGNORE INTO practice_entries(user_id,archive_id,source_key,kind,role,text,created_at) VALUES(?,?,?,?,?,?,?)',
                            (self.user_id, archive_id, source_key, kind, role, text, stamp()))
        if cursor.rowcount:
            db.execute('UPDATE practice_archives SET updated_at=? WHERE user_id=? AND archive_id=?',
                       (stamp(), self.user_id, archive_id))
        return bool(cursor.rowcount)

    def append(self, archive_id, source_key, kind, role, text):
        with self._connect() as db:
            self._append(db, archive_id, source_key, kind, role, text)

    def assess(self, archive_id, source_key, reply, assessment):
        with self._connect() as db:
            if self._append(db, archive_id, source_key, 'assessment', 'AI', reply):
                db.execute("UPDATE practice_archives SET status='assessed',assessment=?,updated_at=? WHERE user_id=? AND archive_id=?",
                           (json.dumps(assessment, ensure_ascii=False), stamp(), self.user_id, archive_id))

    def finish(self, archive_id, status='closed', reason='用户明确结束'):
        if status not in ('closed', 'cancelled', 'replaced'):
            raise ValueError('无效的练习结束状态')
        with self._connect() as db:
            self._get(db, archive_id)
            db.execute("UPDATE practice_archives SET status=?,end_reason=?,updated_at=? WHERE user_id=? AND archive_id=? AND status IN ('waiting','assessed')",
                       (status, reason, stamp(), self.user_id, archive_id))

    def _attempt(self, db, archive_id, attempt_id):
        row = db.execute('SELECT * FROM practice_attempts WHERE user_id=? AND archive_id=? AND attempt_id=?',
                         (self.user_id, archive_id, attempt_id)).fetchone()
        if row is None:
            raise MissingRecordError('作答不存在或不属于当前练习')
        result = dict(row)
        result['assessment'] = json.loads(result['assessment'])
        return result

    def begin_attempt(self, archive_id, source_key, answer):
        """一条用户消息对应一次作答；短事务内分配序号并保存答案。"""
        if not source_key or not isinstance(answer, str) or not answer.strip():
            raise ValueError('作答内容或消息来源为空')
        attempt_id = hashlib.sha256(json.dumps([self.user_id, archive_id, source_key], ensure_ascii=False).encode('utf-8')).hexdigest()[:24]
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._get(db, archive_id)['status'] not in ('waiting', 'assessed'):
                raise ValueError('这份练习已结束，请开始新练习')
            existing = db.execute('SELECT attempt_id FROM practice_attempts WHERE user_id=? AND attempt_id=?',
                                  (self.user_id, attempt_id)).fetchone()
            if existing:
                db.execute("UPDATE practice_attempts SET status='pending',updated_at=? WHERE user_id=? AND attempt_id=? AND status='failed'",
                           (stamp(), self.user_id, attempt_id))
                return self._attempt(db, archive_id, attempt_id)
            number = db.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM practice_attempts WHERE user_id=? AND archive_id=?',
                                (self.user_id, archive_id)).fetchone()[0]
            now = stamp()
            db.execute("INSERT INTO practice_attempts(user_id,archive_id,attempt_id,source_key,attempt_number,answer,status,created_at,updated_at) VALUES(?,?,?,?,?,?,'pending',?,?)",
                       (self.user_id, archive_id, attempt_id, source_key, number, answer, now, now))
            self._append(db, archive_id, 'attempt:' + attempt_id + ':answer', 'answer', '用户', answer)
            return self._attempt(db, archive_id, attempt_id)

    def complete_attempt(self, archive_id, attempt_id, feedback, assessment):
        """批改、明细和档案最新结果一起提交；已完成的作答不覆盖。"""
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            attempt = self._attempt(db, archive_id, attempt_id)
            if attempt['status'] == 'assessed':
                return attempt
            self._append(db, archive_id, 'attempt:' + attempt_id + ':assessment', 'assessment', 'AI', feedback)
            payload = json.dumps(assessment, ensure_ascii=False)
            now = stamp()
            db.execute("UPDATE practice_attempts SET status='assessed',feedback=?,assessment=?,updated_at=? WHERE user_id=? AND attempt_id=?",
                       (feedback, payload, now, self.user_id, attempt_id))
            # 较旧请求较晚返回时，不把最新提交的成功批改覆盖为旧结果。
            latest = db.execute("SELECT assessment FROM practice_attempts WHERE user_id=? AND archive_id=? AND status='assessed' ORDER BY attempt_number DESC LIMIT 1",
                                (self.user_id, archive_id)).fetchone()[0]
            db.execute("UPDATE practice_archives SET status='assessed',assessment=?,updated_at=? WHERE user_id=? AND archive_id=?",
                       (latest, now, self.user_id, archive_id))
            return self._attempt(db, archive_id, attempt_id)

    def fail_attempt(self, archive_id, attempt_id):
        with self._connect() as db:
            self._attempt(db, archive_id, attempt_id)
            db.execute("UPDATE practice_attempts SET status='failed',updated_at=? WHERE user_id=? AND attempt_id=? AND status='pending'",
                       (stamp(), self.user_id, attempt_id))

    def read(self, archive_id):
        with self._connect() as db:
            result = dict(self._get(db, archive_id))
            result['assessment'] = json.loads(result['assessment'])
            result['entries'] = [dict(row) for row in db.execute('SELECT kind,role,text,created_at,source_key FROM practice_entries WHERE user_id=? AND archive_id=? ORDER BY id',
                                                               (self.user_id, archive_id))]
            result['attempts'] = [self._attempt(db, archive_id, row[0]) for row in db.execute(
                'SELECT attempt_id FROM practice_attempts WHERE user_id=? AND archive_id=? ORDER BY attempt_number',
                (self.user_id, archive_id))]
            return result

    def recent(self, limit=20):
        with self._connect() as db:
            return [dict(row) for row in db.execute('SELECT archive_id,thread_id,question,topic,status,created_at,updated_at FROM practice_archives WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT ?',
                                                   (self.user_id, min(max(limit, 1), 100)))]

    def query(self, *, record_type='archives', archive_id='', topic='', filter_status=None, start_time='', end_time='',
              order='desc', limit=20, offset=0, topics_exact=None, attempt_id=''):
        """全范围先筛选后分页。archives是题目档案；attempts是每次提交，不能混算次数。"""
        from record_queries import query_options, conditions, page
        from record_sources import exact_topics
        topics = exact_topics(topics_exact)
        if record_type not in ('archives', 'attempts'):
            raise ValueError('record_type只能为archives或attempts')
        if not isinstance(archive_id, str) or len(archive_id) > 200:
            raise ValueError('archive_id须为最多200字符的真实练习编号')
        if not isinstance(attempt_id,str) or len(attempt_id)>200 or (attempt_id and record_type!='attempts'):
            raise ValueError('attempt_id只用于单次作答查询，须为真实编号')
        statuses = STATUS_LABELS if record_type == 'archives' else ('pending', 'assessed', 'failed')
        options = query_options(topic=topic, filter_status=filter_status, allowed_statuses=statuses,
            start_time=start_time, end_time=end_time, order=order, limit=limit, offset=offset)
        if record_type == 'archives':
            source, prefix = 'practice_archives a', 'a'
            columns = 'a.archive_id,a.thread_id,a.question,a.topic,a.status,a.assessment,a.created_at,a.updated_at'
            clauses, values = ['a.user_id=?'], [self.user_id]
            time_field = 'created_at'
        else:
            source = ('practice_attempts t JOIN practice_archives a '
                      'ON a.user_id=t.user_id AND a.archive_id=t.archive_id')
            prefix = 't'
            columns = ('t.attempt_id,t.archive_id,t.attempt_number,t.answer,t.feedback,t.status,t.assessment,'
                       't.created_at,t.updated_at,a.thread_id,a.topic,a.question')
            clauses, values = ['t.user_id=?', 'a.user_id=?'], [self.user_id, self.user_id]
            time_field = 'submitted_at'
        if archive_id:
            clauses.append('a.archive_id=?')
            values.append(archive_id)
        if attempt_id:
            clauses.append('t.attempt_id=?')
            values.append(attempt_id)
        if topics:
            clauses.append('record_casefold(a.topic) IN ('+','.join('?' for _ in topics)+')')
            values.extend(topics)
        extra, parameters = conditions(options, topic_column='a.topic',
            status_column=prefix+'.status', time_column=prefix+'.created_at')
        with self._connect() as db:
            result = page(db, source=source, columns=columns, clauses=clauses+extra, values=values+parameters,
                time_column=prefix+'.created_at', tie_column=prefix+'.rowid', options=options)
        for row in result['records']:
            row['assessment'] = json.loads(row['assessment'])
        result['query'].update(record_type=record_type, archive_id=archive_id, time_field=time_field,
                               topics_exact=topics, attempt_id=attempt_id)
        return result
