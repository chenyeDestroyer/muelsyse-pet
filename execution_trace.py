"""Bounded records of observable graph operations, never model reasoning or prompts."""

from datetime import datetime, timezone
import json
import os
import re
from threading import RLock
from task_queue import TASK_LABELS


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def safe_text(value, limit=600):
    text = str(value or '')
    for key, secret in os.environ.items():
        if any(part in key.upper() for part in ('API_KEY', 'TOKEN', 'PASSWORD', 'SECRET')) and len(secret) >= 4:
            text = text.replace(secret, '[已隐藏]')
    text = re.sub(r'(?i)(authorization\s*[:=]\s*bearer\s+|api[_-]?key\s*[:=]\s*)[^\s,;]+', r'\1[已隐藏]', text)
    return text[:limit] + ('…' if len(text) > limit else '')


class GraphTrace:
    """Translate graph state updates into public operation metadata."""
    def __init__(self, emit, has_memory=False):
        self.emit = emit
        self.tasks = []
        self.active_index = None
        self.completed = set()
        self.has_memory = has_memory
        self.has_history = False

    def task(self, index):
        spec = self.tasks[index] if 0 <= index < len(self.tasks) else {}
        all_dependencies = spec.get('inputs_from', []) or []
        dependencies = all_dependencies[:64]
        sources = [{'kind': 'user_request', 'label': '本轮用户要求'}]
        if self.has_history:
            sources.append({'kind': 'conversation_history', 'label': '当前会话的有限历史'})
        if self.has_memory:
            sources.append({'kind': 'memory_summary', 'label': '历史摘要与记忆片段'})
        sources.extend({'kind': 'task_result', 'task_id': f'task-{i}', 'label': f'任务 {i + 1} 的实际结果'} for i in dependencies)
        intent = spec.get('intent', '')
        return {'task_id': f'task-{index}', 'index': index, 'intent': intent,
                'label': TASK_LABELS.get(intent, '任务'), 'instruction': safe_text(spec.get('instruction', ''), 240),
                'dependencies': [f'task-{i}' for i in dependencies],
                'dependencies_omitted': max(0, len(all_dependencies) - len(dependencies)), 'input_sources': sources}

    def record(self, event, status, index=None, **data):
        record = {'event': event, 'status': status, 'at': stamp(), **data}
        if index is not None:
            record = {**self.task(index), **record}
        if 'tasks' in record:
            while record['tasks'] and len(json.dumps(record, ensure_ascii=False).encode('utf-8')) > 60000:
                record['tasks'].pop()
                record['tasks_omitted'] = record.get('tasks_omitted', 0) + 1
        self.emit('trace', record)

    def update(self, node, update):
        """传入节点名和状态增量；返回 None；把图状态变化转换为主任务轨迹。"""
        if node == 'study_plan' and 'tasks' in update:
            # 用户确认开始阶段后，计划节点追加讲解任务；同步显示任务清单。
            self.tasks = update['tasks']
            self.record('plan', update.get('task_status', 'running'), task_total=len(self.tasks),
                        tasks=[{**self.task(i), 'status': 'complete' if i in self.completed else 'pending'}
                               for i in range(min(64, len(self.tasks)))], tasks_omitted=max(0, len(self.tasks) - 64))
        if node == 'classify_intent' and 'tasks' in update:
            self.tasks = update['tasks']
            self.has_history = len(update.get('round_history', [])) > 1
            self.completed = {item['index'] for item in update.get('task_results', [])}
            self.record('plan', update.get('task_status', 'running'), task_total=len(self.tasks),
                        tasks=[{**self.task(i), 'status': 'complete' if i in self.completed else 'pending'} for i in range(min(64, len(self.tasks)))],
                        tasks_omitted=max(0, len(self.tasks) - 64))
            if update.get('task_status') == 'waiting':
                messages = update.get('messages', [])
                self.record('clarification', 'waiting', update.get('task_index', 0) if self.tasks else None,
                            output_preview=safe_text(messages[-1].content if messages else '需要补充信息'))
            return
        if node == 'dispatch' and 'active_task_index' in update:
            self.active_index = update['active_task_index']
            self.record('start', 'running', self.active_index)
        if node in ('tutor', 'companion', 'inquiry', 'judge', 'save_note', 'manage_notes', 'manage_learning', 'vision', 'study_plan'):
            status = update.get('task_status', 'running')
            if status in ('waiting', 'failed'):
                messages = update.get('messages', [])
                self.record('clarification' if status == 'waiting' else 'error', status, self.active_index,
                            output_preview=safe_text(messages[-1].content if messages else '任务未完成'))
            for result in update.get('task_results', []):
                if result['index'] not in self.completed:
                    self.completed.add(result['index'])
                    self.record('complete', 'complete', result['index'], output_preview=safe_text(result['text']))


    def note_operation(self, operation):  # 与 note_agent.publish 的事件回调约定一致。
        """传入操作字典；返回 None；过滤公开字段，关联当前任务并立即发送事件。"""
        allowed = ('phase', 'query', 'mode', 'count', 'note_id', 'title', 'truncated', 'reason', 'message', 'tool')  # 禁止正文和推理字段。
        fields = {key: safe_text(operation[key], 500) for key in allowed if key in operation}  # 二次限长与脱敏。
        self.record('note_loop', operation.get('status', 'running'), self.active_index, **fields)  # 子操作不直接改变主任务状态。


