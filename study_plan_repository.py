"""长期学习计划与会话绑定；同一数据库独立表，不改旧业务表。"""
from resource_errors import MissingRecordError
from contextlib import contextmanager
import json
from pathlib import Path
from companion_harness import store_backend as storage
from datetime import datetime, timezone


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class StudyPlanRepository:
    def __init__(self, path, user_id):
        self.path, self.user_id = Path(path), user_id.strip()
        if not self.user_id:
            raise ValueError('用户不能为空')

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = storage.connect(self.path, timeout=10)
        db.row_factory = storage.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS study_plans (
                    user_id TEXT NOT NULL, plan_id TEXT NOT NULL, data TEXT NOT NULL,
                    revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id,plan_id));
                CREATE TABLE IF NOT EXISTS study_plan_sessions (
                    user_id TEXT NOT NULL, thread_id TEXT NOT NULL, plan_id TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'study', intake_active INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,thread_id));
                CREATE TABLE IF NOT EXISTS study_plan_events (
                    user_id TEXT NOT NULL, thread_id TEXT NOT NULL, event_id TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY(user_id,thread_id,event_id));
                CREATE TABLE IF NOT EXISTS study_plan_practices (
                    user_id TEXT NOT NULL, archive_id TEXT NOT NULL, plan_id TEXT NOT NULL,
                    stage_index INTEGER NOT NULL, PRIMARY KEY(user_id,archive_id),
                    FOREIGN KEY(user_id,plan_id) REFERENCES study_plans(user_id,plan_id));
                CREATE TABLE IF NOT EXISTS study_plan_focus_events (
                    user_id TEXT NOT NULL, thread_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    PRIMARY KEY(user_id,thread_id,event_id));
            ''')
            with db:
                yield db
        finally:
            db.close()

    def _read(self, db, plan_id):
        row = db.execute('SELECT * FROM study_plans WHERE user_id=? AND plan_id=?', (self.user_id, plan_id)).fetchone()
        if row is None:
            raise MissingRecordError('找不到该用户的学习计划')
        return {**json.loads(row['data']), 'revision': row['revision']}

    def read(self, plan_id):
        with self.connect() as db:
            result = self._read(db, plan_id)
            result['practices'] = [dict(r) for r in db.execute(
                'SELECT archive_id,stage_index FROM study_plan_practices WHERE user_id=? AND plan_id=? ORDER BY rowid',
                (self.user_id, plan_id))]
            return result

    def snapshot(self, thread_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM study_plan_sessions WHERE user_id=? AND thread_id=?', (self.user_id, thread_id)).fetchone()
            session = dict(row) if row else {'plan_id': '', 'mode': 'study', 'intake_active': 0, 'revision': 0}
            return {'session': session, 'plan': self._read(db, session['plan_id']) if session['plan_id'] else None}

    def recent(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                'SELECT data FROM study_plans WHERE user_id=? ORDER BY updated_at DESC,rowid DESC LIMIT 20', (self.user_id,))]

    def cached(self, thread_id, event_id):
        with self.connect() as db:
            row = db.execute('SELECT result FROM study_plan_events WHERE user_id=? AND thread_id=? AND event_id=?',
                             (self.user_id, thread_id, event_id)).fetchone()
            return json.loads(row[0]) if row else None

    def commit(self, thread_id, event_id, before, session, plan, result, changed=False, practice_link=None):
        """模型调用在事务外；提交时校验版本，避免跨会话覆盖及重试推进两次。"""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            cached = db.execute('SELECT result FROM study_plan_events WHERE user_id=? AND thread_id=? AND event_id=?',
                                (self.user_id, thread_id, event_id)).fetchone()
            if cached:
                return json.loads(cached[0])
            row = db.execute('SELECT revision FROM study_plan_sessions WHERE user_id=? AND thread_id=?', (self.user_id, thread_id)).fetchone()
            if (row[0] if row else 0) != before['session']['revision']:
                raise ValueError('会话计划刚刚发生变化，请重新查看计划')
            if plan:
                row = db.execute('SELECT revision FROM study_plans WHERE user_id=? AND plan_id=?', (self.user_id, plan['plan_id'])).fetchone()
                if (row[0] if row else 0) != plan.get('revision', 0):
                    raise ValueError('学习计划已在其他会话更新，请重新查看计划')
                if practice_link:
                    archive=practice_link['archive_id'];index=practice_link['stage_index'];sid=practice_link['stage_id']
                    existing=db.execute('SELECT plan_id,stage_index FROM study_plan_practices WHERE user_id=? AND archive_id=?',
                        (self.user_id,archive)).fetchone()
                    if existing and (existing['plan_id']!=plan['plan_id'] or existing['stage_index']!=index):
                        raise ValueError('练习已关联其他计划或阶段，不能改写归属')
                    binding=db.execute('SELECT * FROM lab_practice_bindings WHERE user_id=? AND archive_id=?',
                        (self.user_id,archive)).fetchone()
                    if binding and binding['plan_id'] and (binding['plan_id']!=plan['plan_id'] or binding['stage_id']!=sid):
                        raise ValueError('练习的原始阶段归属不可改写')
                    db.execute('INSERT OR IGNORE INTO study_plan_practices VALUES(?,?,?,?)',(self.user_id,archive,plan['plan_id'],index))
                    if binding:
                        db.execute('UPDATE lab_practice_bindings SET plan_id=?,stage_id=?,stage_index=?,plan_revision=?,track_progress=? WHERE user_id=? AND archive_id=?',
                            (plan['plan_id'],sid,index,plan['revision'],int(plan.get('track_progress',True)),self.user_id,archive))
                    else:
                        record=db.execute('SELECT thread_id,source_key FROM practice_archives WHERE user_id=? AND archive_id=?',(self.user_id,archive)).fetchone()
                        db.execute('INSERT INTO lab_practice_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                            (self.user_id,archive,record['thread_id'],practice_link['message_id'],plan['plan_id'],sid,index,plan['revision'],'','',int(plan.get('track_progress',True))))
                if changed:
                    old=before.get('plan')
                    if old and old['plan_id']==plan['plan_id']:
                        positions={s.get('id',f'stage-{i}'):i for i,s in enumerate(plan['stages'])}
                        moves=[(i,positions.get(s.get('id',f'stage-{i}'),i)) for i,s in enumerate(old['stages'])]
                        if any(a!=b for a,b in moves):
                            cases=' '.join('WHEN ? THEN ?' for _ in moves)
                            params=[v for pair in moves for v in pair]
                            db.execute('UPDATE study_plan_practices SET stage_index=CASE stage_index '+cases+
                                       ' ELSE stage_index END WHERE user_id=? AND plan_id=?',
                                       (*params,self.user_id,plan['plan_id']))
                    revision = plan.get('revision', 0) + 1
                    stored = {k: v for k, v in plan.items() if k not in ('revision', 'practices')}
                    db.execute('INSERT INTO study_plans VALUES(?,?,?,?,?) ON CONFLICT(user_id,plan_id) DO UPDATE SET data=excluded.data,revision=excluded.revision,updated_at=excluded.updated_at',
                               (self.user_id, plan['plan_id'], json.dumps(stored, ensure_ascii=False), revision, stamp()))
            db.execute('INSERT INTO study_plan_sessions VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,thread_id) DO UPDATE SET plan_id=excluded.plan_id,mode=excluded.mode,intake_active=excluded.intake_active,revision=excluded.revision',
                       (self.user_id, thread_id, session['plan_id'], session['mode'], int(session['intake_active']), session['revision'] + 1))
            db.execute('INSERT INTO study_plan_events VALUES(?,?,?,?)', (self.user_id, thread_id, event_id, json.dumps(result, ensure_ascii=False)))
            return result

    def link_practice(self, plan_id, stage_index, archive_id):
        with self.connect() as db:
            plan = self._read(db, plan_id)
            if not 0 <= stage_index < len(plan['stages']):
                raise ValueError('学习阶段无效')
            exists = db.execute('SELECT 1 FROM practice_archives WHERE user_id=? AND archive_id=?', (self.user_id, archive_id)).fetchone()
            if not exists:
                raise KeyError('练习档案不存在')
            db.execute('INSERT OR IGNORE INTO study_plan_practices VALUES(?,?,?,?)', (self.user_id, archive_id, plan_id, stage_index))

    def update_focus(self, thread_id, event_id, before, text, question):
        """只改展示摘要；相同消息重试与过期阶段均跳过，不影响讲解任务。"""
        expected = before.get('plan')
        if (not event_id or not expected or expected['status'] != 'active'
                or before['session']['mode'] != 'study' or not isinstance(text, str)
                or not text.strip() or len(text.strip()) > 80 or not isinstance(question, str)):
            return False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM study_plan_focus_events WHERE user_id=? AND thread_id=? AND event_id=?',
                          (self.user_id, thread_id, event_id)).fetchone():
                return False
            session = db.execute('SELECT * FROM study_plan_sessions WHERE user_id=? AND thread_id=?',
                                 (self.user_id, thread_id)).fetchone()
            if (not session or session['mode'] != 'study' or session['plan_id'] != expected['plan_id']
                    or session['revision'] != before['session']['revision']):
                return False
            plan = self._read(db, expected['plan_id'])
            if (plan['status'] != 'active' or plan['revision'] != expected['revision']
                    or plan['current_stage'] != expected['current_stage']):
                return False
            now = stamp()
            plan['current_focus'] = {'stage_index': plan['current_stage'], 'text': text.strip(),
                                     'question': question, 'source_event_id': event_id, 'updated_at': now}
            revision = plan.pop('revision') + 1
            db.execute('UPDATE study_plans SET data=?,revision=?,updated_at=? WHERE user_id=? AND plan_id=?',
                       (json.dumps(plan, ensure_ascii=False), revision, now, self.user_id, plan['plan_id']))
            db.execute('INSERT INTO study_plan_focus_events VALUES(?,?,?)', (self.user_id, thread_id, event_id))
            return True
