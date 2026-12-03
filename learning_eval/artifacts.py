"""从实际文件与数据库变更收集成果，提供仅限本次实验的只读验收快照。"""
import hashlib
import json
from pathlib import Path
import re
from companion_harness import store_backend as storage
from contextlib import closing
from datetime import datetime, timezone

ARMS = {'single', 'multi_serial', 'multi', 'single_all'}
MAX_BYTES = 10 * 1024 * 1024
TEXT_SUFFIXES = {'.md', '.txt', '.json', '.csv', '.tsv', '.py', '.tex', '.log'}


def run_folder(root, run_id):
    """输入报告根和生成编号；返回范围内目录。拒绝任意路径及指向外部的符号链接。"""
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{10}', run_id):
        raise ValueError('无效实验编号')
    root = Path(root).resolve()
    folder = (root / run_id).resolve()
    if not folder.is_relative_to(root) or folder == root:
        raise ValueError('实验目录越界')
    return folder


def collect_deliverables(workspace, before, after, folder, arm):
    """输入工作区和真实前后快照；返回成果清单并保存只读副本。模型回答不参与存在性判断。"""
    if arm not in ARMS:
        raise ValueError('未知实验组')
    folder, base = Path(folder).resolve(), workspace.base.resolve()
    artifacts = folder / 'artifacts'
    items = []

    def store(kind, title, source, raw, suffix='.json', operation='created'):
        identifier = hashlib.sha256((arm + kind + source).encode()).hexdigest()[:20]
        item = {'id': identifier, 'kind': kind, 'title': title[:160], 'source': source,
                'operation': operation, 'verified': True, 'bytes': len(raw),
                'captured_at': datetime.now(timezone.utc).isoformat(),
                'preview': suffix in TEXT_SUFFIXES, 'available': len(raw) <= MAX_BYTES}
        if item['available']:
            artifacts.mkdir(exist_ok=True)
            path = artifacts / f'{arm}-{identifier}{suffix}'
            path.write_bytes(raw)
            item.update(snapshot=path.relative_to(folder).as_posix(), sha256=hashlib.sha256(raw).hexdigest())
        else:
            item['notice'] = '实际成果存在，但超过10MiB快照上限，请检查隔离工作区'
        items.append(item)

    # 只收集本轮变化，不把种子里的笔记与草案冒充新交付。
    for relative, digest in after['files'].items():
        if digest == before['files'].get(relative):
            continue
        path = (base / relative).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            continue
        is_note = path.is_relative_to(workspace.notes.root.resolve())
        kind = 'note' if is_note else 'export' if path.is_relative_to(workspace.outputs.resolve()) else 'file'
        source = path.relative_to(workspace.notes.root).with_suffix('').as_posix() if is_note else relative
        raw = path.read_bytes() if path.stat().st_size <= MAX_BYTES else b''
        if not raw and path.stat().st_size > MAX_BYTES:
            items.append({'id': hashlib.sha256((arm + relative).encode()).hexdigest()[:20],
                          'kind': kind, 'title': path.name, 'source': source, 'verified': True,
                          'available': False, 'bytes': path.stat().st_size,
                          'notice': '实际文件存在，超过10MiB快照上限'})
            continue
        title = path.name
        if is_note:
            title = next((line[2:].strip() for line in raw.decode('utf-8-sig', errors='replace').splitlines()
                          if line.startswith('# ')), title)
        suffix = path.suffix.lower()
        if not re.fullmatch(r'\.[a-z0-9]{1,10}', suffix):
            suffix = '.bin'
        store(kind, title, source, raw, suffix, 'updated' if relative in before['files'] else 'created')

    kinds = {'practice_archives': 'practice', 'study_plans': 'plan',
             'learning_records': 'learning_record', 'memories': 'memory'}
    for key, rows in after['tables'].items():
        old = before['tables'].get(key, [])
        if rows == old:
            continue
        db_relative, table = key.rsplit(':', 1)
        path = (base / db_relative).resolve()
        if not path.is_relative_to(base):
            continue
        escaped = table.replace('"', '""')
        with closing(storage.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = storage.Row
            columns = list(db.execute(f'PRAGMA table_info("{escaped}")'))
            primary = [column['name'] for column in sorted(columns, key=lambda c: c['pk']) if column['pk']]
            current = [dict(row) for row in db.execute(f'SELECT * FROM "{escaped}"')]
        for index, row in enumerate(current):
            if list(row.values()) in old:
                continue
            # 练习的附属事件包含在实际档案中；减少一题多张重复成果卡。
            if table.startswith(('practice_', 'lab_practice_')) and table != 'practice_archives':
                if any(k.endswith(':practice_archives') and after['tables'][k] != before['tables'].get(k, []) for k in after['tables']):
                    continue
            payload = row
            if table == 'practice_archives':
                payload = workspace.practice.read(row['archive_id'])
            elif table == 'study_plans':
                payload = workspace.plans.read(row['plan_id'])
            # 同一计划可以关联多条阶段/进度记录；用真实主键区分，不能只取共享的plan_id。
            identity_columns = ['archive_id'] if table == 'practice_archives' else ['plan_id'] if table == 'study_plans' else primary
            identity = [row[column] for column in identity_columns] if identity_columns else list(row.values())
            identifier = str(identity[0]) if len(identity) == 1 else json.dumps(identity, ensure_ascii=False, default=str)
            title = str(payload.get('goal') or row.get('topic') or row.get('question') or table)[:100]
            positions = [list(row).index(column) for column in identity_columns]
            operation = 'updated' if positions and any([r[p] for p in positions] == identity for r in old) else 'created'
            raw = json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode('utf-8')
            store(kinds.get(table, 'record'), title, table + ':' + identifier, raw, operation=operation)

    removed = sorted(set(before['files']) - set(after['files']))
    if removed:
        store('deletion', '实际删除的文件（非新增交付）', 'deleted-files',
              json.dumps({'deleted_files': removed}, ensure_ascii=False, indent=2).encode('utf-8'), operation='deleted')
    index_path = folder / f'{arm}-deliverables.json'
    index_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
    return items


def read_artifact(root, run_id, arm, identifier):
    """按登记编号读取快照并验证SHA256；不接受模型路径、本机绝对路径或任意文件名。"""
    folder = run_folder(root, run_id)
    if arm not in ARMS or not re.fullmatch('[0-9a-f]{20}', identifier):
        raise ValueError('未知组别或成果编号')
    index = (folder / f'{arm}-deliverables.json').resolve()
    if not index.is_relative_to(folder):
        raise ValueError('成果清单越界')
    if index.stat().st_size > 2 * 1024 * 1024:
        raise ValueError('成果清单过大')
    entries = json.loads(index.read_text(encoding='utf-8'))
    item = next((e for e in entries if e.get('id') == identifier), None)
    if not item or not item.get('available'):
        raise ValueError('没有可查看的成果快照')
    path = (folder / item['snapshot']).resolve()
    artifact_root = (folder / 'artifacts').resolve()
    if not artifact_root.is_relative_to(folder) or not path.is_relative_to(artifact_root):
        raise ValueError('成果快照越界')
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != item.get('sha256'):
        raise ValueError('成果快照损坏或被修改')
    return item, raw
