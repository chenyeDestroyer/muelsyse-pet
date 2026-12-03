"""为两个被测系统准备相同材料，并核对运行后的实际数据。"""

import hashlib
import json
import shutil
from .relational_fixtures import copy_workspace
from companion_harness import store_backend as storage
from contextlib import closing
from pathlib import Path

from agent_core.workspace import Workspace


# 每种业务写入只看真正承载数据的表，避免把会话历史误算成学习结果。
TABLES = {
    'practice': ('practice_archives', 'practice_entries', 'practice_attempts', 'lab_practice_bindings'),
    'learning': ('learning_records', 'lab_learning_events', 'lab_progress_evidence'),
    'plan': ('study_plans', 'study_plan_sessions', 'study_plan_practices'),
}


def make_pair(parent: Path, fixture: dict | None = None) -> tuple[Path, Path]:
    """传入空的父目录和可选样本附件；返回旧流程、新 Agent 各自的独立目录。"""
    parent = Path(parent).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    seed = parent / 'seed'
    if any((parent / name).exists() for name in ('seed', 'legacy', 'agent')):
        raise FileExistsError('本轮评测目录必须是全新的，防止复用上一次的状态')
    workspace = Workspace(seed)  # 一次性生成两篇样本笔记、待复习记录和附件。
    for name, content in (fixture or {}).get('assets', {}).items():
        if name != Path(name).name or not name.endswith(('.txt', '.md')):
            raise ValueError('样本附件只能是 assets 内的文本文件名')
        if not isinstance(content, str) or len(content) > 12000:
            raise ValueError('样本附件必须是 12000 字以内的文字')
        (workspace.assets / name).write_text(content, encoding='utf-8')
    # SQLite 源库此时已关闭，复制得到字节相同、之后互不干扰的两套样本。
    old_root, new_root = parent / 'legacy', parent / 'agent'
    copy_workspace(seed, old_root)
    copy_workspace(seed, new_root)
    return old_root, new_root


def _table_rows(path: Path, table: str) -> list[dict]:
    """读取业务表的全部实际行；表尚未创建时视作空表。"""
    if not storage.exists(path, table):
        return []
    with closing(storage.connect(path)) as db:
        db.row_factory = storage.Row
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not exists:
            return []
        rows = [dict(row) for row in db.execute(f'SELECT * FROM {table}')]
    # 行顺序不是业务含义；排序之后才比较前后状态。
    return sorted(rows, key=lambda row: json.dumps(row, ensure_ascii=False, sort_keys=True))


def snapshot(root: Path) -> dict:
    """传入某一臂目录；返回笔记哈希和学习库行快照，不读取正式项目数据。"""
    root = Path(root).resolve()
    notes = {p.relative_to(root / 'notes').as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (root / 'notes').rglob('*.md')}
    database = root / 'learning.sqlite'
    return {'notes': notes, 'tables': {table: _table_rows(database, table)
             for names in TABLES.values() for table in names}}


def state_changes(before: dict, after: dict) -> dict:
    """比较运行前后状态；返回真正变化的业务类别和表名供硬规则检查。"""
    changed = []
    if before['notes'] != after['notes']:
        changed.append('note')
    tables = [name for name in before['tables'] if before['tables'][name] != after['tables'][name]]
    for category, names in TABLES.items():
        if any(name in tables for name in names):
            changed.append(category)
    return {'writes': changed, 'changed_tables': tables,
            'notes_added': sorted(set(after['notes']) - set(before['notes'])),
            'notes_removed': sorted(set(before['notes']) - set(after['notes']))}
