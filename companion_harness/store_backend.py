"""Select the application store, or explicitly open a legacy SQLite evaluation fixture."""
import os
from pathlib import Path
import sqlite3

from pymysql import MySQLError
from . import mysql_storage

Row = sqlite3.Row
Connection = sqlite3.Connection
Error = (sqlite3.Error, MySQLError)


def using_mysql():
    backend = os.environ.get('PET_STORAGE_BACKEND', 'mysql').strip().lower()
    if backend not in ('mysql', 'sqlite'):
        raise ValueError('PET_STORAGE_BACKEND must be mysql or sqlite')
    return backend == 'mysql'


def connect(path, **kwargs):
    return (mysql_storage.connect if using_mysql() else sqlite3.connect)(path, **kwargs)


def exists(path, table=None):
    if using_mysql():
        return mysql_storage.exists(path, table)
    return bool(path and Path(path).is_file())


def initialize(path, *tables):
    if not using_mysql():
        return False
    for table in tables:
        mysql_storage.prepare(Path(path), table)
    return True
