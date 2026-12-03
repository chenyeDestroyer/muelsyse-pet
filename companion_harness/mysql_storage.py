"""Scoped MySQL storage for the desktop repositories.

Repository paths identify isolated stores. Only server-controlled schema names are
interpolated into SQL. Business values always use driver parameters.
"""
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import url2pathname

import pymysql
from pymysql.constants import CLIENT

from companion_harness.graph_storage import mysql_database, mysql_host, mysql_password


def raw_connection(**options):
    return pymysql.connect(host=mysql_host(), port=3306, user='muelsyse',
                           password=mysql_password(), database=mysql_database(),
                           charset='utf8mb4', client_flag=CLIENT.FOUND_ROWS,
                           connect_timeout=10, **options)


def scope_id(path):
    return sha256(os.path.normcase(str(Path(path).resolve())).encode()).hexdigest()[:24]


@lru_cache(maxsize=1)
def schemas():
    source = Path(__file__).resolve().parents[1] / 'tools/mysql/business-schema.sql'
    return {re.search(r'\{(\w+)\}', stmt)[1]: stmt.strip() for stmt in
            source.read_text(encoding='utf8').split(';') if stmt.strip()}


def physical(path, table):
    if table not in schemas():
        raise ValueError('Unknown repository table: ' + table)
    return f'{table}__{scope_id(path)}'


@lru_cache(maxsize=4096)
def prepare(path, table):
    register_store(path)
    template = schemas()[table]
    for dependency in re.findall(r'REFERENCES \{(\w+)\}', template):
        prepare(path, dependency)
    statement = re.sub(r'\{(\w+)\}', lambda m: '`' + physical(path, m[1]) + '`', template)
    # DDL implicitly commits in MySQL. Never run it on a business transaction.
    with closing(raw_connection(autocommit=True)) as db, db.cursor() as cur:
        cur.execute('SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s',
                    (physical(path, table),))
        if not cur.fetchone():
            cur.execute(statement)


def exists(path, table=None):
    if not path:
        return False
    with closing(raw_connection()) as db, db.cursor() as cur:
        if table:
            cur.execute('SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s',
                        (physical(path, table),))
        else:
            cur.execute('SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() '
                        'AND RIGHT(table_name,26)=%s LIMIT 1', ('__' + scope_id(path),))
        return bool(cur.fetchone())


class Row(tuple):
    def __new__(cls, values, columns):
        instance = super().__new__(cls, values)
        instance.columns = columns
        return instance

    def keys(self):
        return self.columns

    def __getitem__(self, key):
        if isinstance(key, str):
            key = self.columns.index(key)
        return super().__getitem__(key)


class Result:
    def __init__(self, rows=(), columns=(), rowcount=0, lastrowid=None):
        self.rows = iter(Row(row, columns) for row in rows)
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def __iter__(self):
        return self.rows

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)


