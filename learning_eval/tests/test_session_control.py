"""会话恢复/排队/调整的真实AppRuntime与SQLite测试，不调用模型服务。"""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from agent_core.durable import CURRENT_JOB
from app_runtime import AppRuntime
from companion_harness.jobs import JobConflict
from session_repository import SessionRepository
from settings_store import SettingsStore


class SessionControlTests(unittest.TestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1]/'reports'
        self.temp = TemporaryDirectory(dir=reports); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ready, self.release = Event(), Event()
        self.calls = []

        def runner(message, run_control, **kwargs):
            durable = CURRENT_JOB.get()
            self.calls.append({'message':message, 'job_id':durable.job_id, 'action':durable.action})
            async def work():
                if len(self.calls) == 1:
                    self.ready.set()
                    while not self.release.is_set():
                        if hasattr(run_control, 'boundary'): await run_control.boundary()
                        else: run_control.check()
                        await asyncio.sleep(.01)
                return {'answer':'完成：'+message, 'status':'completed'}
            try: return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer':'已安全暂停', 'status':'cancelled', 'stop_reason':'cancelled'}
        self.runner = runner
        self.runtime = self.make_runtime()
        self.session = self.runtime.active_session_id
        self.addCleanup(self.cleanup_runtime)

    def make_runtime(self):
        return AppRuntime(SessionRepository(self.root/'sessions.sqlite','u'),
                          runner=self.runner, settings=SettingsStore(self.root))

    def cleanup_runtime(self):
        self.release.set()
        if self.runtime.busy:
            active=self.runtime.snapshot()['active_run']
            try:self.runtime.stop_run(active['session_id'],active['run_id'])
            except JobConflict:pass  # worker可能已在快照返回之后结束。
        self.runtime.wait_idle(10)

    def start(self):
        run=self.runtime.submit(self.session,'原要求',command_id='first')
        self.assertTrue(self.ready.wait(5))
        return run

    def queue(self, message, command):
        try:
            return self.runtime.submit(self.session,message,input_mode='queue',command_id=command)
        except (TypeError, RuntimeError) as error:
            self.fail('繁忙期间应持久接收排队输入，而非拒绝：'+str(error))

    def test_fifo_queue_does_not_pollute_active_user_boundary(self):
        self.start()
        before=len(self.runtime.repository.messages(self.session))
        first=self.queue('第二件事','second'); second=self.queue('第三件事','third')
        self.assertNotEqual(first,second)
        self.assertEqual(len(self.runtime.repository.messages(self.session)),before)
        self.release.set(); self.assertTrue(self.runtime.wait_idle(15))
        self.assertEqual([r['message'] for r in self.calls],['原要求','第二件事','第三件事'])

    def test_duplicate_queued_command_executes_once(self):
        self.start()
        first=self.queue('第二件事','second')
        self.assertEqual(first,self.queue('第二件事','second'))
        with self.assertRaises(JobConflict): self.runtime.submit(self.session,'换正文',input_mode='queue',command_id='second')
        self.release.set(); self.assertTrue(self.runtime.wait_idle(15))
        self.assertEqual(len(self.calls),2)

    def test_user_stop_holds_queue_until_explicit_continue(self):
        run=self.start(); self.queue('第二件事','second')
        self.runtime.stop_run(self.session,run)
        self.assertTrue(self.runtime.wait_idle(10)); self.assertEqual(len(self.calls),1)
        self.assertTrue(self.runtime.pending_inputs(self.session))
        self.runtime.resume_queue(self.session)
        self.assertTrue(self.runtime.wait_idle(10)); self.assertEqual(len(self.calls),2)

    def test_exact_resume_claims_original_job_and_original_graph_mode(self):
        run=self.start(); self.runtime.stop_run(self.session,run)
        self.assertTrue(self.runtime.wait_idle(10))
        job=self.runtime.jobs.list(self.session)[0]
        self.runtime.submit(self.session,'继续原任务',task_action='resume',job_id=job['job_id'],
                            expected_revision=job['revision'],command_id='resume')
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual(self.calls[-1]['job_id'],job['job_id'])
        self.assertEqual(self.calls[-1]['action'],'resume')
        self.assertEqual(self.calls[-1]['message'],'原要求')

    def test_steer_quiesces_old_attempt_then_continues_same_job(self):
        run=self.start(); job_id=self.calls[0]['job_id']
        try:
            self.runtime.submit(self.session,'不要保存，只解释',input_mode='steer',expected_run_id=run,command_id='steer')
        except TypeError as error: self.fail('尚不支持运行中调整：'+str(error))
        self.assertTrue(self.runtime.wait_idle(15))
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[-1]['job_id'],job_id)
        self.assertEqual(self.calls[-1]['action'],'steer')
        self.assertEqual(self.calls[-1]['message'],'不要保存，只解释')

    def test_queue_cancel_and_reopen_preserve_remaining_inputs(self):
        run=self.start(); first=self.queue('取消这项','second'); self.queue('保留这项','third')
        self.runtime.cancel_input(self.session,first)
        self.runtime.stop_run(self.session,run); self.assertTrue(self.runtime.wait_idle(10))
        self.runtime=self.make_runtime()
        self.assertEqual([r['message'] for r in self.runtime.pending_inputs(self.session)],['保留这项'])
        self.runtime.resume_queue(self.session)
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual([r['message'] for r in self.calls],['原要求','保留这项'])

    def test_stale_steer_does_not_stop_current_run(self):
        self.start()
        try:
            with self.assertRaises(JobConflict):
                self.runtime.submit(self.session,'调整方向',input_mode='steer',expected_run_id='stale',command_id='bad')
        except TypeError as error: self.fail('尚无运行编号校验：'+str(error))
        self.assertFalse(self.runtime._run_control.stopped.is_set())

    def test_steer_new_attachment_is_retained_for_later_exact_resume(self):
        import base64
        run=self.start();job_id=self.calls[0]['job_id']
        self.runtime.submit(self.session,'补充资料',input_mode='steer',expected_run_id=run,command_id='source',
            attachments=[{'name':'补充.txt','content_base64':base64.b64encode('资料内容'.encode()).decode()}])
        self.assertTrue(self.runtime.wait_idle(15))
        job=self.runtime.jobs.get(job_id,self.session)
        identifiers=job['extra']['attachment_ids']
        self.assertEqual(len(identifiers),1)
        self.assertEqual(self.runtime.repository.attachments(self.session,identifiers)[0]['content'],'资料内容')

    def test_repeated_consecutive_steer_keeps_original_acceptance_response(self):
        run=self.start()
        with self.runtime._lock:
            for index in range(3):
                self.assertEqual(self.runtime.submit(self.session,'修改'+str(index),input_mode='steer',
                    expected_run_id=run,command_id='change-'+str(index)),run)
        self.assertTrue(self.runtime.wait_idle(15))
        self.assertEqual(self.runtime.submit(self.session,'修改1',input_mode='steer',
            expected_run_id=run,command_id='change-1'),run)

    def test_explicit_new_action_is_queued_without_reinterpreting_as_steer(self):
        self.start()
        with self.runtime._lock:
            self.runtime.submit(self.session,'这项新任务不要保存',task_action='new',command_id='explicit-new')
            self.assertEqual(self.runtime.pending_inputs(self.session)[0]['state'],'queued')

    def test_queue_storage_failure_releases_run_and_prevents_automatic_dispatch(self):
        from unittest.mock import patch
        run=self.start();self.queue('尚未执行','waiting')
        with patch.object(self.runtime.inputs,'hold',side_effect=OSError('disk unavailable')):
            self.runtime.stop_run(self.session,run)
            self.assertTrue(self.runtime.wait_idle(6),'队列保存失败也必须释放执行状态')
        self.runtime.submit(self.session,'另一个明确的新任务',task_action='new',command_id='next')
        self.assertTrue(self.runtime.wait_idle(6))
        self.assertEqual([c['message'] for c in self.calls],['原要求','另一个明确的新任务'])


    def test_pending_input_can_be_explicitly_resumed_after_failed_hold(self):
        from unittest.mock import patch
        run=self.start()
        self.runtime._run_control.input_source=lambda:[]  # 模拟旧模型尚未到输入分类边界。
        with patch.object(self.runtime.inputs,'hold',side_effect=OSError('disk unavailable')):
            with self.runtime._lock:
                self.runtime.submit(self.session,'保留的追加要求',command_id='pending')
                self.runtime.stop_run(self.session,run)
            self.assertTrue(self.runtime.wait_idle(6))
        self.assertEqual(self.runtime.pending_inputs(self.session)[0]['state'],'pending')
        self.assertIsNotNone(self.runtime.resume_queue(self.session))
        self.assertTrue(self.runtime.wait_idle(6))
        self.assertEqual(self.calls[-1]['message'],'保留的追加要求')


if __name__ == '__main__': unittest.main()
