"""实验练习事务：固定阶段、保存原始作答、登记待同步事件与真实学习证据。"""
from resource_errors import MissingEventError
import hashlib
import json
import re
from datetime import datetime, timezone

from .context import writes_forbidden, policy_text
from .permissions import instruction_text
from .practice_errors import PracticeValidationError


def stamp():
    """输入：无。返回：UTC 时间文本。作用：记录事实发生时间，不表示复习到期时间。"""
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def identifier(*parts):
    """输入：业务身份的组成部分。返回：稳定编号。作用：重复处理同一消息不会生成新作答。"""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()[:24]


def _requests_one_practice(text):
    """只把明确的单题请求合并；多份、分别出题、替换或修订都有各自的业务身份。"""
    command = instruction_text(text)
    quantities = re.findall(r'([一二两三四五六七八九十多几\d]+)\s*(?:道|题)', command)
    if quantities not in (['一'], ['1']):
        return False
    return not re.search(r'各(?:自)?(?:出|做|保存)?\s*[一1]|分别|每(?:人|组|个)|[两二三四五六七八九十多几2-9]\s*份|副本|'
                         r'重(?:出|编)|重新(?:生成|出|设计)|改编|替换|修订|重写', command)


def _requires_stage_practice(text):
    """识别直接要求阶段归属的肯定分句；引文、禁止推进、否定绑定均非此要求。"""
    clauses = re.split(r'[，,。；;！？!?\n]|但是|但|不过', instruction_text(text))
    for clause in clauses:
        if re.search(r'不要|不用|无需|不必|不想|不绑定|不关联|请勿|别', clause):
            continue
        if re.search(r'(?:给|为|按|针对)(?:这个|本|当前)阶段.{0,32}(?:出|创建|生成|保存).{0,12}(?:题|练习)'
                     r'|(?:创建|生成|保存|出)(?:一[道份个组套])?(?:这个|本|当前)阶段(?:的)?(?:练习|题目|习题|判断题|选择题)'
                     r'|(?:题目?|练习)(?:要|需|必须)?(?:显式)?(?:绑定|关联)(?:到)?(?:这个|本|当前)阶段', clause):
            return True
    return False


