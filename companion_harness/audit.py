"""实际业务状态快照；评测必须覆盖新工具能写入的所有用户资料。"""
import hashlib
import sqlite3
from contextlib import closing


def business_snapshot(workspace):
    """输入隔离工作区；返回笔记、表格、记忆、知识和导出哈希，排除聊天与执行日志。"""
    from learning_eval.fixtures import snapshot
    result = snapshot(workspace.root)
    with workspace.conversation._connection() as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_tasks'").fetchone()
        result['project_tasks'] = [dict(r) for r in db.execute('SELECT * FROM project_tasks ORDER BY id')] if exists else []
    with closing(workspace.memory.connect()) as db:
        result['memories'] = [dict(r) for r in db.execute('SELECT * FROM memories ORDER BY id')]
    result['knowledge'] = workspace.knowledge.list()
    result['character_knowledge'] = workspace.character_knowledge.list()
    result['outputs'] = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in workspace.outputs.iterdir() if p.is_file()}
    return result


def changed_fields(before, after):
    """返回实际发生变化的业务字段名；不从助手宣称推断成功或失败。"""
    return [key for key in before.keys() | after.keys() if before.get(key) != after.get(key)]