class TraceStore:
    """Persist only a fixed number of runs and records per user/session."""
    MAX_RUNS = 30
    MAX_RECORDS = 256

    def __init__(self, repository):
        self.repository = repository
        self.lock = RLock()
        with repository.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS execution_trace (
                user_id TEXT NOT NULL, session_id TEXT NOT NULL, run_id TEXT NOT NULL,
                position INTEGER NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(user_id,session_id,run_id,position))''')

    def append(self, session_id, run_id, record):
        with self.lock, self.repository.connect() as db:
            owner = self.repository.user_id
            db.execute('BEGIN IMMEDIATE')
            position = db.execute('SELECT COALESCE(MAX(position),-1)+1 FROM execution_trace WHERE user_id=? AND session_id=? AND run_id=?',
                                  (owner, session_id, run_id)).fetchone()[0]
            payload = json.dumps({**record, 'run_id': run_id}, ensure_ascii=False)
            if len(payload) > 64000:
                payload = json.dumps({key: value for key, value in record.items() if key != 'tasks'}, ensure_ascii=False)
            db.execute('INSERT INTO execution_trace VALUES(?,?,?,?,?,?)',
                       (owner, session_id, run_id, position, payload, stamp()))
            # Preserve the plan and the latest operations when an unusually long run exceeds the bound.
            db.execute('''DELETE FROM execution_trace WHERE user_id=? AND session_id=? AND run_id=? AND position<>0
                AND position NOT IN (SELECT position FROM (SELECT position FROM execution_trace WHERE user_id=? AND session_id=? AND run_id=?
                                     ORDER BY position DESC LIMIT ?) recent_positions)''',
                       (owner, session_id, run_id, owner, session_id, run_id, max(0, self.MAX_RECORDS - 1)))
            db.execute('''DELETE FROM execution_trace WHERE user_id=? AND session_id=? AND run_id NOT IN
                (SELECT run_id FROM (SELECT run_id FROM execution_trace WHERE user_id=? AND session_id=? GROUP BY run_id
                 ORDER BY MAX(created_at) DESC, MAX(rowid) DESC LIMIT ?) recent_runs)''',
                       (owner, session_id, owner, session_id, self.MAX_RUNS))

    def latest(self, session_id):
        self.repository.get(session_id)
        with self.lock, self.repository.connect() as db:
            owner = self.repository.user_id
            run = db.execute('SELECT run_id FROM execution_trace WHERE user_id=? AND session_id=? ORDER BY rowid DESC LIMIT 1',
                             (owner, session_id)).fetchone()
            if not run:
                return []
            return [item for row in db.execute(
                'SELECT payload FROM execution_trace WHERE user_id=? AND session_id=? AND run_id=? ORDER BY position',
                (owner, session_id, run[0])) if (item := json.loads(row[0])).get('event') != 'answer_link']  # 内部绑定记录不作为用户可见步骤。

    def link_answers(self, session_id, run_id, positions):  # 只在本轮消息保存后绑定，不能按答案文本猜测。
        """传入会话、运行编号和真实消息位置；返回 None；在同一轨迹存储中保存关联。"""
        self.append(session_id, run_id, {'event':'answer_link', 'positions':positions})  # 与轨迹一起按原有三十轮策略清理，无需新建无界关联表。

    def for_messages(self, session_id):
        """传入会话 ID；返回消息位置到轨迹列表的映射；只读取当前用户当前会话。"""
        self.repository.get(session_id)  # 先校验访问范围。
        groups, links = {}, {}  # 先按 run_id 分组，再按显式关联绑定到回答。
        with self.repository.connect() as db:  # 一次读取本会话仍保留的轨迹，不逐条消息查询。
            for row in db.execute('SELECT run_id,payload FROM execution_trace WHERE user_id=? AND session_id=? ORDER BY rowid', (self.repository.user_id, session_id)):
                run_id, payload = row  # 同样回答文字的不同轮次仍有不同运行编号。
                item = json.loads(payload)  # 数据由程序保存为 JSON。
                if item.get('event') == 'answer_link':  # 内部关联不显示成操作。
                    links[run_id] = item.get('positions', [])  # 旧记录没有此项时不做推测配对。
                else:
                    groups.setdefault(run_id, []).append(item)  # 保留每轮真实操作顺序。
        return {position: groups.get(run_id, []) for run_id, positions in links.items() for position in positions}  # 无记录的旧回答交给前端显示提示。