class PracticeWorkflow:
    """输入：隔离 Workspace。返回：练习服务。作用：在同一 SQLite 事务中提交相关事实。"""

    def __init__(self, workspace):
        self.workspace = workspace
        self.user_id = workspace.practice.user_id  # 与原有仓库使用相同用户，不接受模型指定用户。
        with workspace.plans.connect():  # 先创建复用的计划表；不改变正式入口的运行方式。
            pass
        connection = workspace.learning._connect()  # 创建原有学习记录表，随后关闭连接。
        connection.close()
        with workspace.practice._connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS lab_practice_bindings (
                    user_id TEXT NOT NULL, archive_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, plan_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                    stage_index INTEGER NOT NULL, plan_revision INTEGER NOT NULL,
                    reference_answer TEXT NOT NULL, rubric TEXT NOT NULL,
                    track_progress INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(user_id,archive_id),
                    FOREIGN KEY(user_id,archive_id) REFERENCES practice_archives(user_id,archive_id));
                CREATE TABLE IF NOT EXISTS lab_workflow_receipts (
                    user_id TEXT NOT NULL, operation_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    result TEXT NOT NULL, PRIMARY KEY(user_id,operation_id));
                CREATE TABLE IF NOT EXISTS lab_learning_events (
                    user_id TEXT NOT NULL, event_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    archive_id TEXT NOT NULL, attempt_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL, stage_id TEXT NOT NULL, stage_index INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id,event_id), UNIQUE(user_id,attempt_id));
                CREATE TABLE IF NOT EXISTS lab_progress_evidence (
                    user_id TEXT NOT NULL, event_id TEXT NOT NULL, plan_id TEXT NOT NULL,
                    stage_id TEXT NOT NULL, stage_index INTEGER NOT NULL, archive_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL, record_id INTEGER NOT NULL, data TEXT NOT NULL,
                    created_at TEXT NOT NULL, PRIMARY KEY(user_id,event_id));
            ''')

    def validate_turn(self, turn, action='create'):
        """输入：程序绑定的本轮上下文。返回：实际用户消息。作用：校验原文身份及只读要求。"""
        if turn is None or turn.user_id != self.user_id:
            raise ValueError('此写操作需要当前真实用户消息')
        message = self.workspace.conversation.read_message(turn.thread_id, turn.message_id)
        if message['role'] != 'user' or message['content'] != turn.original_text:
            raise ValueError('本轮消息与已保存原文不一致')
        if writes_forbidden(policy_text(turn), 'practice', action):
            raise ValueError('用户要求只读，本轮不能保存练习或进度')
        return message

    def _receipt(self, db, operation_id):
        """输入：事务和操作编号。返回：旧回执或 None。作用：让事务性重试复用实际结果。"""
        row = db.execute('SELECT * FROM lab_workflow_receipts WHERE user_id=? AND operation_id=?',
                         (self.user_id, operation_id)).fetchone()
        return dict(row) if row else None

    def _save_receipt(self, db, operation_id, fingerprint, result):
        """输入：事务、操作及真实结果。返回：结果。作用：回执与业务写入一起提交或回滚。"""
        db.execute('INSERT INTO lab_workflow_receipts VALUES(?,?,?,?)',
                   (self.user_id, operation_id, fingerprint, json.dumps(result, ensure_ascii=False)))
        return result

    def create(self, turn, topic, question, reference_answer='', rubric='', operation_key='', mode='auto'):
        """输入真实消息、题目、评分依据、操作键和模式；返回真实保存回执。

        standalone独立保存，不影响计划；stage核验启动快照与数据库当前版本后绑定。
        auto仅保留旧Python调用的行为，模型工具不会暴露此选项。
        """
        self.validate_turn(turn)
        if not isinstance(operation_key, str) or not operation_key.strip() or len(operation_key) > 120:
            raise PracticeValidationError('operation_key_required', '保存尚未执行：创建练习必须填写非空 operation_key，最多120字符；同一保存重试保持编号不变。', 'operation_key')
        if not isinstance(question, str) or not question.strip():
            raise PracticeValidationError('invalid_question', '尚未写入：question 须为非空题干。', 'question')
        if not topic.strip() or len(topic) > 200:
            raise PracticeValidationError('invalid_question',
                '尚未写入：topic须为1到200字符。请保留原 operation_key、question 和 mode，仅修正 topic 后重试；不要换操作编号。', 'topic')
        for field, value in (('reference_answer', reference_answer), ('rubric', rubric)):
            if not isinstance(value, str):
                raise PracticeValidationError('invalid_question', f'尚未写入：{field} 须为文本。', field)
        if mode not in ('auto', 'standalone', 'stage'):
            raise PracticeValidationError('invalid_mode', '请选择 standalone 普通练习或 stage 计划阶段练习。', 'mode')
        # auto只兼容旧的Python内部调用；模型工具只暴露两个明确模式。
        from study_plan_service import confirmation_only_turn
        text = policy_text(turn)
        if confirmation_only_turn(turn):
            raise PracticeValidationError('practice_not_requested',
                '本轮只确认计划。可以介绍当前阶段；等用户要求练习后再保存题目。', 'action')
        context = turn.plan_context
        if mode == 'standalone':
            # 只识别明确绑定当前阶段的措辞；“普通题，不推进阶段”仍是合法独立题。
            if _requires_stage_practice(text):
                raise PracticeValidationError('stage_binding_required',
                    '用户要求把练习绑定到当前阶段。请用 stage，无法绑定时请报告原因并保留原要求。', 'mode')
            context = {}  # 即使会话有草案或活动计划，也不把普通题偷偷绑定到计划。
        elif context and context.get('status') == 'draft':
            # 单 Agent 的工作快照可能早于同一消息中已完成的确认。只接受真实确认回执
            # 精确指向的版本，后续写事务仍会检查会话、计划、版本及阶段。
            confirmation = self.workspace.plans.cached(turn.thread_id, f'lab-plan:confirm:message:{turn.message_id}')
            if confirmation and confirmation['plan_id'] == context['plan_id']:
                latest = self.workspace.plan_service.context(turn.thread_id)
                if (latest.get('plan_id') == confirmation['plan_id']
                        and latest.get('revision') == confirmation['revision']):
                    context = latest
        if mode == 'stage' and not context:
            raise PracticeValidationError('plan_not_active', '没有活动计划，无法绑定阶段练习。请报告并等待用户选择或确认计划。', 'mode')
        if context and context.get('status') != 'active':
            reason = '计划草案尚未确认' if context.get('status') == 'draft' else '该计划没有活动阶段'
            raise PracticeValidationError('plan_not_active', reason + '。请等待有效计划，保留用户要求的练习归属。', 'mode')
        operation = 'create:' + identifier(turn.thread_id, turn.message_id, operation_key)
        fingerprint = identifier(topic, question, reference_answer, rubric, context.get('plan_id'))
        archive_id = identifier(self.user_id, turn.thread_id, operation)
        now = stamp()
        from .practice_review import CURRENT_REVIEWER
        reviewer = CURRENT_REVIEWER.get()

        def commit(review=None):
            with self.workspace.practice._connect() as db:
                db.execute('BEGIN IMMEDIATE')  # 短写事务内不调用任何模型。
                old = self._receipt(db, operation)
                if old:
                    if old['fingerprint'] != fingerprint:
                        raise PracticeValidationError('operation_key_conflict', '相同操作键不能改变原题、评分依据或计划归属；重试须保持原参数，新题须新编号。', 'operation_key')
                    return json.loads(old['result'])
                plan_id, stage_id, stage_index, revision = '', '', -1, 0
                session = db.execute('SELECT plan_id FROM study_plan_sessions WHERE user_id=? AND thread_id=?',
                                     (self.user_id, turn.thread_id)).fetchone()
                if mode != 'standalone' and not context and session and session['plan_id']:
                    raise PracticeValidationError('plan_changed', '出题期间会话绑定了计划，请主Agent重新获取计划快照后委派。', 'mode')
                if context:
                    row = db.execute('SELECT revision,data FROM study_plans WHERE user_id=? AND plan_id=?',
                                     (self.user_id, context['plan_id'])).fetchone()
                    plan = json.loads(row['data']) if row else {}
                    current_index = plan.get('current_stage', plan.get('stage_index', 0))
                    if (not row or plan.get('status') != 'active' or row['revision'] != context['revision'] or not session
                            or session['plan_id'] != context['plan_id']
                            or current_index != context['stage_index']):
                        raise PracticeValidationError('plan_changed', '计划或阶段在出题期间变化，请主Agent重新获取计划快照后委派；不得猜测版本。', 'mode')
                    plan_id, stage_index, revision = context['plan_id'], context['stage_index'], context['revision']
                    stage_id = context['stage']['id']
                if _requests_one_practice(text):
                    # 同一真实消息中，模型换操作键也不能替换已经保存的同一道题和评分依据。
                    prior = db.execute('SELECT r.result FROM lab_practice_bindings b JOIN practice_archives a '
                        'USING(user_id,archive_id) JOIN lab_workflow_receipts r ON r.user_id=a.user_id '
                        'AND r.operation_id=a.source_key WHERE b.user_id=? AND b.thread_id=? AND b.message_id=? '
                        'ORDER BY a.rowid', (self.user_id, turn.thread_id, turn.message_id)).fetchall()
                    if prior:
                        artifacts=[json.loads(row['result']) for row in prior]
                        existing=artifacts[0]
                        if (len(artifacts)!=1 or existing['question']!=question or
                                (existing['plan_id'],existing['stage_id'],existing['plan_revision'])!=(plan_id,stage_id,revision)):
                            raise PracticeValidationError('practice_already_created',
                                '本条用户消息只要求一道题，已经存在已提交的练习。新题尚未创建，请读回原题并按回执交付。',
                                'question',existing_archive_id=existing['archive_id'] if len(artifacts)==1 else None,
                                existing_archive_ids=[a['archive_id'] for a in artifacts])
                        result = {**existing, 'duplicate': True,
                                  'notice': '该用户消息请求的同一道题已保存。沿用原档案和评分依据，请按此 archive_id 交付。'}
                        return self._save_receipt(db, operation, fingerprint, result)
                if reviewer is not None and review is None:
                    return None  # 释放写锁后复核；已有回执在上面直接返回。
                # 复用正式练习表结构与状态语义；这组写入必须与阶段绑定处于同一事务。
                db.execute("UPDATE practice_archives SET status=CASE WHEN status='waiting' THEN 'replaced' ELSE 'closed' END,"
                           "end_reason='开始了新练习',updated_at=? WHERE user_id=? AND thread_id=? AND status IN ('waiting','assessed')",
                           (now, self.user_id, turn.thread_id))
                db.execute('INSERT INTO practice_archives(user_id,archive_id,thread_id,source_key,question,topic,status,created_at,updated_at) '
                           "VALUES(?,?,?,?,?,?,'waiting',?,?)",
                           (self.user_id, archive_id, turn.thread_id, operation, question, topic, now, now))
                self.workspace.practice._append(db, archive_id, operation + ':question', 'question', 'AI', question)
                db.execute('INSERT INTO lab_practice_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           (self.user_id, archive_id, turn.thread_id, turn.message_id, plan_id, stage_id,
                            stage_index, revision, reference_answer, rubric, int(context.get('track_progress', True))))
                if plan_id:
                    db.execute('INSERT INTO study_plan_practices VALUES(?,?,?,?)',
                               (self.user_id, archive_id, plan_id, stage_index))
                result = {'saved': True, 'archive_id': archive_id, 'question': question,
                          'plan_id': plan_id, 'stage_id': stage_id, 'stage_index': stage_index,
                          'plan_revision': revision,
                          'mode': 'stage' if plan_id else 'standalone'}
                if review is not None:
                    result['review'] = review
                return self._save_receipt(db, operation, fingerprint, result)

        saved = commit()
        if saved is not None:
            return saved
        from .practice_delivery import deferred_exercise
        disclosure = {'deferred_request': text} if deferred_exercise(text) else {}
        reviewed = reviewer.check(topic=topic, question=question, reference_answer=reference_answer, rubric=rubric, **disclosure)
        return commit(reviewed)

    def assess(self, turn, archive_id, feedback, verdict='uncertain', score=None, operation_key='', answer=''):
        """输入：真实提交、原题 ID、AI 反馈和判断。返回：作答/事件回执。作用：原文批改及待同步事件一起保存。"""
        message = self.validate_turn(turn, 'assess')
        if answer and answer not in message['content']:
            raise ValueError('answer 必须逐字来自用户原文，不能改写或补充；省略 answer 时保留整条原文')
        submitted_answer = answer or message['content']
        if not isinstance(feedback, str) or not feedback.strip():
            raise ValueError('反馈须为非空文本')
        if verdict not in ('correct', 'partial', 'incorrect', 'uncertain'):
            raise ValueError('无效的 AI 批改结论')
        if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100):
            raise ValueError('评分必须在0到100之间，未知时不填')
        operation = 'assess:' + archive_id + ':' + turn.message_id  # 身份不依赖模型每次生成的 operation_key。
        attempt_id = identifier(self.user_id, archive_id, turn.message_id)
        now = stamp()
        with self.workspace.practice._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            record = self.workspace.practice._get(db, archive_id)
            if record['thread_id'] != turn.thread_id:
                raise ValueError('不能在另一个会话提交这道题的答案')
            old = self._receipt(db, operation)
            if old:
                return json.loads(old['result'])  # 首次完成的批改不因模型重试改写。
            if record['status'] not in ('waiting', 'assessed'):
                raise ValueError('这份练习已结束，不能作为当前题提交')
            binding = db.execute('SELECT * FROM lab_practice_bindings WHERE user_id=? AND archive_id=?',
                                 (self.user_id, archive_id)).fetchone()
            if binding:
                origin = self.workspace.conversation.read_message(turn.thread_id, binding['message_id'])
                if message['seq'] <= origin['seq']:
                    raise ValueError('需要题目创建之后的新用户消息作为作答')
            number = db.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM practice_attempts WHERE user_id=? AND archive_id=?',
                                (self.user_id, archive_id)).fetchone()[0]
            assessment = {'source': 'ai_assessment', 'verdict': verdict, 'score': score,
                          'message_id': turn.message_id, 'notice': 'AI 批改结果，不等于已验证掌握'}
            payload = json.dumps(assessment, ensure_ascii=False)
            db.execute("INSERT INTO practice_attempts VALUES(?,?,?,?,?,?,'assessed',?,?,?,?)",
                       (self.user_id, archive_id, attempt_id, turn.message_id, number, submitted_answer,
                        feedback, payload, now, now))
            self.workspace.practice._append(db, archive_id, 'attempt:' + attempt_id + ':answer', 'answer', '用户', submitted_answer)
            self.workspace.practice._append(db, archive_id, 'attempt:' + attempt_id + ':assessment', 'assessment', 'AI', feedback)
            latest = db.execute('SELECT a.assessment FROM practice_attempts a LEFT JOIN lab_conversation_messages m '
                                'ON m.user_id=a.user_id AND m.thread_id=? AND m.message_id=a.source_key '
                                "WHERE a.user_id=? AND a.archive_id=? AND a.status='assessed' "
                                'ORDER BY COALESCE(m.seq,0) DESC,a.attempt_number DESC LIMIT 1',
                                (turn.thread_id, self.user_id, archive_id)).fetchone()[0]
            db.execute("UPDATE practice_archives SET status='assessed',assessment=?,updated_at=? WHERE user_id=? AND archive_id=?",
                       (latest, now, self.user_id, archive_id))  # 依据用户提交顺序，旧批改晚返回也不能覆盖新结果。
            # 旧实验题没有绑定时，只保存作答，绝不根据“当前阶段”补造旧题归属。
            event_id = identifier('assessment', attempt_id) if binding and binding['plan_id'] and binding['track_progress'] else ''
            if event_id:
                db.execute('INSERT INTO lab_learning_events VALUES(?,?,?,?,?,?,?,?,?,\'pending\',?)',
                           (self.user_id, event_id, turn.thread_id, archive_id, attempt_id, turn.message_id,
                            binding['plan_id'], binding['stage_id'], binding['stage_index'], now))
            result = {'saved': True, 'archive_id': archive_id, 'attempt_id': attempt_id,
                      'event_id': event_id, 'progress_status': 'pending' if event_id else 'not_linked',
                      'assessment': assessment}
            return self._save_receipt(db, operation, identifier(message['content']), result)

    def read(self, archive_id):
        """输入：真实题目 ID。返回：原题、原始作答、参考答案与冻结归属。作用：供 practice 按依据批改。"""
        record = self.workspace.practice.read(archive_id)
        with self.workspace.practice._connect() as db:
            row = db.execute('SELECT * FROM lab_practice_bindings WHERE user_id=? AND archive_id=?',
                             (self.user_id, archive_id)).fetchone()
        record['binding'] = {key: row[key] for key in row.keys() if key != 'user_id'} if row else None
        return record

    def created_for_message(self, thread_id, message_id):
        with self.workspace.practice._connect() as db:
            rows = db.execute('SELECT a.archive_id,a.question,r.result FROM practice_archives a '
                'JOIN lab_practice_bindings b USING(user_id,archive_id) LEFT JOIN lab_workflow_receipts r '
                'ON r.user_id=a.user_id AND r.operation_id=a.source_key WHERE b.user_id=? AND b.thread_id=? '
                'AND b.message_id=? ORDER BY a.rowid', (self.user_id, thread_id, message_id))
            return [{'archive_id':r['archive_id'], 'question':r['question'],
                     'review':json.loads(r['result'] or '{}').get('review', {})} for r in rows]

    def current(self, thread_id):
        """输入：会话编号。返回：当前题目摘要或 None。作用：重启后依数据库定位待作答的原题。"""
        with self.workspace.practice._connect() as db:
            row = db.execute("SELECT archive_id,topic,question,status FROM practice_archives WHERE user_id=? AND thread_id=? "
                             "AND status IN ('waiting','assessed') ORDER BY updated_at DESC,rowid DESC LIMIT 1",
                             (self.user_id, thread_id)).fetchone()
        if not row:
            return None
        return {**dict(row), 'truncated': False}

    def pending(self, thread_id):
        """输入：会话编号。返回：真实待同步事件列表。作用：结束检查和重启恢复，不相信摘要中的完成声明。"""
        with self.workspace.practice._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT event_id,archive_id,attempt_id,plan_id,stage_id,stage_index FROM lab_learning_events "
                "WHERE user_id=? AND thread_id=? AND status='pending' ORDER BY created_at,event_id",
                (self.user_id, thread_id))]

    def event(self, event_id):
        """输入：事件 ID。返回：真实批改与绑定。作用：learning 先读取实际证据，再解释进展。"""
        with self.workspace.practice._connect() as db:
            row = db.execute('SELECT e.*,a.answer,a.feedback,a.assessment,p.topic FROM lab_learning_events e '
                             'JOIN practice_attempts a ON a.user_id=e.user_id AND a.attempt_id=e.attempt_id '
                             'JOIN practice_archives p ON p.user_id=e.user_id AND p.archive_id=e.archive_id '
                             'WHERE e.user_id=? AND e.event_id=?', (self.user_id, event_id)).fetchone()
        if not row:
            raise MissingEventError('不存在真实批改事件')
        result = dict(row)
        result['assessment'] = json.loads(result['assessment'])
        return result

    def assessment_evidence_for_turn(self, turn):
        """Return this submission's assessments, including standalone attempts without a progress event."""
        if turn.user_id != self.user_id:
            return []
        with self.workspace.practice._connect() as db:
            rows = db.execute('SELECT a.attempt_id,a.archive_id,e.event_id,e.status,l.id AS record_id '
                'FROM practice_attempts a JOIN practice_archives q USING(user_id,archive_id) '
                'LEFT JOIN lab_learning_events e ON e.user_id=a.user_id AND e.attempt_id=a.attempt_id '
                'LEFT JOIN lab_progress_evidence p ON p.user_id=e.user_id AND p.event_id=e.event_id '
                'LEFT JOIN learning_records l ON l.user_id=p.user_id AND l.id=p.record_id '
                "WHERE a.user_id=? AND q.thread_id=? AND a.source_key=? AND a.status='assessed' ORDER BY a.rowid",
                (self.user_id, turn.thread_id, turn.message_id)).fetchall()
        return [dict(row) for row in rows]

    def sync_progress(self, event_id, note='', next_step=''):
        """输入：真实事件和 learning 的解释建议。返回：同步回执。作用：证据、学习记录、事件确认同事务提交。"""
        if not isinstance(note, str) or not isinstance(next_step, str):
            raise ValueError('学习解释和建议须为文本')
        with self.workspace.practice._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT e.record_id,e.plan_id,e.stage_index,l.status,l.topic FROM lab_progress_evidence e '
                                  'LEFT JOIN learning_records l ON l.user_id=e.user_id AND l.id=e.record_id '
                                  'WHERE e.user_id=? AND e.event_id=?',
                                  (self.user_id, event_id)).fetchone()
            if existing:
                return {'saved': True, 'event_id': event_id, 'record_id': existing['record_id'],
                        'plan_id': existing['plan_id'], 'stage_index': existing['stage_index'],
                        'learning_status': existing['status'], 'learning_topic': existing['topic'],
                        'progress_status': 'synced', 'duplicate': True}
            row = db.execute('SELECT e.*,a.assessment,a.status AS attempt_status,p.topic FROM lab_learning_events e '
                             'JOIN practice_attempts a ON a.user_id=e.user_id AND a.attempt_id=e.attempt_id '
                             'JOIN practice_archives p ON p.user_id=e.user_id AND p.archive_id=e.archive_id '
                             'WHERE e.user_id=? AND e.event_id=?', (self.user_id, event_id)).fetchone()
            if not row or row['attempt_status'] != 'assessed':
                raise ValueError('只能同步真实完成的批改')
            assessment = json.loads(row['assessment'])
            newest = db.execute('SELECT a.assessment,e.event_id FROM lab_learning_events e '
                                'JOIN practice_attempts a ON a.user_id=e.user_id AND a.attempt_id=e.attempt_id '
                                'JOIN practice_archives p ON p.user_id=e.user_id AND p.archive_id=e.archive_id '
                                'JOIN lab_conversation_messages m ON m.user_id=e.user_id AND m.thread_id=e.thread_id AND m.message_id=e.message_id '
                                'WHERE e.user_id=? AND p.topic=? ORDER BY m.seq DESC LIMIT 1',
                                (self.user_id, row['topic'])).fetchone()
            effective = json.loads(newest['assessment']) if newest else assessment
            status = 'learning' if effective['verdict'] == 'correct' else 'review'  # 旧事件补历史时，不回退最新提交的状态。
            data = {'archive_id': row['archive_id'], 'attempt_id': row['attempt_id'],
                    'message_id': row['message_id'], 'assessment': assessment, 'note': note, 'next_step': next_step,
                    'status_based_on_event': newest['event_id'] if newest else event_id}
            detail = json.dumps(data, ensure_ascii=False)
            now = stamp()
            cursor = db.execute('INSERT INTO learning_records(user_id,topic,topic_key,status,detail,created_at) VALUES(?,?,?,?,?,?)',
                                (self.user_id, row['topic'], row['topic'].casefold(), status, detail, now))
            record_id = cursor.lastrowid
            db.execute('INSERT INTO lab_progress_evidence VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (self.user_id, event_id, row['plan_id'], row['stage_id'], row['stage_index'],
                        row['archive_id'], row['attempt_id'], record_id, detail, now))
            db.execute("UPDATE lab_learning_events SET status='synced' WHERE user_id=? AND event_id=?", (self.user_id, event_id))
            return {'saved': True, 'event_id': event_id, 'record_id': record_id, 'plan_id': row['plan_id'],
                    'stage_index': row['stage_index'], 'progress_status': 'synced', 'learning_status': status,
                    'learning_topic': row['topic']}

    def evidence(self, plan_id, stage_index=None):
        """按计划和可选阶段返回已同步证据，按实际写入时间倒序。"""
        plan = self.workspace.plans.read(plan_id)  # 先检查计划存在且属于当前用户。
        clause, parameters = 'user_id=? AND plan_id=?', [self.user_id, plan_id]
        if stage_index is not None:
            if type(stage_index) is not int or not 0 <= stage_index < len(plan['stages']):
                raise ValueError('阶段不存在')
            clause += ' AND stage_id=?'
            parameters.append(plan['stages'][stage_index].get('id', f'stage-{stage_index}'))
        with self.workspace.practice._connect() as db:
            rows = db.execute('SELECT * FROM lab_progress_evidence WHERE ' + clause + ' ORDER BY created_at DESC,rowid DESC', parameters).fetchall()
        items = [{**{key: row[key] for key in row.keys() if key not in ('user_id', 'data')},
                  **json.loads(row['data'])} for row in rows]
        return {'count': len(items), 'items': items, 'truncated': False}
