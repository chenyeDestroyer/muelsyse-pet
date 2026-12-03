"""Explicit, scoped chat reset. Dry-run by default; business and material tables stay intact."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3



CHAT_TABLES = {
    'session_messages', 'execution_trace', 'session_attachments', 'side_messages', 'side_quotes',
    'side_threads', 'public_message_bindings', 'session_selection', 'sessions',
    'lab_conversation_messages', 'lab_conversation_imports', 'agent_turn_results',
    'supervisor_turn_history', 'conversation_inputs', 'record_search_history', 'record_search_runs',
    'knowledge_read_snapshots', 'task_threads', 'resume_checkpoints', 'resume_attempts', 'resume_jobs',
    'checkpoints', 'checkpoint_writes', 'checkpoint_blobs', 'writes',
}
SUMMARY_TABLES = {'lab_conversation_summaries', 'relationship_summaries'}


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)


def reset_database(path, user_id, *, apply=False, private=False):
    """Use an explicit table allowlist; never touch plan, exercise, note or document tables."""
    path = Path(path).resolve()
    if not path.is_file():
        return None
    report = {'path': str(path), 'tables': {}, 'dropped': [], 'columns_removed': []}
    connect = sqlite3.connect(path, timeout=10) if apply else readonly(path)
    with closing(connect) as db:
        db.row_factory = sqlite3.Row
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        def preserved_fingerprint():
            result = {}
            for table in sorted(tables - CHAT_TABLES - SUMMARY_TABLES):
                if table.startswith('sqlite_'):
                    continue
                # Hash rows without printing business text or secrets in the reset report.
                name = table.replace('"', '""')
                rows = sorted(repr(tuple(r)) for r in db.execute(f'SELECT * FROM "{name}"'))
                result[table] = {'rows': len(rows), 'sha256': hashlib.sha256('\n'.join(rows).encode()).hexdigest()}
            return result
        before = preserved_fingerprint()
        # An ownerless graph table may only be reset in a verified per-user/private database.
        with db:
            if apply:
                db.execute('PRAGMA secure_delete=ON')
                db.execute('BEGIN IMMEDIATE')
            for table in sorted(tables & (CHAT_TABLES | SUMMARY_TABLES)):
                columns = {r['name'] for r in db.execute(f'PRAGMA table_info("{table}")')}
                if 'user_id' in columns:
                    where, args = ' WHERE user_id=?', (user_id,)
                elif private:
                    where, args = '', ()
                else:
                    raise ValueError(f'Ownerless table requires verified private database: {path}/{table}')
                report['tables'][table] = db.execute(f'SELECT COUNT(*) FROM "{table}"' + where, args).fetchone()[0]
                if apply:
                    db.execute(f'DELETE FROM "{table}"' + where, args)
                if table in SUMMARY_TABLES and private:
                    report['dropped'].append(table)
                    if apply:
                        db.execute(f'DROP TABLE "{table}"')
            for table in ('sessions', 'side_threads'):
                if table not in tables:
                    continue
                columns = {r['name'] for r in db.execute(f'PRAGMA table_info("{table}")')}
                if private:
                    for column in ('summary', 'summary_cursor'):
                        if column in columns:
                            report['columns_removed'].append(f'{table}.{column}')
                            if apply:
                                db.execute(f'ALTER TABLE "{table}" DROP COLUMN "{column}"')
            if apply and before != preserved_fingerprint():
                raise RuntimeError('Unrelated business data changed; rolling back this database')
        report['preserved_tables'] = before
        if apply:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    return report
