"""Durable task identities and attempts. Chat text is never the execution lock."""
import hashlib
import json
import os
from pathlib import Path
from companion_harness import store_backend as storage
import time
from uuid import uuid4


class JobConflict(ValueError):
    pass


TERMINAL_JOB_STATUSES = ('completed', 'superseded', 'abandoned')


class ExecutionOwner:
    """OS releases this lock after process death; an expired timer is not proof."""
    def __init__(self, path):
        self.stream = Path(path).open('a+b')
        try:
            if self.stream.seek(0, 2) == 0:
                self.stream.write(b'0')
                self.stream.flush()
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            raise JobConflict('已有执行者仍在运行，请等待停止完成') from None

    def close(self):
        if self.stream.closed:
            return
        self.stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        self.stream.close()


class JobClaim:
    def __init__(self, store, job, attempt_id, run_id, owner):
        self.store, self.job = store, job
        self.attempt_id, self.run_id, self.owner = attempt_id, run_id, owner

    def close(self):
        self.owner.close()


class JobStore:
    def __init__(self, path, user_id):
        self.path, self.user_id = Path(path), str(user_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_name(self.path.name + '.' + hashlib.sha256(self.user_id.encode()).hexdigest()[:16] + '.lock')
        if storage.initialize(self.path, 'resume_jobs', 'resume_attempts', 'resume_checkpoints'):
            return
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS resume_jobs (
                    job_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    project_id TEXT NOT NULL, thread_id TEXT NOT NULL, original_text TEXT NOT NULL,
                    origin_message_id TEXT NOT NULL, parent_id TEXT, revision INTEGER NOT NULL,
                    status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, extra TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS resume_attempts (
                    attempt_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, command_id TEXT NOT NULL,
                    run_id TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL, ended REAL,
                    usage TEXT, result TEXT, UNIQUE(job_id, command_id));
                CREATE TABLE IF NOT EXISTS resume_checkpoints (
                    job_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                    PRIMARY KEY(job_id,key));
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(resume_attempts)')}
            if 'input_text' not in columns:
                db.execute("ALTER TABLE resume_attempts ADD COLUMN input_text TEXT NOT NULL DEFAULT ''")

    def connect(self):
        from session_repository import _ClosingConnection
        db = storage.connect(self.path, timeout=10, factory=_ClosingConnection)
        db.row_factory = storage.Row
        db.execute('PRAGMA synchronous=FULL')
        return db

    def create(self, session_id, project_id, thread_id, text, message_id, parent_id=None, extra=None):
        if not isinstance(text, str) or not text.strip():
            raise JobConflict('任务要求不能为空')
        now, job_id = time.time(), uuid4().hex
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if parent_id:
                parent = db.execute('SELECT * FROM resume_jobs WHERE job_id=? AND user_id=? AND session_id=?',
                                    (parent_id, self.user_id, session_id)).fetchone()
                if parent is None or parent['project_id'] != project_id:
                    raise JobConflict('原任务不属于当前会话和项目')
                if parent['status'] == 'running':
                    raise JobConflict('请先停止原任务，再修改重跑')
            db.execute('INSERT INTO resume_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (job_id, self.user_id, session_id, str(project_id), thread_id, text, message_id,
                 parent_id, 0, 'ready', now, now, json.dumps(extra or {}, ensure_ascii=False)))
            if parent_id:
                db.execute("UPDATE resume_jobs SET status='superseded',revision=revision+1,updated=? WHERE job_id=?", (now, parent_id))
        return self.get(job_id, session_id)

    def get(self, job_id, session_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM resume_jobs WHERE job_id=? AND user_id=? AND session_id=?',
                             (job_id, self.user_id, session_id)).fetchone()
            if row is None:
                raise KeyError('任务不存在')
            result = dict(row)
            result['extra'] = json.loads(result['extra'])
            result['attempts'] = []
            for attempt in db.execute('SELECT * FROM resume_attempts WHERE job_id=? ORDER BY started', (job_id,)):
                item = dict(attempt)
                item['usage'] = json.loads(item['usage']) if item['usage'] else None
                item.pop('result', None)
                result['attempts'].append(item)
        return result

    def list(self, session_id):
        with self.connect() as db:
            ids = [row[0] for row in db.execute('''SELECT job_id FROM resume_jobs WHERE user_id=? AND session_id=?
                AND (status NOT IN ('completed','superseded','abandoned') OR job_id IN
                    (SELECT job_id FROM (SELECT job_id FROM resume_jobs WHERE user_id=? AND session_id=? ORDER BY updated DESC LIMIT 3) recent_jobs))
                ORDER BY updated DESC''', (self.user_id, session_id, self.user_id, session_id))]
        result = [self.get(identifier, session_id) for identifier in ids]
        try:
            owner = ExecutionOwner(self.lock_path)
        except JobConflict:
            owner = None
        if owner:
            owner.close()
            for item in result:
                if item['status'] == 'running':
                    item['status'] = 'interrupted'  # Read-only presentation; claim checks OS ownership again.
        for item in result:
            item['progress'] = self.load(item['job_id'], 'progress', {})
            item['partial_answer'] = self.load(item['job_id'], 'partial_answer', '')
            for attempt in item['attempts']:
                if attempt['status'] == 'running' and item['status'] == 'interrupted':
                    attempt['status'] = 'interrupted'
                if attempt['status'] == 'interrupted':
                    path = self.load(item['job_id'], 'usage:' + attempt['attempt_id'])
                    if path:
                        from agent_core.usage import UsageLedger
                        attempt['usage'] = UsageLedger.recover(path).snapshot()
        return result

    def claim(self, job_id, session_id, revision, command_id, owner=None, input_text=None, run_id=None):
        if not isinstance(command_id, str) or not 1 <= len(command_id) <= 100:
            raise JobConflict('续跑动作编号无效')
        owner = owner or ExecutionOwner(self.lock_path)
        try:
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT * FROM resume_jobs WHERE job_id=? AND user_id=? AND session_id=?',
                                 (job_id, self.user_id, session_id)).fetchone()
                if row is None:
                    raise KeyError('任务不存在')
                if row['revision'] != revision:
                    raise JobConflict('任务状态已变化，请刷新后重试')
                if row['status'] in TERMINAL_JOB_STATUSES:
                    raise JobConflict('任务已完成、已放弃或已有修改版本；如需再做，请修改后重跑')
                if db.execute('SELECT 1 FROM resume_attempts WHERE job_id=? AND command_id=?', (job_id, command_id)).fetchone():
                    raise JobConflict('本次继续动作已处理，请刷新任务进度')
                # A previous owner died. Its attempt and known usage remain intact.
                db.execute("UPDATE resume_attempts SET status='interrupted', ended=? WHERE job_id=? AND status='running'", (time.time(), job_id))
                attempt_id, run_id, now = uuid4().hex, run_id or uuid4().hex, time.time()
                db.execute("UPDATE resume_jobs SET revision=revision+1,status='running',updated=? WHERE job_id=?", (now, job_id))
                db.execute('''INSERT INTO resume_attempts
                    (attempt_id,job_id,command_id,run_id,status,started,ended,usage,result,input_text)
                    VALUES (?,?,?,?,?,?,?,?,?,?)''',
                    (attempt_id, job_id, command_id, run_id, 'running', now, None, None, None,
                     row['original_text'] if input_text is None else input_text))
            return JobClaim(self, self.get(job_id, session_id), attempt_id, run_id, owner)
        except BaseException:
            owner.close()
            raise

    def followup_candidates(self, session_id):
        """历史可查阅；默认续聊只提供尚未结束且不是临时路由壳的任务。"""
        return [item for item in self.list(session_id)
                if item['status'] not in TERMINAL_JOB_STATUSES
                and not item['extra'].get('followup_candidates')][:8]

    def finish(self, claim, result):
        status = result.get('status', 'failed')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE resume_attempts SET status=?,ended=?,usage=?,result=? WHERE attempt_id=?',
                (status, time.time(), json.dumps(result.get('usage')), json.dumps(result, ensure_ascii=False, default=str), claim.attempt_id))
            db.execute('UPDATE resume_jobs SET status=?,revision=revision+1,updated=? WHERE job_id=? AND user_id=?',
                       (status, time.time(), claim.job['job_id'], self.user_id))

    def observe_usage(self, claim, usage):
        with self.connect() as db:
            db.execute('UPDATE resume_attempts SET usage=? WHERE attempt_id=?', (json.dumps(usage), claim.attempt_id))

    def command(self, command_id):
        if not command_id:
            return None
        with self.connect() as db:
            row = db.execute('''SELECT a.run_id,j.job_id,j.session_id,j.original_text,a.input_text FROM resume_attempts a
                JOIN resume_jobs j ON j.job_id=a.job_id WHERE a.command_id=? AND j.user_id=?''', (command_id, self.user_id)).fetchone()
        return dict(row) if row else None

    def add_sources(self, claim, attachment_ids=(), image_ref=''):
        """同job调整也持久保留用户新增资料，不依赖暂存的本轮参数。"""
        if claim.owner.stream.closed:
            raise JobConflict('执行锁已释放，不能补充任务资料')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT extra FROM resume_jobs WHERE job_id=? AND user_id=?',
                           (claim.job['job_id'],self.user_id)).fetchone()
            extra=json.loads(row['extra'])
            extra['attachment_ids']=list(dict.fromkeys(extra.get('attachment_ids',[])+list(attachment_ids)))
            extra['image_refs']=list(dict.fromkeys(x for x in
                extra.get('image_refs',[])+[extra.get('image_ref',''),image_ref] if x))
            if image_ref:extra['image_ref']=image_ref
            db.execute('UPDATE resume_jobs SET extra=? WHERE job_id=? AND user_id=?',
                       (json.dumps(extra,ensure_ascii=False),claim.job['job_id'],self.user_id))
        claim.job['extra']=extra

    def continue_claim(self, claim, target_id, revision, user_update=None):
        """Bind the accepted input to an old task; keep the same run, ledger and OS owner."""
        source = claim.job
        if source['job_id'] == target_id:
            return
        now = time.time()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            target = db.execute('SELECT * FROM resume_jobs WHERE job_id=? AND user_id=? AND session_id=?',
                (target_id, self.user_id, source['session_id'])).fetchone()
            if (target is None or target['project_id'] != source['project_id'] or
                    target['thread_id'] != source['thread_id'] or target['revision'] != revision or
                    target['status'] in TERMINAL_JOB_STATUSES):
                raise JobConflict('续聊目标已变化或不属于当前范围，请刷新后重试')
            db.execute("UPDATE resume_attempts SET status='interrupted',ended=? WHERE job_id=? AND status='running'",
                       (now, target_id))
            db.execute('UPDATE resume_attempts SET job_id=? WHERE attempt_id=? AND job_id=?',
                       (target_id, claim.attempt_id, source['job_id']))
            db.execute("UPDATE resume_jobs SET status='superseded',revision=revision+1,updated=? WHERE job_id=?",
                       (now, source['job_id']))
            db.execute("UPDATE resume_jobs SET status='running',revision=revision+1,updated=? WHERE job_id=?",
                       (now, target_id))
            extra = json.loads(target['extra'])
            extra['attachment_ids'] = list(dict.fromkeys(extra.get('attachment_ids', []) + source['extra'].get('attachment_ids', [])))
            images = extra.get('image_refs', []) + [extra.get('image_ref', ''), source['extra'].get('image_ref', '')]
            extra['image_refs'] = list(dict.fromkeys(x for x in images if x))
            db.execute('UPDATE resume_jobs SET extra=? WHERE job_id=?', (json.dumps(extra, ensure_ascii=False), target_id))
            # The routing call has already used this journal. Move its link, not its usage events.
            db.execute('''INSERT OR REPLACE INTO resume_checkpoints
                SELECT ?,key,value FROM resume_checkpoints WHERE job_id=? AND key=?''',
                (target_id, source['job_id'], 'usage:' + claim.attempt_id))
            db.execute('''INSERT OR REPLACE INTO resume_checkpoints SELECT ?,key,value FROM resume_checkpoints
                          WHERE job_id=? AND key=?''', (target_id, source['job_id'], 'skill-selection:'+claim.run_id))
            if user_update and source['extra'].get('selected_skill_versions'):
                db.execute("INSERT OR REPLACE INTO resume_checkpoints VALUES (?,'requested_skill_versions',?)",
                           (target_id, json.dumps(source['extra']['selected_skill_versions'])))
            if user_update:
                row = db.execute("SELECT value FROM resume_checkpoints WHERE job_id=? AND key='user_updates'",
                                 (target_id,)).fetchone()
                updates = json.loads(row['value']) if row else []
                if user_update not in updates:
                    updates.append(user_update)
                db.execute("INSERT OR REPLACE INTO resume_checkpoints VALUES (?,'user_updates',?)",
                           (target_id, json.dumps(updates, ensure_ascii=False)))
        claim.job = self.get(target_id, source['session_id'])

    def abandon(self, claim, targets, message_id, text):
        """在本轮持有执行锁时批量结束明确放弃的旧任务；不删除成果或改写过去结果。"""
        if not targets:
            return
        if claim.owner.stream.closed:
            raise JobConflict('本轮执行锁已释放，不能更改旧任务')
        source, now = claim.job, time.time()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            attempt = db.execute('SELECT status,job_id FROM resume_attempts WHERE attempt_id=?',
                                 (claim.attempt_id,)).fetchone()
            if not attempt or attempt['status'] != 'running' or attempt['job_id'] != source['job_id']:
                raise JobConflict('本轮已结束，不能更改旧任务')
            for item in targets:
                row = db.execute('SELECT * FROM resume_jobs WHERE job_id=? AND user_id=? AND session_id=?',
                    (item['job_id'], self.user_id, source['session_id'])).fetchone()
                if (not row or row['job_id'] == source['job_id'] or
                        row['project_id'] != source['project_id'] or row['thread_id'] != source['thread_id'] or
                        row['revision'] != item['revision'] or row['status'] in TERMINAL_JOB_STATUSES):
                    raise JobConflict('待放弃任务已变化或不属于当前范围，原任务未改动')
            for item in targets:
                # 当前claim持有用户执行锁，遗留running尝试来自已退出的执行者。
                db.execute("UPDATE resume_attempts SET status='interrupted',ended=? WHERE job_id=? AND status='running'",
                           (now, item['job_id']))
                db.execute("UPDATE resume_jobs SET status='abandoned',revision=revision+1,updated=? WHERE job_id=?",
                           (now, item['job_id']))
                db.execute('INSERT OR REPLACE INTO resume_checkpoints VALUES (?,?,?)',
                    (item['job_id'], 'abandonment', json.dumps({'message_id': message_id, 'text': text,
                        'request_job_id': source['job_id'], 'at': now}, ensure_ascii=False)))

    def load(self, job_id, key, default=None):
        with self.connect() as db:
            row = db.execute('''SELECT c.value FROM resume_checkpoints c JOIN resume_jobs j ON j.job_id=c.job_id
                WHERE c.job_id=? AND c.key=? AND j.user_id=?''', (job_id, key, self.user_id)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, job_id, key, value):
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM resume_jobs WHERE job_id=? AND user_id=?', (job_id, self.user_id)).fetchone():
                raise KeyError('任务不存在')
            db.execute('INSERT INTO resume_checkpoints VALUES (?,?,?) ON CONFLICT(job_id,key) DO UPDATE SET value=excluded.value',
                       (job_id, key, json.dumps(value, ensure_ascii=False, allow_nan=False)))

    def items(self, job_id, prefix):
        with self.connect() as db:
            rows = db.execute('''SELECT c.key,c.value FROM resume_checkpoints c JOIN resume_jobs j ON j.job_id=c.job_id
                WHERE c.job_id=? AND j.user_id=? AND substr(c.key,1,?)=? ORDER BY c.key''',
                (job_id, self.user_id, len(prefix), prefix)).fetchall()
        return [(row[0], json.loads(row[1])) for row in rows]
