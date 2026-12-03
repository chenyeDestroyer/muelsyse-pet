"""Summary retirement: real SQLite and raw-history consumers, no provider calls."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_core.conversation_store import ConversationStore
from companion_harness.memory import MemoryStore
from companion_harness.memory_selection import MemorySelector
from session_repository import SessionRepository
from session_memory import capture_memory, memory_context
from learning_eval.tests.reset_chat_history import reset_database


class SummaryRetirementTests(unittest.TestCase):
    def test_chat_reset_preserves_business_and_is_repeatable(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'learning.sqlite'
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript('''
                    CREATE TABLE lab_conversation_messages(user_id,content);
                    INSERT INTO lab_conversation_messages VALUES('u','old chat');
                    INSERT INTO lab_conversation_messages VALUES('other','foreign chat');
                    CREATE TABLE lab_conversation_summaries(user_id,summary);
                    INSERT INTO lab_conversation_summaries VALUES('u','old summary');
                    CREATE TABLE practice_archives(question);
                    INSERT INTO practice_archives VALUES('KEEP QUESTION');
                ''')
            preview = reset_database(path, 'u', private=False)
            self.assertEqual(preview['tables']['lab_conversation_messages'], 1)
            result = reset_database(path, 'u', private=False, apply=True)
            self.assertEqual(result['preserved_tables']['practice_archives']['rows'], 1)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT * FROM lab_conversation_messages').fetchall(), [('other', 'foreign chat')])
                self.assertEqual(db.execute('SELECT * FROM practice_archives').fetchall(), [('KEEP QUESTION',)])
            second = reset_database(path, 'u', private=False, apply=True)
            self.assertEqual(second['tables']['lab_conversation_messages'], 0)

    def test_reset_removes_retired_schema_and_reopens_with_raw_history(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'sessions.sqlite'
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE sessions(user_id,session_id,summary,summary_cursor)')
                db.execute("INSERT INTO sessions VALUES('u','old','old summary',12)")
                db.execute('CREATE TABLE relationship_summaries(scope,text)')
            reset_database(path, 'u', private=True, apply=True)
            reset_database(path, 'u', private=True, apply=True)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual([r[1] for r in db.execute('PRAGMA table_info(sessions)')], ['user_id', 'session_id'])
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='relationship_summaries'").fetchone())

    def test_agent_history_keeps_all_raw_messages_without_chat_summary_storage(self):
        with TemporaryDirectory() as folder:
            store = ConversationStore(Path(folder) / 'learning.sqlite', 'u')
            for index in range(18):
                message = store.add_user('t', f'original-{index}', message_id=f'm-{index}')
                store.add_assistant('t', message['message_id'], f'reply-{index}')
            data = store.context('t', unbounded_view=True)
            self.assertEqual(len(data['recent']), 36)
            self.assertEqual(store.context('t', exclude_message_id='absent')['omitted_messages'], 24)
            self.assertNotIn('summary', data)
            self.assertNotIn('summary_cursor', data)
            self.assertFalse(hasattr(store, 'refresh_summary'))
            with store._connection() as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('lab_conversation_summaries', tables)

    def test_relationship_cards_survive_without_summary_model_or_cache(self):
        with TemporaryDirectory() as folder:
            store = MemoryStore(Path(folder) / 'memory.sqlite')
            row = store.save('relationship:p:c', '称呼', '用户希望被称呼为同学')['memory']
            selector = MemorySelector(store)
            self.assertFalse(hasattr(selector, 'relationship'))
            self.assertEqual(selector.rows(['relationship:p:c'])['relationship:p:c'][0]['id'], row['id'])
            with closing(store.connect()) as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('relationship_summaries', tables)

    def test_opening_context_uses_original_messages_without_summary_fields(self):
        with TemporaryDirectory() as folder:
            repository = SessionRepository(Path(folder) / 'sessions.sqlite', 'u')
            session = repository.create()
            sid = session['session_id']
            repository.append(sid, '你', '之前学习了条件概率')
            repository.append(sid, '缪尔赛思', '我们保留原始对话')
            captured = capture_memory(repository, sid, '', include_current=True)
            packet = json.loads(memory_context(captured, sid, ''))
            self.assertEqual(packet['current_session_messages'][0]['text'], '之前学习了条件概率')
            self.assertNotIn('current_session_summary', packet)
            self.assertFalse(hasattr(repository, 'set_summary'))
            with repository.connect() as db:
                columns = {r['name'] for r in db.execute('PRAGMA table_info(sessions)')}
            self.assertNotIn('summary', columns)
            self.assertNotIn('summary_cursor', columns)

    def test_empty_repository_starts_new_namespace_and_reopens_same_session(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'sessions.sqlite'
            repository = SessionRepository(path, 'local-user')
            first = repository.ensure_default()
            self.assertNotEqual(first['thread_id'], 'muelsyse-default')
            self.assertEqual(repository.messages(first['session_id']), [])
            self.assertEqual(SessionRepository(path, 'local-user').ensure_default()['session_id'], first['session_id'])


if __name__ == '__main__':
    unittest.main()