# Match quoted text first so identifiers and placeholders inside literals stay literal.
_TOKENS = re.compile(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|\b[A-Za-z_]\w*\b|\?|%""")
_RESERVED = {'key', 'usage', 'condition', 'current', 'groups', 'rank', 'position'}


class Connection:
    def __init__(self, path, *, close_on_exit=False):
        self.path = Path(path)
        self.db = raw_connection()
        self.close_on_exit = close_on_exit
        self.locked = False
        self.read_only = False

    def __enter__(self):
        return self

    def __exit__(self, exc, *_):
        try:
            if exc is None:
                self.commit()
            else:
                self.rollback()
        finally:
            if self.close_on_exit:
                self.close()

    def close(self):
        if self.db.open:
            self.db.close()

    def _query(self, sql, params=()):
        with self.db.cursor() as cur:
            cur.execute(sql, params)
            return Result(cur.fetchall() if cur.description else (),
                          tuple(d[0] for d in (cur.description or ())), cur.rowcount, cur.lastrowid)

    def _lock(self):
        if not self.locked:
            if self._query('SELECT GET_LOCK(%s,15)', ('pet:' + scope_id(self.path),)).fetchone()[0] != 1:
                raise TimeoutError('等待此工作区的数据库写锁超时')
            self.locked = True

    def _unlock(self):
        if self.locked:
            self._query('SELECT RELEASE_LOCK(%s)', ('pet:' + scope_id(self.path),))
            self.locked = False

    def commit(self):
        self.db.commit()
        self._unlock()

    def rollback(self):
        self.db.rollback()
        self._unlock()

    def table(self, name):
        if self.path.name == '.pet_notes_index.sqlite' and name in ('documents', 'chunks'):
            return 'note_' + name
        return name

    def _compile(self, sql):
        tables = schemas()
        if re.search(r'\browid\b', sql, re.I):
            source = re.search(r'\bFROM\s+"?(\w+)', sql, re.I)
            if source and self.table(source[1]) in tables:
                template = tables[self.table(source[1])]
                auto = re.search(r'`(\w+)` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY', template)
                if auto:
                    sql = re.sub(r'\browid\b', auto[1], sql, flags=re.I)
        def token(match):
            name = match[0]
            if name == '?':
                return '%s'
            if name.startswith("'") or name == '%':
                return name.replace('%', '%%')
            if name.startswith('"'):
                name = name[1:-1]
                return '`' + (physical(self.path, self.table(name)) if name in schemas() else name) + '`'
            if self.table(name) in tables:
                return '`' + physical(self.path, self.table(name)) + '`'
            if name.lower() in _RESERVED:
                return '`' + name + '`'
            return name
        sql = re.sub(r'ON\s+CONFLICT\s*\([^)]+\)\s+DO\s+UPDATE\s+SET', 'ON DUPLICATE KEY UPDATE', sql, flags=re.I)
        sql = re.sub(r'excluded\.(\w+)', r'VALUES(\1)', sql, flags=re.I)
        sql = re.sub(r'INSERT\s+OR\s+REPLACE', 'REPLACE', sql, flags=re.I)
        sql = re.sub(r'\b(?:record_casefold|casefold)\(', 'LOWER(', sql, flags=re.I)
        sql = sql.replace('SELECT value FROM json_each(?)', """SELECT jt.val FROM JSON_TABLE(?, '$[*]' COLUMNS(val VARCHAR(512) PATH '$')) jt""")
        sql = re.sub(r'\blength\(', 'CHAR_LENGTH(', sql, flags=re.I)
        sql = re.sub(r'\bjulianday\(([^)]+)\)', r'CAST(\1 AS DATETIME(6))', sql, flags=re.I)
        # KEY is a keyword only within this fixed upsert clause.
        return _TOKENS.sub(token, sql).replace('ON DUPLICATE `KEY` UPDATE', 'ON DUPLICATE KEY UPDATE')

    def execute(self, sql, params=()):
        sql = sql.strip().rstrip(';')
        if self.read_only and not re.match(r'^(SELECT|WITH|PRAGMA table_info|BEGIN$)\b', sql, re.I):
            raise PermissionError('只读来源连接不能修改数据库')
        table_ddl = re.match(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', sql, re.I)
        if table_ddl:
            prepare(self.path, self.table(table_ddl[1]))
            return Result()
        if sql.upper().startswith('CREATE INDEX IF NOT EXISTS'):
            # All secondary indexes are installed atomically with their native table.
            if not any(re.search(r'INDEX `'+re.escape(sql.split()[5])+r'`', s) for s in schemas().values()):
                raise ValueError('Missing MySQL index definition: ' + sql.split()[5])
            return Result()
        pragma = re.fullmatch(r'PRAGMA table_info\("?([a-z_]+)"?\)', sql, re.I)
        if pragma:
            with closing(raw_connection(autocommit=True)) as catalog, catalog.cursor() as cur:
                cur.execute('SELECT ordinal_position-1,column_name FROM information_schema.columns '
                            'WHERE table_schema=DATABASE() AND table_name=%s AND extra NOT LIKE %s ORDER BY ordinal_position',
                            (physical(self.path, self.table(pragma[1])), '%INVISIBLE%'))
                keyline = schemas()[self.table(pragma[1])].splitlines()[0]
                keys = keyline.removeprefix('-- Business key: ').split(',')
                return Result([(pos,name,keys.index(name)+1 if name in keys else 0) for pos,name in cur],
                              ('cid','name','pk'))
        if sql.upper() in ('PRAGMA FOREIGN_KEYS=ON','PRAGMA JOURNAL_MODE=WAL','PRAGMA SYNCHRONOUS=FULL'):
            return Result()
        if 'FROM sqlite_master' in sql:
            match = re.fullmatch(r"SELECT 1 FROM sqlite_master WHERE type='table' AND name=(\?|'(\w+)')", sql, re.I)
            if re.fullmatch("SELECT name FROM sqlite_master WHERE type='table'", sql, re.I):
                return Result([(name,) for name in table_names(self.path)], ('name',))
            if not match:
                raise ValueError('Unsupported catalog query: ' + sql)
            return Result([(1,)] if exists(self.path, self.table(match[2] or params[0])) else [], ('1',))
        if sql.upper() in ('BEGIN', 'BEGIN IMMEDIATE'):
            if sql.upper().endswith('IMMEDIATE'):
                self._lock()
            self.db.begin()
            return Result()
        ignore_duplicate = sql.upper().startswith('INSERT OR IGNORE')
        if ignore_duplicate:
            sql = re.sub(r'^INSERT OR IGNORE', 'INSERT', sql, flags=re.I)
        if re.match(r'^(INSERT|UPDATE|DELETE|REPLACE)\b', sql, re.I):
            self._lock()
        try:
            return self._query(self._compile(sql), tuple(params))
        except pymysql.IntegrityError as exc:
            if ignore_duplicate and exc.args[0] == 1062:
                return Result()
            raise

    def executemany(self, sql, rows):
        count = 0
        for row in rows:
            count += self.execute(sql, row).rowcount
        return Result(rowcount=count)

    def executescript(self, script):
        for statement in script.split(';'):
            if statement.strip():
                self.execute(statement)


def connect(path, *, uri=False, factory=None, timeout=None):
    if uri:
        parts = urlsplit(str(path))
        if parts.scheme != 'file' or parts.query != 'mode=ro':
            raise ValueError('Unsupported store reference')
        path = Path(url2pathname(parts.path))
        if not exists(path):
            raise FileNotFoundError(path)
    connection = Connection(path, close_on_exit=factory is not None)
    if uri:
        connection.read_only = True
        connection._query('SET SESSION TRANSACTION READ ONLY')
    return connection

@lru_cache(maxsize=1024)
def register_store(path):
    resolved = str(Path(path).resolve())
    scope = scope_id(path)
    with closing(raw_connection(autocommit=True)) as db, db.cursor() as cur:
        cur.execute('CREATE TABLE IF NOT EXISTS repository_stores (store_id CHAR(24) PRIMARY KEY, '
                    'location LONGTEXT NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4')
        cur.execute('INSERT INTO repository_stores VALUES(%s,%s) ON DUPLICATE KEY UPDATE store_id=store_id',
                    (scope, resolved))
        cur.execute('SELECT location FROM repository_stores WHERE store_id=%s', (scope,))
        if os.path.normcase(cur.fetchone()[0]) != os.path.normcase(resolved):
            raise RuntimeError('Storage namespace conflict')


def store_paths(root):
    root = Path(root).resolve()
    with closing(raw_connection()) as db, db.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='repository_stores'")
        if not cur.fetchone():
            return []
        cur.execute('SELECT location FROM repository_stores')
        return sorted(p for row in cur for p in [Path(row[0])] if p.is_relative_to(root))


def table_names(path):
    suffix = '__' + scope_id(path)
    with closing(raw_connection()) as db, db.cursor() as cur:
        cur.execute('SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() '
                    'AND RIGHT(table_name,26)=%s ORDER BY table_name', (suffix,))
        return [name[:-len(suffix)] for (name,) in cur]


def export_rows(path):
    """Coherent snapshot including hidden insertion order, excluding derived digest columns."""
    names = table_names(path)
    with closing(raw_connection()) as db, db.cursor() as cur:
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        result = {}
        for table in names:
            name = physical(path, table)
            cur.execute('SELECT column_name,extra FROM information_schema.columns WHERE table_schema=DATABASE() '
                        'AND table_name=%s ORDER BY ordinal_position', (name,))
            cols = [(k,extra) for k,extra in cur if 'GENERATED' not in extra or 'DEFAULT_GENERATED' in extra and 'STORED' not in extra]
            ordering = next(k for k,extra in cols if 'auto_increment' in extra)
            columns = [k for k,_ in cols]
            select = ','.join('`'+k+'`' for k in columns)
            cur.execute(f'SELECT {select} FROM `{name}` ORDER BY `{ordering}`')
            result[table] = {'columns':columns, 'rows':list(cur.fetchall())}
        return result

def check_tables(path):
    names = table_names(path)
    with closing(raw_connection()) as db, db.cursor() as cur:
        for name in names:
            cur.execute('CHECK TABLE `'+physical(path, name)+'` QUICK')
            if not any(row[2:] == ('status','OK') for row in cur):
                return False
    return bool(names)
