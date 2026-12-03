"""Copy frozen evaluation data, including relational rows stored outside the workspace."""
from contextlib import closing
from pathlib import Path
import shutil

from companion_harness import store_backend as storage
from companion_harness import mysql_storage as mysql


def databases(root, pattern='*.sqlite'):
    if storage.using_mysql():
        return [p for p in mysql.store_paths(root) if p.match(pattern)]
    return sorted(Path(root).rglob(pattern))


def database_state(root):
    root = Path(root).resolve()
    return {path.relative_to(root).as_posix():mysql.export_rows(path) for path in mysql.store_paths(root)}


def copy_workspace(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    if not storage.using_mysql():
        return shutil.copytree(source, target)
    if target.exists() or mysql.store_paths(target):
        raise FileExistsError('评测副本必须使用全新目录和数据库命名空间')
    if any(source.rglob('*.sqlite')) and not mysql.store_paths(source):
        raise ValueError('此种子属于 SQLite 格式。重放旧批次需显式选择 PET_STORAGE_BACKEND=sqlite')
    state = database_state(source)
    shutil.copytree(source, target)
    for relative, tables in state.items():
        path = target / relative
        for table in tables:
            mysql.prepare(path, table)
        with closing(mysql.raw_connection()) as db, db.cursor() as cur:
            # Insert referenced parent rows before their children; keep foreign keys active.
            pending = dict(tables)
            while pending:
                for table in list(pending):
                    if any('REFERENCES {'+parent+'}' in mysql.schemas()[table] for parent in pending):
                        continue
                    record = pending.pop(table)
                    columns = record['columns']
                    if record['rows']:
                        select = ','.join('`'+k+'`' for k in columns)
                        marks = ','.join(['%s']*len(columns))
                        cur.executemany(f'INSERT INTO `{mysql.physical(path, table)}` ({select}) VALUES ({marks})',
                                        record['rows'])
                    break
                else:
                    raise ValueError('循环外键依赖')
            db.commit()
    return target
