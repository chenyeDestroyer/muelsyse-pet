"""Open a graph checkpoint store independently of the supervisor job ledger."""
from contextlib import asynccontextmanager
from hashlib import sha256
from functools import lru_cache
import os
from pathlib import Path


@asynccontextmanager
async def open_graph(path, config, thread):
    from .store_backend import using_mysql
    if using_mysql():
        from langgraph.checkpoint.mysql.aio import AIOMySQLSaver

        # Distinct project stores and isolated evaluation copies can use identical logical thread IDs.
        from asyncio import to_thread
        thread = await to_thread(register_thread, path, thread)
        factory = AIOMySQLSaver.from_conn_string(mysql_uri())
    else:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        factory = AsyncSqliteSaver.from_conn_string(str(path))
    async with factory as saver:
        yield saver, {**config, "configurable": {**config.get("configurable", {}), "thread_id": thread}}


def thread_key(path, thread):
    identity = os.path.normcase(str(Path(path).resolve())) + "\0" + thread
    return sha256(identity.encode("utf-8")).hexdigest()


@lru_cache(maxsize=4)
def ensure_thread_catalog(database):
    from contextlib import closing
    from .mysql_storage import raw_connection
    with closing(raw_connection(autocommit=True)) as db, db.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS graph_threads "
                    "(thread_id CHAR(64) PRIMARY KEY, logical_thread LONGTEXT NOT NULL, store_location LONGTEXT NOT NULL)")


@lru_cache(maxsize=2048)
def register_thread(path, thread):
    from contextlib import closing
    from .mysql_storage import raw_connection
    key = thread_key(path, thread)
    ensure_thread_catalog(mysql_database())
    with closing(raw_connection(autocommit=True)) as db, db.cursor() as cur:
        cur.execute("INSERT INTO graph_threads VALUES(%s,%s,%s) ON DUPLICATE KEY UPDATE thread_id=thread_id",
                    (key, thread, str(Path(path).resolve())))
    return key


def mysql_database():
    default = 'muelsyse' if os.environ.get('PET_MYSQL_TEST_PASSWORD') else 'muelsyse_pet'
    database = os.environ.get('PET_MYSQL_DATABASE', default)
    if database not in ('muelsyse', 'muelsyse_pet'):
        raise ValueError('Invalid desktop MySQL schema')
    return database


def mysql_uri():
    return f"mysql://muelsyse:{mysql_password()}@{mysql_host()}:3306/{mysql_database()}"


def mysql_host():
    import re
    host = os.environ.get('PET_MYSQL_HOST', '127.0.0.1')
    if not re.fullmatch(r'[a-zA-Z0-9.-]+', host):
        raise ValueError('Invalid MySQL host')
    return host


def mysql_password():
    # Both local Compose and an isolated Harbor trial use generated hex credentials.
    supplied = os.environ.get('PET_MYSQL_TEST_PASSWORD')
    if supplied:
        import re
        if not re.fullmatch(r'[0-9a-f]{32,64}', supplied):
            raise ValueError('Invalid trial credential')
        return supplied
    default = Path(__file__).resolve().parents[1] / ".secrets/mysql/muelsyse"
    return Path(os.environ.get('PET_MYSQL_PASSWORD_FILE', default)).read_text().strip()


async def initialize_mysql():
    from asyncio import to_thread
    await to_thread(ensure_thread_catalog, mysql_database())
    from langgraph.checkpoint.mysql.aio import AIOMySQLSaver
    async with AIOMySQLSaver.from_conn_string(mysql_uri()) as saver:
        await saver.setup()


if __name__ == "__main__":
    import asyncio
    asyncio.run(initialize_mysql())
