"""第一批存储整理：真实临时SQLite与旧目录合同，不调用模型。"""
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from session_repository import SessionRepository
from agent_core.conversation_store import ConversationStore
from companion_harness import project_storage


class StoragePathsTests(unittest.TestCase):
    def paths_class(self, name):
        cls = getattr(project_storage, name, None)
        self.assertIsNotNone(cls, f'缺少统一路径对象 {name}')
        return cls

    def test_session_database_names_and_relative_configuration_stay_compatible(self):
        cls = self.paths_class('SessionPaths')
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict('os.environ', {'PET_SESSIONS_DB': 'private/custom.sqlite'}):
                paths = cls.configured(root)
            self.assertEqual(paths.sessions, root/'private'/'custom.sqlite')
            self.assertEqual(paths.jobs, root/'private'/'custom.jobs.sqlite')
            self.assertEqual(paths.graphs, root/'private'/'custom.jobs.graphs.sqlite')
            self.assertFalse((root/'private').exists(), '解析路径不能顺带创建数据库/目录')

    def test_default_project_layout_is_exactly_the_old_layout_without_creating_it(self):
        cls = self.paths_class('ProjectPaths')
        with TemporaryDirectory() as folder:
            base = Path(folder)/'not-created'
            paths = cls.for_project(base, 'user-a', 'project-a', 'role-a')
            identity = lambda value: hashlib.sha256(value.encode()).hexdigest()[:24]
            user = base/'users'/identity('user-a')
            root = user/'projects'/identity('project-a')
            self.assertEqual(paths.internal, root)
            self.assertEqual(paths.storage, root)
            self.assertEqual(paths.learning, root/'learning.sqlite')
            self.assertEqual(paths.memory, user/'memory.sqlite')
            self.assertEqual(paths.notes, root/'notes')
            self.assertEqual(paths.assets, root/'assets')
            self.assertEqual(paths.outputs, root/'outputs')
            self.assertEqual(paths.character_knowledge, user/'characters'/identity('role-a')/'knowledge')
            self.assertFalse(base.exists())

    def test_registered_project_keeps_visible_materials_and_hidden_internal_paths(self):
        cls = self.paths_class('ProjectPaths')
        with TemporaryDirectory() as folder:
            root = Path(folder)
            location, key = project_storage.create_storage(str(root), '学习项目', 'u', 'p')
            record = {'user_id':'u', 'project_id':'p', 'storage_path':location, 'storage_key':key}
            paths = cls.for_project(root/'harness', 'u', 'p', 'role', record)
            self.assertEqual(paths.storage, Path(location))
            self.assertEqual(paths.internal, Path(location)/'.companion')
            self.assertEqual(paths.notes, Path(location)/'notes')
            self.assertEqual(paths.learning, Path(location)/'.companion'/'learning.sqlite')
            with self.assertRaises(ValueError):
                cls.for_project(root/'harness', 'another-user', 'p', 'role', record)

    def test_request_directory_rejects_escape_and_does_not_write(self):
        function = getattr(project_storage, 'request_directory', None)
        self.assertIsNotNone(function, '缺少统一请求目录函数')
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(function(root, 'req-123'), root/'requests'/'req-123')
            for identifier in ('../escape', '/absolute', 'x/y', 'x\\y', '', '..'):
                with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                    function(root, identifier)
            self.assertFalse((root/'requests').exists())


