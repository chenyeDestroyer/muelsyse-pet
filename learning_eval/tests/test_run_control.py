"""Offline acceptance for durable jobs; provider APIs are never used."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from companion_harness.jobs import JobStore, JobConflict


class JobTests(unittest.TestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(dir=reports)
        self.addCleanup(self.temp.cleanup)
        self.store = JobStore(Path(self.temp.name) / 'jobs.sqlite', 'user-a')

    def create(self):
        return self.store.create('session-a', 'project-a', 'thread-a', '保存原始答案', 'ui-1')

    def test_resume_keeps_origin_and_restart_has_new_identity(self):
        job = self.create()
        claim = self.store.claim(job['job_id'], 'session-a', job['revision'], 'command-1')
        self.store.finish(claim, {'status': 'cancelled', 'usage': {'total_tokens': 12, 'calls': 1, 'complete': True}})
        claim.close()
        old = self.store.get(job['job_id'], 'session-a')
        resumed = self.store.claim(old['job_id'], 'session-a', old['revision'], 'command-2')
        self.assertEqual(resumed.job['origin_message_id'], 'ui-1')
        self.store.finish(resumed, {'status': 'completed'})
        resumed.close()
        child = self.store.create('session-a', 'project-a', 'thread-a', '修改后的答案', 'ui-4', parent_id=job['job_id'])
        self.assertNotEqual(child['job_id'], job['job_id'])
        self.assertEqual(child['parent_id'], job['job_id'])
        self.assertEqual(self.store.get(job['job_id'], 'session-a')['attempts'][0]['usage']['total_tokens'], 12)

    def test_owner_and_scope_and_revision_are_checked(self):
        job = self.create()
        claim = self.store.claim(job['job_id'], 'session-a', job['revision'], 'command-1')
        try:
            with self.assertRaises(JobConflict):
                self.store.claim(job['job_id'], 'session-a', claim.job['revision'], 'command-2')
            with self.assertRaises((KeyError, JobConflict)):
                self.store.get(job['job_id'], 'another-session')
        finally:
            self.store.finish(claim, {'status': 'cancelled'})
            claim.close()
        with self.assertRaises(JobConflict):
            self.store.claim(job['job_id'], 'session-a', job['revision'], 'command-3')

    def test_checkpoint_survives_reopen(self):
        job = self.create()
        self.store.put(job['job_id'], 'draft', {'body': '完整草稿'})
        reopened = JobStore(self.store.path, 'user-a')
        self.assertEqual(reopened.load(job['job_id'], 'draft')['body'], '完整草稿')
        with self.assertRaises(KeyError):
            JobStore(self.store.path, 'other-user').get(job['job_id'], 'session-a')

    def test_file_published_before_receipt_is_reconciled(self):
        from companion_harness.note_commit import commit_note
        from companion_harness.workspace import ProjectWorkspace
        ws = ProjectWorkspace(Path(self.temp.name) / 'work', 'user-a', 'project-a', 'thread-a')
        job = self.create()
        arguments = dict(action='create', title='总结', content='同一份内容', note_id='', expected_version='')
        first = commit_note(self.store, job['job_id'], ws, 'op-1', arguments)
        self.store.put(job['job_id'], 'note:op-1', {**self.store.load(job['job_id'], 'note:op-1'), 'status': 'dispatched'})
        second = commit_note(self.store, job['job_id'], ws, 'op-1', arguments)
        self.assertEqual(first['note_id'], second['note_id'])
        self.assertEqual(len(ws.notes.list()), 1)
        ws.notes.read(first['note_id']).path.write_text('用户编辑过的内容', encoding='utf-8')
        with self.assertRaises(JobConflict):
            commit_note(self.store, job['job_id'], ws, 'op-1', arguments)

    def test_modified_or_missing_checkpoint_input_is_not_reused(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        ws = ProjectWorkspace(Path(self.temp.name)/'work', 'user-a', 'project-a', 'thread-a')
        job = self.create()
        claim = self.store.claim(job['job_id'], 'session-a', job['revision'], 'one')
        try:
            context = DurableContext(claim, RunControl())
            context.configure(ws, {'version':1})
            note = ws.notes.save('资料', '原始正文')
            self.store.put(job['job_id'], 'guard:note:' + note.note_id, {'id':note.note_id,'version':ws.read_note(note.note_id)['version']})
            note.path.write_text('用户改了正文', encoding='utf-8')
            with self.assertRaises(JobConflict):
                context.configure(ws, {'version':1})
            with self.assertRaises(JobConflict):
                context.configure(ws, {'version':2})
        finally:
            claim.close()


class ControllerTests(unittest.TestCase):
    def setUp(self):
        import asyncio
        from threading import Event
        from app_runtime import AppRuntime
        from session_repository import SessionRepository
        from settings_store import SettingsStore
        root = Path(__file__).resolve().parents[1]/'reports'
        root.mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(dir=root)
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.ready = Event()
        self.calls = []
        def runner(message, emit, run_control, **kwargs):
            self.calls.append(message)
            if len(self.calls) > 1:
                return {'answer':'新一次执行完成：' + message,'status':'completed'}
            async def work():
                self.ready.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return {'answer':'已停止。','status':'cancelled','stop_reason':'cancelled',
                            'usage':{'calls':1,'input_tokens':4,'output_tokens':1,'total_tokens':5,'complete':True}}
            return asyncio.run(run_control.run(work()))
        self.runtime = AppRuntime(SessionRepository(folder/'sessions.sqlite', 'u'), runner=runner, settings=SettingsStore(folder))
        self.session = self.runtime.active_session_id
        def cleanup():
            if self.runtime.busy:
                active = self.runtime.snapshot()['active_run']
                self.runtime.stop_run(self.session, active['run_id'])
                self.runtime.wait_idle(10)
        self.addCleanup(cleanup)

    def stop_first(self):
        run_id = self.runtime.submit(self.session, '原来的要求', command_id='initial')
        self.assertTrue(self.ready.wait(5))
        self.runtime.stop_run(self.session, run_id)
        self.assertTrue(self.runtime.wait_idle(10))
        return self.runtime.jobs.list(self.session)[0]

    def test_natural_continue_passes_raw_input_and_candidate(self):
        job = self.stop_first()
        self.runtime.submit(self.session, '继续')
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual(self.calls, ['原来的要求', '继续'])
        self.assertEqual(self.runtime.jobs.get(job['job_id'], self.session)['status'], 'cancelled')
        current = next(j for j in self.runtime.jobs.list(self.session) if j['extra'].get('followup_candidates'))
        self.assertEqual(current['extra']['followup_candidates'][0]['job_id'], job['job_id'])

    def test_mixed_input_is_accepted_and_explicit_restart_is_new_job(self):
        job = self.stop_first()
        self.runtime.submit(self.session, '继续，但换一个主题')
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual(self.calls[-1], '继续，但换一个主题')
        self.runtime.submit(self.session, '修改后的完整要求', task_action='restart', job_id=job['job_id'], expected_revision=job['revision'])
        self.assertTrue(self.runtime.wait_idle(10))
        new = next(item for item in self.runtime.jobs.list(self.session) if item['parent_id'])
        self.assertEqual(new['parent_id'], job['job_id'])
        self.assertEqual(self.calls[-1], '修改后的完整要求')

    def test_repeated_command_does_not_run_twice(self):
        self.stop_first()
        count = len(self.runtime.repository.messages(self.session))
        self.runtime.submit(self.session, '原来的要求', command_id='initial')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.runtime.repository.messages(self.session)), count)

    def test_explicit_new_action_has_priority_over_continue_word(self):
        self.stop_first()
        self.runtime.submit(self.session, '继续', task_action='new')
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual(self.calls[-1], '继续')
        self.assertEqual(len(self.runtime.jobs.list(self.session)), 2)

    def test_continue_without_interrupted_job_is_regular_chat(self):
        self.runtime.submit(self.session, '继续')
        self.assertTrue(self.ready.wait(5))
        self.assertEqual(self.calls, ['继续'])

    def test_two_continue_clicks_share_the_live_attempt(self):
        run_id = self.runtime.submit(self.session, '原来的要求')
        self.assertTrue(self.ready.wait(5))
        active = self.runtime.snapshot()['active_run']
        again = self.runtime.submit(self.session, '继续原任务', task_action='resume', job_id=active['job_id'], expected_revision=1)
        self.assertEqual(again, run_id)
        self.runtime.stop_run(self.session, run_id)
        self.assertTrue(self.runtime.wait_idle(10))

class DurableBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        root = Path(__file__).resolve().parents[1]/'reports'
        root.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(dir=root)
        self.addCleanup(temporary.cleanup)
        store = JobStore(Path(temporary.name)/'jobs.sqlite', 'u')
        job = store.create('s', 'p', 't', '保存笔记', 'origin')
        claim = store.claim(job['job_id'], 's', job['revision'], 'first')
        self.addCleanup(claim.close)
        context = DurableContext(claim, RunControl())
        ws = ProjectWorkspace(Path(temporary.name)/'work', 'u', 'p', 't')
        context.configure(ws, {'fixture':1})
        return context, ws

    async def test_unknown_write_does_not_execute_twice(self):
        from types import SimpleNamespace
        context, ws = self.fixture()
        call = {'name':'document_write','args':{'filename':'summary.md','content':'one'},'id':'write-one'}
        request = SimpleNamespace(tool_call=call)
        request.override = lambda **kwargs: request
        calls = []
        async def handler(request):
            calls.append(1)
            raise OSError('simulated lost acknowledgement')
        with self.assertRaises(OSError):
            await context.tool(request, handler, 'single')
        with self.assertRaises(JobConflict):
            context.configure(ws, {'fixture':1})
        with self.assertRaises(JobConflict):
            await context.tool(request, handler, 'single')
        self.assertEqual(len(calls), 1)

    async def test_repeated_cancel_waits_for_inflight_write_receipt(self):
        import asyncio
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import patch
        context, ws = self.fixture()
        ready, release = Event(), Event()
        original = context.store.put
        def put(identifier, key, value):
            if key.startswith('note:') and value.get('status') == 'committed':
                ready.set()
                release.wait(10)
            return original(identifier, key, value)
        call = {'name':'write_note','args':{'action':'create','title':'总结','content':'只保存一次','operation_key':'key'},'id':'once'}
        request = SimpleNamespace(tool_call=call)
        with patch.object(context.store, 'put', side_effect=put):
            task = asyncio.create_task(context.control.run(context.tool(request, None, 'single')))
            self.assertTrue(await asyncio.to_thread(ready.wait, 5))
            context.control.stop()
            await asyncio.sleep(.01)
            context.control.stop()
            await asyncio.sleep(.01)
            self.assertFalse(task.done())
            with self.assertRaises(JobConflict):
                context.store.claim(context.job_id, 's', context.job['revision'], 'second')
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(ws.notes.list()), 1)
        self.assertEqual(context.load('tool:single:once')['status'], 'done')


if __name__ == '__main__':
    unittest.main()
