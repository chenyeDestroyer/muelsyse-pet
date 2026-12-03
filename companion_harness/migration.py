"""旧版数据只复制不删除：没有项目归属的旧资料集中放入迁移项目，避免散入每个新项目。"""
import json
import shutil
import sqlite3
from contextlib import closing
from .workspace import ProjectWorkspace


def migrate_legacy(runtime, root):
    """输入正式runtime与新库根目录；按历史会话项目复制业务行，保存一次性迁移报告。"""
    from pet_config import get_learning_settings, get_notes_dir
    from .workspace import identity
    marker = root / 'users' / identity(runtime.repository.user_id) / 'legacy_migration.json'
    if marker.exists():
        return json.loads(marker.read_text(encoding='utf-8'))
    repo = runtime.repository
    title = '旧版资料（迁移）'
    projects = repo.projects()
    legacy = next((p for p in projects if p['name'] == title), None) or repo.create_project(title)
    sessions = repo.sessions(include_archived=True)
    for session in sessions:
        if not session.get('project_id'):
            repo.move_session(session['session_id'], legacy['project_id'])
            session['project_id'] = legacy['project_id']
    old_path, _ = get_learning_settings()
    reports = []
    for project_id in {s['project_id'] for s in sessions} | {legacy['project_id']}:
        threads = [s['thread_id'] for s in sessions if s['project_id'] == project_id]
        ws = ProjectWorkspace(root, repo.user_id, project_id, threads[0] if threads else 'migration')
        if project_id == legacy['project_id']:
            source = get_notes_dir()
            if source.exists():
                for note in source.rglob('*.md'):
                    if not note.resolve().is_relative_to(source.resolve()):
                        continue  # 不沿符号链接把笔记目录之外的资料复制进来。
                    target = ws.notes.root / note.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        shutil.copy2(note, target)
        copied = {}
        if old_path.exists():
            with closing(sqlite3.connect(old_path)) as old, closing(sqlite3.connect(ws.root/'learning.sqlite')) as new, new:
                old.row_factory = sqlite3.Row
                available = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                def rows(table):
                    if table not in available:
                        return []
                    return [dict(r) for r in old.execute('SELECT * FROM '+table+' WHERE user_id=?', (repo.user_id,))]
                archives = [r for r in rows('practice_archives') if r.get('thread_id') in threads]
                archive_ids = {r['archive_id'] for r in archives}
                bindings = [r for r in rows('study_plan_sessions') if r['thread_id'] in threads]
                links = [r for r in rows('study_plan_practices') if r['archive_id'] in archive_ids]
                plan_ids = {r['plan_id'] for r in bindings+links}
                selected = {'study_plans':[r for r in rows('study_plans') if r['plan_id'] in plan_ids],
                            'study_plan_sessions':bindings, 'study_plan_practices':links,
                            'practice_archives':archives,
                            'practice_entries':[r for r in rows('practice_entries') if r['archive_id'] in archive_ids],
                            'practice_attempts':[r for r in rows('practice_attempts') if r['archive_id'] in archive_ids]}
                if project_id == legacy['project_id']:
                    selected['learning_records'] = rows('learning_records')
                for table, values in selected.items():
                    allowed = {r[1] for r in new.execute('PRAGMA table_info('+table+')')}
                    for row in values:
                        row = {k:v for k,v in row.items() if k in allowed}
                        columns = ','.join(row); marks = ','.join('?' for _ in row)
                        new.execute(f'INSERT OR IGNORE INTO {table}({columns}) VALUES({marks})', list(row.values()))
                    copied[table] = len(values)
        reports.append({'project_id':project_id,'copied':copied})
    result = {'completed':True,'legacy_project_id':legacy['project_id'],'projects':reports,
              'notice':'原数据保留。无项目归属的笔记和学习记录进入旧版资料项目；新项目不自动继承。'}
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result
