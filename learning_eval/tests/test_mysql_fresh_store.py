"""Real local MySQL smoke test. The fixture uses a separate temporary storage identity."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from companion_harness import store_backend as storage


@unittest.skipUnless(storage.using_mysql(), 'requires local MySQL')
class MysqlFreshStoreTests(unittest.TestCase):
    def test_business_reopen_and_isolation(self):
        from companion_harness.workspace import ProjectWorkspace
        from session_repository import SessionRepository
        from agent_core.context_compaction import ContextCompactor
        from companion_harness.mysql_storage import schemas, prepare
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for table in schemas():
                with self.subTest(table=table):
                    prepare(root/'schema-check', table)
            sessions = SessionRepository(root/'sessions.sqlite', 'u')
            project = sessions.create_project('测试项目')
            session = sessions.create(project_id=project['project_id'])
            sid = session['session_id']
            sessions.append(sid, '你', '一次真实写入')
            reopened = SessionRepository(root/'sessions.sqlite', 'u')
            self.assertIn('一次真实写入', str(reopened.messages(sid)))
            self.assertEqual(SessionRepository(root/'sessions.sqlite', 'other').projects(), [])
            uri = (root/'sessions.sqlite').resolve().as_uri() + '?mode=ro'
            with closing(storage.connect(uri, uri=True)) as reader:
                reader.execute('BEGIN')
                self.assertEqual(reader.execute('SELECT COUNT(*) FROM sessions').fetchone()[0],1)
                reader.commit()
                with self.assertRaises(PermissionError):
                    reader.execute('DELETE FROM sessions')
            from agent_core.context_sources import _target
            origin = _target(root/'sessions.sqlite', 'sessions', {'user_id':'u','session_id':sid}, '会话')
            self.assertEqual(origin['kind'], 'mysql')
            self.assertIn(origin['physical_table'], origin['query'])
            ws = ProjectWorkspace(root, 'u', project['project_id'], session['thread_id'])
            ws.learning.record('数据库', 'review', '练习')
            ws.knowledge.add('第一节', '索引可以加快查找。', document_id='doc-1')
            ws.memory.save('preferences', '讲解', '先讲概念')
            self.assertEqual(ws.knowledge.list()[0]['id'], 'doc-1')
            archive = dict(scope={'thread_id':'thread'}, archive_root=ws.root)
            self.assertTrue(ContextCompactor(**archive).archive_receipt('worker', 'ref', 'call', '完整正文'))
            self.assertEqual(ContextCompactor(**archive).original_receipt('worker','ref','call'), '完整正文')
            reopened_ws = ProjectWorkspace(root, 'u', project['project_id'], session['thread_id'])
            self.assertEqual(reopened_ws.memory.list('preferences')[0]['content'], '先讲概念')
            self.assertEqual(ProjectWorkspace(root, 'u', 'other', 't').knowledge.list(), [])
            self.assertFalse(list(root.rglob('*.sqlite*')))
