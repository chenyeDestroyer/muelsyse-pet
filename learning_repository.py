"""学习记录存储：独立于模型、窗口和对话 checkpoint。"""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from companion_harness import store_backend as storage

STATUS_LABELS = {'learning': '学习中', 'review': '待复习', 'understood': '已理解'}


@dataclass
class LearningRecord:
    record_id: int
    topic: str
    status: str
    detail: str
    created_at: str


class LearningRepository:
    def __init__(self, database: Path, user_id: str):
        self.database = Path(database)
        self.user_id = user_id.strip()
        if not self.user_id:
            raise ValueError('用户 ID 不能为空')

    def _connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        db = storage.connect(self.database, timeout=10)
        db.execute('''CREATE TABLE IF NOT EXISTS learning_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL, topic TEXT NOT NULL, topic_key TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('learning','review','understood')),
            detail TEXT NOT NULL, created_at TEXT NOT NULL
        )''')
        db.execute('CREATE INDEX IF NOT EXISTS learning_user_topic ON learning_records(user_id, topic_key, id)')
        return db

    def _reminder_db(self):
        db = self._connect()
        db.row_factory = storage.Row
        db.execute('''CREATE TABLE IF NOT EXISTS review_reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            operation_key TEXT NOT NULL, topic TEXT NOT NULL, due_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled', created_at TEXT NOT NULL,
            UNIQUE(user_id, operation_key))''')
        return db

    @staticmethod
    def _utc_time(value):
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError as error:
                raise ValueError('复习时间格式无效') from error
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('复习时间需要包含时区')
        return value.astimezone(timezone.utc).isoformat(timespec='seconds')

    def create_review_reminder(self, topic, due_at, operation_key):
        """用户明确设置单次复习；相同操作键重试保持同一条记录。"""
        if not isinstance(topic, str) or not 1 <= len(topic.strip()) <= 200:
            raise ValueError('复习主题须为1至200字符')
        if not isinstance(operation_key, str) or not 1 <= len(operation_key.strip()) <= 100:
            raise ValueError('缺少有效操作编号')
        topic, operation_key, due_at = topic.strip(), operation_key.strip(), self._utc_time(due_at)
        db = self._reminder_db()
        try:
            with db:
                db.execute('INSERT OR IGNORE INTO review_reminders(user_id,operation_key,topic,due_at,created_at) VALUES(?,?,?,?,?)',
                           (self.user_id,operation_key,topic,due_at,self._utc_time(datetime.now(timezone.utc))))
                row = db.execute('SELECT id,topic,due_at,status FROM review_reminders WHERE user_id=? AND operation_key=?',
                                 (self.user_id,operation_key)).fetchone()
                if row['topic'] != topic or row['due_at'] != due_at:
                    raise ValueError('同一操作编号不能用于不同的复习提醒')
                return dict(row)
        finally:
            db.close()

    def review_reminders(self, now=None):
        """运行中的学习界面检查到期；已到期的事件保留到用户完成。"""
        now = self._utc_time(now or datetime.now(timezone.utc))
        db = self._reminder_db()
        try:
            with db:
                db.execute("UPDATE review_reminders SET status='due' WHERE user_id=? AND status='scheduled' AND due_at<=?",
                           (self.user_id,now))
                return [dict(row) for row in db.execute(
                    "SELECT id,topic,due_at,status FROM review_reminders WHERE user_id=? AND status IN ('scheduled','due') ORDER BY due_at,id LIMIT 100",
                    (self.user_id,))]
        finally:
            db.close()

    def complete_review_reminder(self, reminder_id):
        if type(reminder_id) is not int or reminder_id <= 0:
            raise ValueError('提醒编号无效')
        db = self._reminder_db()
        try:
            with db:
                return bool(db.execute("UPDATE review_reminders SET status='completed' WHERE user_id=? AND id=? AND status IN ('scheduled','due')",
                                       (self.user_id,reminder_id)).rowcount)
        finally:
            db.close()

    def record(self, topic: str, status: str, detail: str = '') -> LearningRecord:
        topic = topic.strip()
        if not topic:
            raise ValueError('请提供学习主题')
        if len(topic) > 200:
            raise ValueError('主题最多 200 字符')
        if not isinstance(detail, str):
            raise ValueError('学习详情须为文本')
        if status not in STATUS_LABELS:
            raise ValueError('状态只能是学习中、待复习或已理解')
        created = datetime.now().astimezone().isoformat(timespec='seconds')
        # 每次明确记录都追加一条，旧历史不被覆盖。
        db = self._connect()
        try:
            with db:
                cursor = db.execute('INSERT INTO learning_records(user_id,topic,topic_key,status,detail,created_at) VALUES (?,?,?,?,?,?)',
                                    (self.user_id, topic, topic.casefold(), status, detail, created))
                record_id = cursor.lastrowid
        finally:
            db.close()
        return LearningRecord(record_id, topic, status, detail, created)

    def recent(self, limit: int = 20) -> list[LearningRecord]:
        db = self._connect()
        try:
            rows = db.execute('SELECT id,topic,status,detail,created_at FROM learning_records WHERE user_id=? ORDER BY id DESC LIMIT ?',
                              (self.user_id, limit)).fetchall()
            return [LearningRecord(*row) for row in rows]
        finally:
            db.close()

    def pending_review(self, limit: int = 20) -> list[LearningRecord]:
        from learning_observations import LearningObservations
        rows = LearningObservations(self).profile(review_only=True, limit=limit)['records']
        return [LearningRecord(**{k:r[k] for k in ('record_id','topic','status','detail','created_at')}) for r in rows]

    def query(self, *, topic='', filter_status=None, start_time='', end_time='', order='desc',
              limit=20, offset=0, latest_only=False, topics_exact=None, exclude_paused=False):
        """history查历史事件；latest_only先取每主题最新状态，再筛选，避免旧状态复活。"""
        from record_queries import query_options, conditions, page
        from record_sources import exact_topics
        topics = exact_topics(topics_exact)
        if type(latest_only) is not bool:
            raise ValueError('latest_only须为布尔值')
        options = query_options(topic=topic, filter_status=filter_status, allowed_statuses=STATUS_LABELS,
            start_time=start_time, end_time=end_time, order=order, limit=limit, offset=offset)
        clauses, values = ['r.user_id=?'], [self.user_id]
        if topics:
            clauses.append('record_casefold(r.topic) IN ('+','.join('?' for _ in topics)+')')
            values.extend(topics)
        if latest_only:
            clauses.append('r.id IN (SELECT max(id) FROM learning_records WHERE user_id=? GROUP BY topic_key)')
            values.append(self.user_id)
        if exclude_paused:
            from learning_observations import LearningObservations
            LearningObservations(self).connect().close()
            clauses.append("COALESCE((SELECT o.review_preference FROM learning_observations o WHERE o.user_id=r.user_id AND o.topic_key=r.topic_key AND o.review_preference IS NOT NULL ORDER BY o.id DESC LIMIT 1),'enabled')!='paused'")
        extra, parameters = conditions(options, topic_column='r.topic', status_column='r.status', time_column='r.created_at')
        db = self._connect()
        db.row_factory = storage.Row
        try:
            result = page(db, source='learning_records r',
                columns='r.id AS record_id,r.topic,r.status,r.detail,r.created_at',
                clauses=clauses+extra, values=values+parameters, time_column='r.created_at',
                tie_column='r.id', options=options)
        finally:
            db.close()
        result['query'].update(record_type='learning_records', time_field='created_at', latest_only=latest_only,
                               topics_exact=topics)
        return result
