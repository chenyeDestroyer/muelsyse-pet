"""用户输入队列：与普通聊天正文分开保存，接收不等于开始执行。"""
import json
import time
from uuid import uuid4

from .jobs import JobConflict


class InputStore:
    MAX_PENDING = 32
    OPEN = ('pending', 'queued', 'steer', 'held', 'dispatching', 'running')

    def __init__(self, jobs):
        self.jobs = jobs
        from companion_harness import store_backend as storage
        if storage.initialize(jobs.path, 'conversation_inputs'):
            return
        with jobs.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS conversation_inputs (
                input_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
                command_id TEXT NOT NULL, body TEXT NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL,
                target_run_id TEXT NOT NULL, target_job_id TEXT NOT NULL, created REAL NOT NULL,
                error TEXT NOT NULL DEFAULT '', resolved_mode TEXT NOT NULL DEFAULT '', UNIQUE(user_id,command_id))''')
            if 'resolved_mode' not in {row['name'] for row in db.execute('PRAGMA table_info(conversation_inputs)')}:
                db.execute("ALTER TABLE conversation_inputs ADD COLUMN resolved_mode TEXT NOT NULL DEFAULT ''")
            if 'waiting_run_id' not in {row['name'] for row in db.execute('PRAGMA table_info(conversation_inputs)')}:
                db.execute("ALTER TABLE conversation_inputs ADD COLUMN waiting_run_id TEXT NOT NULL DEFAULT ''")
                db.execute('UPDATE conversation_inputs SET waiting_run_id=target_run_id')

    @staticmethod
    def _row(row):
        if row is None: return None
        item = dict(row); item['body'] = json.loads(item['body'])
        return item

    def get(self, input_id):
        with self.jobs.connect() as db:
            return self._row(db.execute('SELECT * FROM conversation_inputs WHERE input_id=? AND user_id=?',
                                       (input_id,self.jobs.user_id)).fetchone())

    def enqueue(self, session, body, mode, target_run='', target_job=''):
        if mode not in ('auto','queue','steer'):raise ValueError('输入方式无效')
        command = body.get('command_id') or uuid4().hex
        body = {**body, 'command_id':command}
        encoded = json.dumps(body,ensure_ascii=False,sort_keys=True,allow_nan=False)
        state = {'auto':'pending','queue':'queued','steer':'steer'}[mode]
        with self.jobs.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM conversation_inputs WHERE user_id=? AND command_id=?',
                             (self.jobs.user_id,command)).fetchone()
            if old:
                if old['session_id'] != session or old['body'] != encoded or old['mode'] != mode:
                    raise JobConflict('相同输入编号不能更换会话、内容或处理方式')
                return self._row(old), False
            count = db.execute("SELECT COUNT(*) FROM conversation_inputs WHERE user_id=? AND state IN ('pending','queued','steer','held','dispatching','running')",
                               (self.jobs.user_id,)).fetchone()[0]
            if count >= self.MAX_PENDING: raise JobConflict('待处理输入已达到32项，请先处理或取消队列')
            identifier = uuid4().hex
            db.execute('INSERT INTO conversation_inputs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (identifier,self.jobs.user_id,session,command,encoded,mode,state,target_run,target_job,time.time(),'',
                        mode if mode!='auto' else '',target_run))
        return self.get(identifier), True

    def list(self, session=None, *, states=OPEN, target_run=None):
        parameters = [self.jobs.user_id,*states]
        sql = 'SELECT * FROM conversation_inputs WHERE user_id=? AND state IN ('+','.join('?' for _ in states)+')'
        if session is not None: sql += ' AND session_id=?'; parameters.append(session)
        if target_run is not None: sql += ' AND target_run_id=?'; parameters.append(target_run)
        with self.jobs.connect() as db:
            return [self._row(row) for row in db.execute(sql+' ORDER BY created,rowid',parameters)]

    def transition(self, identifier, state, *, allowed, error='', resolved_mode=None):
        with self.jobs.connect() as db:
            changed = db.execute('UPDATE conversation_inputs SET state=?,error=?,resolved_mode=COALESCE(?,resolved_mode) WHERE input_id=? AND user_id=? AND state IN ('+
                ','.join('?' for _ in allowed)+')', (state,error,resolved_mode,identifier,self.jobs.user_id,*allowed)).rowcount
        return bool(changed)

    def hold(self, session, reason, *, target_run=None):
        for item in self.list(session,states=('pending','queued','steer')):
            if target_run is None or item['waiting_run_id']==target_run:
                self.transition(item['input_id'],'held',allowed=(item['state'],),error=reason)

    def retarget_waiting(self, run_id):
        # 新worker接管队列的等待关系；任务归属仍由target_job_id固定。
        with self.jobs.connect() as db:
            db.execute("UPDATE conversation_inputs SET waiting_run_id=? WHERE user_id=? AND state IN ('pending','queued','steer')",
                       (run_id,self.jobs.user_id))

    def recover(self):
        # 启动时不能假定旧worker仍存在，也不能自动重放可能已开始的输入。
        with self.jobs.connect() as db:
            db.execute("UPDATE conversation_inputs SET state='held',error='process_restarted' WHERE user_id=? AND state IN ('pending','queued','steer','dispatching','running')",
                       (self.jobs.user_id,))

    @staticmethod
    def public(item):
        return {'input_id':item['input_id'],'session_id':item['session_id'],'state':item['state'],
                'mode':item['mode'],'message':item['body']['message'],'error':item['error'],
                'target_job_id':item['target_job_id'],'resolved_mode':item['resolved_mode']}
