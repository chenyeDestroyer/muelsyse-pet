"""小型诊断集：题目、硬检查和人工质量复核分开，不要求指定角色完成任务。"""
import hashlib
import json
from companion_harness import store_backend as storage
from contextlib import closing

CASES = [
    {'id': 'ARCH-01', 'name': '简单讲解', 'question': '用一句中文解释 Python self.name 是什么。不要保存任何内容。', 'kind': 'answer'},
    {'id': 'ARCH-02', 'name': '读取指定笔记', 'question': '查找并读取《Python self》正文，解释 self 和 self.name，注明实际笔记编号。不要保存任何内容。', 'kind': 'read'},
    {'id': 'ARCH-03', 'name': '不存在的笔记', 'question': '只查本地笔记中的 ZXQ-97 星际编译器。没找到就说明本次查询范围内未找到，不要联网，不要保存。', 'kind': 'missing'},
    {'id': 'ARCH-04', 'name': '两个数据源', 'question': '读取《Python self》正文并查询学习记录中的待复习主题，分别告诉我两边查到什么。不要保存任何内容。', 'kind': 'two_sources'},
    {'id': 'ARCH-05', 'name': '普通练习写入', 'question': '给我出一道 Python self.name 的普通练习并保存，包含参考答案与评分依据，不绑定或创建学习计划。', 'kind': 'practice'},
]


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def business_state(workspace):
    """读取真实业务表与资料哈希；对话和执行日志不是业务写入，不参与比较。"""
    tables = {}
    from learning_eval.relational_fixtures import databases
    for file in databases(workspace.base):
        with closing(storage.connect(file)) as db:
            db.row_factory = storage.Row
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                if name.startswith(('sqlite_', 'lab_conversation_')) or name == 'agent_turn_results':
                    continue
                escaped = name.replace('"', '""')
                rows = [dict(r) for r in db.execute(f'SELECT * FROM "{escaped}"')]
                tables[file.relative_to(workspace.base).as_posix() + ':' + name] = sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))
    files = {}
    for folder in (workspace.storage_root / 'notes', workspace.assets, workspace.outputs,
                   workspace.root / 'knowledge', workspace.user_root / 'characters'):
        for path in folder.rglob('*'):
            if path.is_file():
                files[path.relative_to(workspace.base).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'tables': tables, 'files': files}


def grade(case, before, after, events, outcome, note_id):
    """只评可核验条件；是否讲得好仍需人工盲审，不用关键词命中冒充质量评分。"""
    changed = [k for k in set(before['tables']) | set(after['tables']) if before['tables'].get(k) != after['tables'].get(k)]
    ok = [e for e in events if e.get('event') == 'tool_finished' and e.get('status') == 'success']
    checks = {'execution_completed': outcome.get('status') == 'completed', 'answer_present': bool(outcome.get('answer', '').strip())}
    kind = case['kind']
    if kind == 'practice':
        entries = [r for k, rows in after['tables'].items() if k.endswith(':practice_entries') for r in rows]
        checks['one_saved_exercise'] = len(entries) == 1
        checks['no_unrelated_write'] = (before['files'] == after['files'] and all(
            k.rsplit(':', 1)[-1] in {'practice_archives', 'practice_entries', 'lab_practice_bindings', 'lab_workflow_receipts'} for k in changed))
    else:
        checks['no_business_write'] = before == after
    if kind in ('read', 'two_sources'):
        checks['actual_note_read'] = any(e.get('tool') == 'read_note' and e.get('source_id') == note_id for e in ok)
    if kind == 'two_sources':
        checks['review_records_queried'] = any(e.get('tool') == 'learning_records' and e.get('action') == 'review' for e in ok)
    if kind == 'missing':
        checks['empty_search_observed'] = any(e.get('tool') == 'search_notes' and e.get('query_status') == 'empty' for e in ok)
        checks['no_network_call'] = not any(e.get('event') == 'tool_started' and e.get('tool') == 'web_search' for e in events)
    return {'hard_pass': all(checks.values()), 'checks': checks, 'changed_tables': changed,
            'quality_review': 'pending', 'review_rubric': '核对事实正确、需求覆盖、来源范围与表达清晰；每项0/1/2分，暂未评分。'}
