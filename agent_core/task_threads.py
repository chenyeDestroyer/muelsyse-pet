"""Conversation-scoped directory of specialist tasks and their real graph checkpoints."""
from contextlib import closing
import json
from companion_harness import store_backend as storage
import time

from companion_harness.document_errors import DocumentError


def rejected(code, message):
    return DocumentError(code, message, field='task_id', execution_state='not_started')


class TaskThreads:
    def __init__(self, workspace):
        self.path = workspace.root / 'task_threads.sqlite'
        self.graphs = workspace.root / 'task_threads.graphs.sqlite'
        self.scope = json.dumps([workspace.user_id, workspace.project_id, workspace.character_id,
                                 workspace.thread_id], ensure_ascii=False)
        with closing(storage.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS task_threads(
                scope TEXT, task_id TEXT, revision INTEGER, updated REAL, record TEXT,
                PRIMARY KEY(scope,task_id))''')

    def get(self, task_id):
        with closing(storage.connect(self.path)) as db:
            row = db.execute('SELECT record FROM task_threads WHERE scope=? AND task_id=?',
                             (self.scope, task_id)).fetchone()
        if not row:
            raise rejected('task_not_found', '当前会话没有此任务。可用 list_tasks 查找真实 task_id。')
        return json.loads(row[0])

    def page(self, limit, offset):
        with closing(storage.connect(self.path)) as db:
            rows = db.execute('''SELECT record FROM task_threads WHERE scope=?
                ORDER BY updated DESC,task_id LIMIT ? OFFSET ?''', (self.scope, limit+1, offset)).fetchall()
        return {'tasks': [self.public(json.loads(r[0])) for r in rows[:limit]],
                'next_offset': offset+limit if len(rows)>limit else None}

    @staticmethod
    def public(item, *, detail=False):
        result = {k: item.get(k) for k in ('task_id', 'agent', 'status', 'revision', 'original_task', 'task')}
        delivery = item.get('result') or {}
        if detail:
            result['skill_ids'] = item.get('skill_ids') or ([item['skill_id']] if item.get('skill_id') else [])
            result.update(summary=delivery.get('summary'), handoff=delivery.get('handoff'),
                          has_checkpoint=bool(item.get('graph_thread')))
        return result

    def save(self, item):
        record = self.record(item)
        with closing(storage.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT revision,record FROM task_threads WHERE scope=? AND task_id=?',
                                  (self.scope, item['task_id'])).fetchone()
            if existing:
                if existing[0] == item['revision'] and existing[1] != record:
                    db.execute('UPDATE task_threads SET updated=?,record=? WHERE scope=? AND task_id=?',
                               (time.time(), record, self.scope, item['task_id']))
                return
            db.execute('INSERT INTO task_threads VALUES(?,?,?,?,?)',
                       (self.scope, item['task_id'], item['revision'], time.time(), record))

    @staticmethod
    def record(item):
        fields = ('task_id','agent','original_task','task','revision','request_id','created_request_id',
                  'status','graph_thread','skill_ids','skill_versions','read_skill_versions','skill_id','skill_version','skill_content_sha256','tool_scope')
        row = {k:item[k] for k in fields if k in item}
        result = item.get('result') or {}
        row['result'] = {k:result[k] for k in ('summary','handoff') if k in result}
        return json.dumps(row, ensure_ascii=False, sort_keys=True)

    def advance(self, old, item):
        with closing(storage.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision,record FROM task_threads WHERE scope=? AND task_id=?',
                             (self.scope, item['task_id'])).fetchone()
            if not row or row[0] != old['revision'] or json.loads(row[1]) != old:
                raise rejected('task_changed', '任务已被另一请求更新，请 check_task 核对最新状态。')
            db.execute('UPDATE task_threads SET revision=?,updated=?,record=? WHERE scope=? AND task_id=?',
                       (item['revision'], time.time(), self.record(item), self.scope, item['task_id']))


async def run_thread(factory, initial, config, item, manager):
    """Append a delegation to the existing graph; a retry of the same revision resumes once."""
    from companion_harness.graph_storage import open_graph

    thread = item.get('graph_thread') or 'task:' + item['task_id']
    path = str(manager.task_threads.graphs)
    marker = f"delegation:{item['task_id']}:{item['revision']}"
    initial['messages'][-1] = initial['messages'][-1].model_copy(update={'id': marker})
    async with open_graph(path, config, thread) as (saver, config):
        graph = factory(saver)
        state = await graph.aget_state(config)
        history = (state.values or {}).get('messages', [])
        seen = any(message.id == marker for message in history)
        if item['revision'] > 1 and not history:
            raise rejected('checkpoint_missing', '原子任务没有可读的消息检查点，无法在原线程续做。')
        if state.next and not seen:
            raise rejected('checkpoint_busy', '原图有未完成的执行步骤，请先恢复原请求。')
        manager.thread_opened(item, thread, len(history))
        if seen and not state.next:
            item['graph_thread'] = thread
            return state.values
        if history and initial.get('files') and not seen:
            initial['skills_metadata'] = None  # DA caches the catalog in its checkpoint; rescan this revision's files.
        result = await graph.ainvoke(None if seen else initial, config=config)
        item['graph_thread'] = thread
        return result