class ConversationEntryTests(unittest.TestCase):
    def service(self):
        self.assertIsNotNone(importlib.util.find_spec('conversation_service'), '缺少统一会话保存入口')
        return importlib.import_module('conversation_service')

    def test_ui_old_rows_attachments_reply_and_delivery_remain_readable(self):
        service = self.service()
        with TemporaryDirectory() as folder:
            path = Path(folder)/'sessions.sqlite'
            repo = SessionRepository(path, 'u')
            sid = repo.create()['session_id']
            repo.append(sid, '你', '旧问题')
            repo.append(sid, '缪尔赛思', '旧回答')
            writer = service.SessionConversation(repo)
            metadata = writer.user(sid, '新问题', attachments=[{'name':'a.txt','content':'原文','size':6}])
            self.assertEqual(metadata[0]['name'], 'a.txt')
            writer.reply(sid, '中间说明\n\n最终回答')
            writer.reply(sid, '中间说明\n\n最终回答')
            usage = {'total_tokens':123, 'calls':2}
            stages = [{'stage_id':'s1','status':'delivered'}]
            self.assertEqual(writer.delivery(sid, 2, usage, stages), [3])
            restored = SessionRepository(path, 'u').messages(sid)
            self.assertEqual([m['text'] for m in restored], ['旧问题','旧回答','新问题','中间说明\n\n最终回答'])
            self.assertEqual(restored[2]['attachments'][0]['id'], metadata[0]['id'])
            self.assertEqual(restored[3]['usage'], usage)
            self.assertEqual(restored[3]['stages'], stages)
            self.assertNotIn('usage', restored[1], '不能把本轮用量贴到旧回答')
            with repo.connect() as db:
                self.assertEqual(len(list(db.execute('PRAGMA table_info(session_messages)'))), 8)

    def test_internal_entry_preserves_source_ids_and_atomic_result(self):
        service = self.service()
        with TemporaryDirectory() as folder:
            path = Path(folder)/'learning.sqlite'
            old = ConversationStore(path, 'u')
            old.add_user('t', '旧原文', 'old')
            old.add_assistant('t', 'old', '旧正文', speaker_id='role')
            writer = service.AgentConversation(ConversationStore(path, 'u'))
            user = writer.user('t', '新原文', 'ui-2')
            result = {'answer':'新正文','status':'completed'}
            writer.reply('t', user['message_id'], '新正文', speaker_id='role', execution_result=result)
            writer.delivery('t', 'ui-2', {'total_tokens':7}, [{'stage_id':'s'}], context_manifest_ids=['m'])
            reopened = ConversationStore(path, 'u')
            with reopened._connection() as db:
                linked = db.execute("SELECT in_reply_to FROM lab_conversation_messages WHERE user_id='u' AND thread_id='t' AND role='assistant' AND in_reply_to='ui-2'").fetchone()
            self.assertEqual(linked['in_reply_to'], 'ui-2')
            self.assertEqual(reopened.result_for('t', 'ui-2')['context_manifest_ids'], ['m'])
            self.assertEqual(reopened.read_message('t', 'old')['content'], '旧原文')
            self.assertEqual(writer.user('t', '新原文', 'ui-2')['message_id'], 'ui-2')
            with self.assertRaises(ValueError):
                writer.user('t', '篡改原文', 'ui-2')
            writer.user('t', '回滚测试', 'rollback')
            with self.assertRaises(TypeError):
                writer.reply('t', 'rollback', '不该单独提交', execution_result={'not_json':object()})
            self.assertIsNone(reopened.reply_for('t', 'rollback'))

    def test_old_display_import_is_repeatable_and_keeps_roles_and_message_ids(self):
        service = self.service()
        history = [{'position':0,'role':'你','text':'问题'},
                   {'position':1,'role':'系统','text':'提示'},
                   {'position':2,'role':'缪尔赛思','text':'回答'}]
        with TemporaryDirectory() as folder:
            store = ConversationStore(Path(folder)/'learning.sqlite', 'u')
            writer = service.AgentConversation(store)
            writer.import_history('t', history)
            writer.import_history('t', history)
            self.assertEqual(store.context('t')['total_messages'], 2)
            self.assertEqual(store.read_message('t', 'ui-0')['content'], '问题')
            self.assertEqual(store.reply_for('t', 'ui-0')['speaker_id'], 'legacy:缪尔赛思')

    def test_legacy_reply_helper_and_side_adapter_use_the_same_semantics(self):
        service = self.service()
        from execution_engine import append_assistant_once
        class MinimalAdapter:
            rows = None
            def __init__(self): self.rows=[]
            def messages(self, sid): return list(self.rows)
            def append(self, sid, role, text): self.rows.append({'role':role,'text':text})
        adapter = MinimalAdapter()
        writer = service.SessionConversation(adapter)
        writer.user('side', '侧栏问题')
        append_assistant_once(adapter, 'side', '回答')
        writer.reply('side', '回答')
        writer.system('side', '系统提示')
        self.assertEqual([r['role'] for r in adapter.rows], ['你','缪尔赛思','系统'])

    def test_raw_projection_keeps_turns_and_leaves_other_session_alone(self):
        service = self.service()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            repo = SessionRepository(root/'sessions.sqlite', 'u')
            sid = repo.create()['session_id']
            other = repo.create()['session_id']
            writer = service.SessionConversation(repo)
            for question, answer in [('旧问题','旧回答'), ('新问题','新回答')]:
                writer.user(sid, question)
                writer.reply(sid, answer)
            store = ConversationStore(root/'learning.sqlite', 'u')
            service.AgentConversation(store).import_history('t', repo.messages(sid))
            self.assertEqual([m['content'] for m in store.context('t', unbounded_view=True)['recent']],
                             ['旧问题','旧回答','新问题','新回答'])
            self.assertFalse(hasattr(writer, 'project_summary'))
            self.assertNotIn('summary', repo.get(sid))
            self.assertEqual(repo.messages(other), [])

    def test_equal_answers_in_different_turns_are_not_merged(self):
        service = self.service()
        with TemporaryDirectory() as folder:
            repo = SessionRepository(Path(folder)/'sessions.sqlite', 'u')
            sid = repo.create()['session_id']
            writer = service.SessionConversation(repo)
            for text in ('第一次问题','第二次问题'):
                writer.user(sid, text)
                writer.reply(sid, '相同回答')
            self.assertEqual(len(repo.messages(sid)), 4)

    def test_workspace_aliases_and_existing_markdown_keep_their_old_locations(self):
        self.service()
        from companion_harness.workspace import ProjectWorkspace, identity
        with TemporaryDirectory() as folder:
            base = Path(folder)/'work'
            old_root = base/'users'/identity('u')/'projects'/identity('p')
            (old_root/'notes').mkdir(parents=True)
            (old_root/'notes'/'old-note.md').write_text('# 旧笔记\n\n旧正文\n', encoding='utf-8')
            workspace = ProjectWorkspace(base, 'u', 'p', 't')
            self.assertEqual(workspace.root, old_root)
            self.assertEqual(workspace.paths.learning, workspace.learning.database)
            self.assertEqual(workspace.paths.notes, workspace.notes.root)
            self.assertIn('旧正文', workspace.notes.read('old-note').content)
            self.assertEqual(workspace.paths.memory, workspace.memory.path)

    def test_delivery_failure_is_visible_and_does_not_rewrite_text(self):
        service = self.service()
        with TemporaryDirectory() as folder:
            repo = SessionRepository(Path(folder)/'sessions.sqlite', 'u')
            sid = repo.create()['session_id']
            writer = service.SessionConversation(repo)
            writer.user(sid, '问题')
            writer.reply(sid, '已保存正文')
            with patch.object(repo, 'save_delivery', side_effect=OSError('fixture failure')):
                with self.assertRaises(OSError):
                    writer.delivery(sid, 0, {}, [])
            self.assertEqual(repo.messages(sid)[1]['text'], '已保存正文')
