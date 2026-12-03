"""公共正文单一来源合同：真实临时SQLite，固定业务结果，无模型服务。"""
import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_core.conversation_store import ConversationStore
from companion_harness.request_pipeline import workspace_for
from conversation_service import AgentConversation, SessionConversation
from session_repository import SessionRepository
from side_conversation import SideStore, SideRepositoryAdapter


class PublicTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.repo = SessionRepository(self.root/'sessions.sqlite', 'u')
        self.session = self.repo.create()
        self.sid = self.session['session_id']
        self.thread = self.session['thread_id']

    def workspace(self, repository=None, sid=None):
        return workspace_for(repository or self.repo, sid or self.sid, base=self.root/'harness')

    def save_turn(self, question='原始问题\n  保留空格', answer='正式回答', message_id='ui-0', ws=None):
        self.repo.append(self.sid, '你', question)
        ws = ws or self.workspace()
        writer = AgentConversation(ws.conversation)
        writer.user(ws.thread_id, question, message_id)
        result = {'answer':answer, 'status':'completed', 'stop_reason':'finished', 'errors':[], 'warnings':[]}
        writer.reply(ws.thread_id, message_id, answer, speaker_id='muelsyse', execution_result=result)
        SessionConversation(self.repo).reply(self.sid, answer)
        return ws, result

    def test_new_public_text_exists_once_and_result_rehydrates_answer(self):
        ws, result = self.save_turn()
        self.assertEqual(len(self.repo.messages(self.sid)), 2)
        with ws.conversation._connection() as db:
            rows = db.execute('SELECT * FROM lab_conversation_messages ORDER BY seq').fetchall()
            self.assertEqual([r['content'] for r in rows], ['', ''], '项目库仍复制了公共正文')
            self.assertTrue(all(json.loads(r['source_json'])['position'] == i for i,r in enumerate(rows)))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM agent_turn_results').fetchone()[0], 0)
        self.assertEqual(ws.conversation.read_message(self.thread, 'ui-0')['content'], '原始问题\n  保留空格')
        self.assertEqual(ws.conversation.result_for(self.thread, 'ui-0'), result)

    def test_reopen_and_same_text_different_turns_keep_identity(self):
        ws, _ = self.save_turn('相同问题', '相同回答')
        self.save_turn('相同问题', '相同回答', 'ui-2', ws)
        reopened = self.workspace()
        self.assertEqual(len(self.repo.messages(self.sid)), 4)
        self.assertNotEqual(reopened.conversation.reply_for(self.thread, 'ui-0')['message_id'],
                            reopened.conversation.reply_for(self.thread, 'ui-2')['message_id'])
        self.assertEqual([m['content'] for m in reopened.conversation.context(self.thread)['recent']],
                         ['相同问题','相同回答'] * 2)
        # 即使脱离正式入口，现有脚本按项目库打开仍能解析持久引用。
        offline = ConversationStore(ws.conversation.path, 'u')
        self.assertEqual(offline.reply_for(self.thread, 'ui-0')['content'], '相同回答')
        self.assertEqual(offline.result_for(self.thread, 'ui-0')['status'], 'completed')

    def test_old_rows_stay_untouched_and_new_history_registers_references(self):
        self.repo.append(self.sid, '你', '老问题')
        self.repo.append(self.sid, '缪尔赛思', '老回答')
        ws = self.workspace()
        # 模拟上一版留下的正文，不执行历史批量迁移。
        old = ConversationStore(ws.conversation.path, 'u')
        old.add_user(self.thread, '老问题', 'ui-0')
        old.add_assistant(self.thread, 'ui-0', '老回答', speaker_id='legacy:缪尔赛思')
        self.repo.append(self.sid, '你', '新问题')
        writer = AgentConversation(ws.conversation)
        writer.import_history(self.thread, self.repo.messages(self.sid)[:-1])
        writer.user(self.thread, '新问题', 'ui-2')
        writer.import_history(self.thread, self.repo.messages(self.sid)[:-1])
        with old._connection() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT content FROM lab_conversation_messages ORDER BY seq')],
                             ['老问题','老回答',''])
        self.assertEqual(ws.conversation.context(self.thread)['total_messages'], 3)

    def test_source_mutation_and_missing_source_are_reported(self):
        ws, _ = self.save_turn()
        with self.repo.connect() as db:
            db.execute("UPDATE session_messages SET role='系统' WHERE user_id='u' AND session_id=? AND position=1", (self.sid,))
        with self.assertRaisesRegex(ValueError, '来源|原文|校验'):
            ws.conversation.result_for(self.thread,'ui-0')
        with self.repo.connect() as db:
            db.execute("UPDATE session_messages SET role='缪尔赛思' WHERE user_id='u' AND session_id=? AND position=1", (self.sid,))
        with self.repo.connect() as db:
            db.execute("UPDATE session_messages SET text='被篡改' WHERE user_id='u' AND session_id=? AND position=0", (self.sid,))
        with self.assertRaisesRegex(ValueError, '来源|原文|校验'):
            ws.conversation.read_message(self.thread, 'ui-0')
        with self.repo.connect() as db:
            db.execute('DELETE FROM session_messages WHERE user_id=? AND session_id=?', ('u',self.sid))
        with self.assertRaisesRegex(ValueError, '来源|原文|不存在'):
            ws.conversation.reply_for(self.thread, 'ui-0')

    def test_legacy_transcript_cannot_overwrite_bound_original(self):
        ws, _ = self.save_turn()
        with self.assertRaisesRegex(ValueError, '原文|绑定'):
            self.repo.save_transcript(self.sid, [('你','替换问题')])
        self.assertEqual(ws.conversation.read_message(self.thread, 'ui-0')['content'], '原始问题\n  保留空格')

    def test_side_thread_uses_side_source_and_never_appends_to_main(self):
        sides = SideStore(self.repo)
        side = sides.ensure(self.sid)
        adapter = SideRepositoryAdapter(sides, side['side_id'])
        adapter.append(side['side_id'], '你', '侧栏问题')
        ws = self.workspace(adapter, side['side_id'])
        writer = AgentConversation(ws.conversation)
        writer.user(ws.thread_id, '侧栏问题', 'ui-0')
        writer.reply(ws.thread_id, 'ui-0', '侧栏回答', speaker_id='muelsyse',
                     execution_result={'answer':'侧栏回答','status':'completed'})
        SessionConversation(adapter).reply(side['side_id'], '侧栏回答')
        self.assertEqual([r['text'] for r in adapter.messages(side['side_id'])], ['侧栏问题','侧栏回答'])
        self.assertEqual(self.repo.messages(self.sid), [])
        with ws.conversation._connection() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT content FROM lab_conversation_messages')], ['', ''])

    def test_index_failure_keeps_atomic_public_result_and_repairs_without_duplicate(self):
        self.repo.append(self.sid, '你', '保存问题')
        ws = self.workspace()
        ws.conversation.add_user(self.thread,'保存问题','ui-0')
        with ws.conversation._connection() as db:
            db.executescript("CREATE TRIGGER reject_reply BEFORE INSERT ON lab_conversation_messages "
                             "WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'injected index failure'); END;")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'injected'):
            ws.conversation.add_assistant(self.thread,'ui-0','已保存',execution_result={'answer':'已保存','status':'completed'})
        self.assertEqual([m['text'] for m in self.repo.messages(self.sid)], ['保存问题','已保存'])
        self.assertEqual(ws.conversation.result_for(self.thread,'ui-0')['status'],'completed')
        with self.repo.connect() as db:
            payload = db.execute("SELECT result_json FROM public_message_bindings WHERE role='assistant'").fetchone()[0]
            self.assertEqual(json.loads(payload),{'status':'completed'})
        with ws.conversation._connection() as db:
            db.execute('DROP TRIGGER reject_reply')
        reopened = self.workspace()
        self.assertEqual(reopened.conversation.reply_for(self.thread,'ui-0')['content'],'已保存')
        self.assertEqual(reopened.conversation.result_for(self.thread,'ui-0')['status'],'completed')
        self.assertEqual(len(self.repo.messages(self.sid)),2)

    def test_bad_result_rolls_back_and_conflicting_replay_does_not_overwrite(self):
        self.repo.append(self.sid, '你', '问题')
        ws = self.workspace()
        ws.conversation.add_user(self.thread,'问题','ui-0')
        with self.assertRaises(TypeError):
            ws.conversation.add_assistant(self.thread,'ui-0','孤立回答',execution_result={'bad':object()})
        self.assertEqual(len(self.repo.messages(self.sid)),1)
        ws.conversation.add_assistant(self.thread,'ui-0','正确回答',execution_result={'answer':'正确回答','status':'completed'})
        with self.assertRaises(ValueError):
            ws.conversation.add_assistant(self.thread,'ui-0','另一回答')
        with self.assertRaises(ValueError):
            ws.conversation.add_user(self.thread,'篡改问题','ui-0')
        self.assertEqual([m['text'] for m in self.repo.messages(self.sid)],['问题','正确回答'])

    def test_public_binding_failure_rolls_back_body_and_result_together(self):
        self.repo.append(self.sid,'你','问题')
        ws = self.workspace()
        ws.conversation.add_user(self.thread,'问题','ui-0')
        with self.repo.connect() as db:
            db.executescript("CREATE TRIGGER reject_binding BEFORE INSERT ON public_message_bindings "
                             "WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'injected binding failure'); END;")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'injected'):
            ws.conversation.add_assistant(self.thread,'ui-0','不能单独提交',execution_result={'answer':'不能单独提交','status':'completed'})
        self.assertEqual(len(self.repo.messages(self.sid)),1)
        self.assertIsNone(ws.conversation.reply_for(self.thread,'ui-0'))

    def test_other_user_and_thread_cannot_read_or_submit_source(self):
        ws, _ = self.save_turn()
        other = ConversationStore(ws.conversation.path,'another-user')
        with self.assertRaises(ValueError):
            other.read_message(self.thread,'ui-0')
        with self.assertRaises(ValueError):
            other.bind_transcript(ws.conversation.transcript)
        with self.assertRaises(ValueError):
            ws.conversation.add_user('another-thread','原始问题\n  保留空格','ui-0')
        with self.assertRaises(ValueError):
            ws.conversation.add_user(self.thread,'不存在的用户消息','ui-999')
        self.assertEqual(len(self.repo.messages(self.sid)),2)

    def test_summary_reads_originals_and_delivery_survives_reopen(self):
        ws = self.workspace()
        for i in range(8):
            self.save_turn(f'问题{i}',f'回答{i}',f'ui-{i*2}',ws)
        self.assertFalse(hasattr(ws.conversation, 'refresh_summary'))
        AgentConversation(ws.conversation).delivery(self.thread,'ui-14',{'total_tokens':17},
            [{'title':'完成'}],context_manifest_ids=['ctx-1'])
        SessionConversation(self.repo).delivery(self.sid,14,{'total_tokens':17},[{'title':'完成'}])
        result = self.workspace().conversation.result_for(self.thread,'ui-14')
        self.assertEqual(result['usage']['total_tokens'],17)
        self.assertEqual(result['context_manifest_ids'],['ctx-1'])
        self.assertEqual(self.repo.messages(self.sid)[15]['usage']['total_tokens'],17)
        self.assertNotIn('summary', ws.conversation.context(self.thread))

    def test_concurrent_same_request_has_one_public_answer(self):
        self.repo.append(self.sid,'你','并发问题')
        ws = self.workspace()
        def submit(_):
            ws.conversation.add_user(self.thread,'并发问题','ui-0')
            return ws.conversation.add_assistant(self.thread,'ui-0','同一回答',execution_result={'answer':'同一回答','status':'completed'})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit,range(4)))
        self.assertEqual(len({r['message_id'] for r in results}),1)
        self.assertEqual(len(self.repo.messages(self.sid)),2)

    def test_real_agent_loop_and_replay_keep_one_note_and_one_public_reply(self):
        from companion_harness.request_pipeline import run_turn
        from learning_eval.tests.test_resume_execution import PausingModel
        self.repo.append(self.sid,'你','保存一篇总结笔记')
        ws = self.workspace()
        model = PausingModel()
        async def execute():
            args = (ws,'保存一篇总结笔记',model,{'name':'测试'},{'id':'fixture'})
            options = dict(message_id='ui-0',executor='single',learn_memory=False,
                           web=False,vision=False)
            first = await run_turn(*args,**options)
            count = len(model.seen)
            second = await run_turn(*args,**options)
            self.assertEqual(len(model.seen),count)
            return first,second
        first,second = asyncio.run(execute())
        self.assertEqual(first['status'],'completed',first)
        self.assertTrue(second['replayed'])
        self.assertEqual(second['answer'],first['answer'])
        self.assertEqual(len(ws.notes.list()),1)
        self.assertEqual([m['text'] for m in self.repo.messages(self.sid)],['保存一篇总结笔记',first['answer']])
        with ws.conversation._connection() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT content FROM lab_conversation_messages')],['',''])

    def test_two_attempts_recover_exact_user_answers_and_preserve_latest_assessment(self):
        from agent_core.context import TurnContext
        self.repo.append(self.sid,'你','请出一道 self 题目')
        ws = self.workspace()
        ws.conversation.add_user(self.thread,'请出一道 self 题目','ui-0')
        turn = TurnContext('u',self.thread,'ui-0','请出一道 self 题目')
        receipt = ws.workflow.create(turn,'self','self 表示什么？','当前实例','判断实例与类是否混淆',
                                     operation_key='self-question',mode='standalone')
        ws.conversation.add_assistant(self.thread,'ui-0','self 表示什么？')
        for position,answer,verdict in [(2,'类本身','incorrect'),(4,'当前实例','correct')]:
            self.repo.append(self.sid,'你',answer)
            ws.conversation.add_user(self.thread,answer,f'ui-{position}')
            current = TurnContext('u',self.thread,f'ui-{position}',answer)
            saved = ws.workflow.assess(current,receipt['archive_id'],'批改：'+verdict,verdict=verdict)
            replay = ws.workflow.assess(current,receipt['archive_id'],'另一份不应覆盖的反馈',verdict='partial')
            self.assertEqual(saved['attempt_id'],replay['attempt_id'])
            ws.conversation.add_assistant(self.thread,f'ui-{position}','反馈：'+verdict)
        archive = self.workspace().workflow.read(receipt['archive_id'])
        self.assertEqual([a['answer'] for a in archive['attempts']],['类本身','当前实例'])
        self.assertEqual(archive['assessment']['verdict'],'correct')
        self.assertEqual(len(archive['attempts']),2)

    def test_legacy_named_speaker_system_message_and_attachments_stay_readable(self):
        self.repo.append(self.sid,'你','带附件的问题',attachments=[{'name':'self.txt','content':'学习资料','size':12}])
        self.repo.append(self.sid,'系统','系统状态')
        self.repo.append(self.sid,'旧角色','旧角色回答')
        self.repo.append(self.sid,'你','新一轮')
        ws = self.workspace()
        AgentConversation(ws.conversation).import_history(self.thread,self.repo.messages(self.sid)[:-1])
        self.assertEqual(ws.conversation.reply_for(self.thread,'ui-0')['speaker_id'],'legacy:旧角色')
        self.assertEqual(ws.conversation.reply_for(self.thread,'ui-0')['content'],'旧角色回答')
        self.assertEqual(self.repo.messages(self.sid)[0]['attachments'][0]['name'],'self.txt')
        self.assertEqual(self.repo.messages(self.sid)[1]['role'],'系统')

    def test_project_reassignment_rebuilds_refs_without_changing_old_store(self):
        ws,_ = self.save_turn()
        project = self.repo.create_project('另一个项目')
        self.repo.move_session(self.sid,project['project_id'])
        moved = self.workspace()
        AgentConversation(moved.conversation).import_history(self.thread,self.repo.messages(self.sid))
        self.assertNotEqual(moved.conversation.path,ws.conversation.path)
        self.assertEqual(moved.conversation.reply_for(self.thread,'ui-0')['content'],'正式回答')
        self.assertEqual(moved.conversation.result_for(self.thread,'ui-0')['status'],'completed')
        self.assertEqual(ws.conversation.reply_for(self.thread,'ui-0')['content'],'正式回答')
        self.assertEqual(len(self.repo.messages(self.sid)),2)

    def check_runtime_after_commit_error(self, side, failed_done=False):
        from app_runtime import AppRuntime
        from settings_store import SettingsStore
        def runner(message,repository,session_id,thread_id,emit,**kwargs):
            ws = self.workspace(repository,session_id)
            position = repository.messages(session_id)[-1]['position']
            ws.conversation.add_user(thread_id,message,f'ui-{position}')
            emit('trace',{'event':'model_started','agent':'supervisor','step':1})
            emit('chunk',{'text':'已提交的完整回答'})
            ws.conversation.add_assistant(thread_id,f'ui-{position}','已提交的完整回答',
                execution_result={'answer':'已提交的完整回答','status':'completed'})
            if failed_done:
                return {'answer':'【本轮执行或保存失败。】\n\n已提交的完整回答','status':'failed',
                        'stop_reason':'injected_index_failure','errors':[{'code':'injected_index_failure'}]}
            raise OSError('injected post-commit failure')
        with patch('companion_harness.service.harness_root',return_value=self.root/'harness'), \
             patch('pet_config.load_dotenv',return_value=False):
            runtime = AppRuntime(self.repo,runner=runner,settings=SettingsStore(self.root))
            if side:
                runtime.side_submit(self.sid,'侧栏问题',[])
            else:
                runtime.submit(self.sid,'主聊天问题')
            self.assertTrue(runtime.wait_idle(15))
            rows = runtime.side_snapshot(self.sid)['messages'] if side else self.repo.messages(self.sid)
        replies = [r for r in rows if r['role'] not in ('你','系统')]
        self.assertEqual([r['text'] for r in replies],['已提交的完整回答'], '后处理异常不应重复追加中断副本')
        self.assertTrue(any(r['role']=='系统' for r in rows),'异常仍需向用户明确展示')
        return runtime

    def test_main_runtime_post_commit_error_keeps_one_answer_and_visible_error(self):
        self.check_runtime_after_commit_error(False)

    def test_side_runtime_post_commit_error_keeps_one_answer_and_visible_error(self):
        self.check_runtime_after_commit_error(True)

    def test_main_runtime_failed_done_after_commit_keeps_one_answer_and_notice(self):
        self.check_runtime_after_commit_error(False,failed_done=True)

    def test_side_runtime_failed_done_after_commit_keeps_one_answer_and_notice(self):
        self.check_runtime_after_commit_error(True,failed_done=True)

    def test_trace_failure_does_not_promote_failed_delivery_to_completed(self):
        with patch('execution_trace.TraceStore.append',side_effect=OSError('injected trace failure')):
            runtime = self.check_runtime_after_commit_error(False,failed_done=True)
        terminals = [e for e,_ in runtime._events if e['type'] in ('done','error')]
        self.assertEqual(terminals[-1]['data']['status'],'failed')


if __name__ == '__main__':
    unittest.main()
