"""真实本机 HTTP / SQLite 会话控制契约；脚本 RunControl 执行器，不调用模型服务。"""
import asyncio
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from agent_core.durable import CURRENT_JOB
from app_runtime import AppRuntime
from companion_harness.jobs import JobConflict
from session_repository import SessionRepository
from settings_store import SettingsStore
from web_server import WebService


class SessionControlHTTPTests(unittest.TestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1] / 'reports' / 'session-control-20261027'
        reports.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(dir=reports)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ('pet_config.load_dotenv', 'execution_engine.load_dotenv', 'session_repository.load_dotenv'):
            loader = patch(name, return_value=False)
            loader.start()
            self.addCleanup(loader.stop)
        harness = patch('companion_harness.service.harness_root', return_value=self.root/'harness')
        harness.start()
        self.addCleanup(harness.stop)
        self.ready, self.release = Event(), Event()
        self.calls = []
        self.runtimes = []
        self.services = []

        def runner(message, emit, run_control, **kwargs):
            durable = CURRENT_JOB.get()
            self.calls.append({'message':message, 'job_id':durable.job_id, 'action':durable.action})
            async def work():
                emit('chunk', {'text':'脚本处理中：' + message})
                if len(self.calls) == 1:
                    self.ready.set()
                    while not self.release.is_set():
                        await run_control.boundary()
                        await asyncio.sleep(.01)
                return {'answer':'脚本完成：' + message, 'status':'completed'}
            try:
                return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer':'脚本已安全暂停', 'status':'cancelled', 'stop_reason':'cancelled'}

        self.runner = runner
        assets = self.root/'web'
        assets.mkdir()
        (assets/'index.html').write_text('<!doctype html><title>隔离 HTTP 夹具</title>', encoding='utf-8')
        self.opener = build_opener(ProxyHandler({}))
        self.cookie = ''
        self.addCleanup(self.cleanup_runtime)
        self.open_service()
        self.session = self.runtime.active_session_id

    def open_service(self):
        self.runtime = AppRuntime(SessionRepository(self.root/'sessions.sqlite', 'fixture'),
                                  runner=self.runner, settings=SettingsStore(self.root))
        self.runtime.harness.root = self.root/'harness'
        self.runtimes.append(self.runtime)
        self.service = WebService(self.runtime, assets_dir=self.root/'web', port=0)
        self.services.append(self.service)
        self.service.start()
        with self.opener.open(self.service.url, timeout=4) as response:
            self.assertEqual(response.status, 200)
            self.cookie = response.headers['Set-Cookie'].split(';', 1)[0]

    def cleanup_runtime(self):
        self.release.set()
        for runtime in self.runtimes:
            active = runtime.snapshot().get('active_run')
            if active:
                try:
                    runtime.stop_run(active['session_id'], active['run_id'])
                except JobConflict:
                    pass  # worker 可以在快照与停止调用之间结束。
            self.assertTrue(runtime.wait_idle(5), '脚本执行器未在清理期限内结束')
        for service in reversed(self.services):
            service.stop()

    def request(self, path, body=None, *, authenticated=True, headers=None):
        values = {'Cookie':self.cookie} if authenticated else {}
        if body is not None:
            values.update({'Content-Type':'application/json', 'Origin':self.service.url.rstrip('/'),
                           'X-Pet-Request':'1'})
        for key, value in (headers or {}).items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        request = Request(self.service.url.rstrip('/') + path,
                          data=json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None,
                          headers=values)
        try:
            response = self.opener.open(request, timeout=4)
        except HTTPError as error:
            response = error
        with response:
            self.assertIn('application/json', response.headers.get('Content-Type', ''))
            return response.status, json.loads(response.read())

    def chat(self, message, *, session=None, **options):
        return self.request('/api/chat', {'session_id':session or self.session, 'message':message, **options})

    def start_run(self):
        status, reply = self.chat('原要求', command_id='first')  # 旧调用省略新增字段仍兼容。
        self.assertEqual(status, 202, reply)
        self.assertTrue(self.ready.wait(5))
        return reply['run_id']

    def queue(self, message='后续要求', *, session=None, **options):
        status, reply = self.chat(message, session=session, input_mode='queue', **options)
        self.assertEqual(status, 202, reply)
        return reply['run_id']

    def inputs(self, session=None):
        status, reply = self.request('/api/chat/inputs?' + urlencode({'session_id':session or self.session}))
        self.assertEqual(status, 200, reply)
        return reply['inputs']

    def stop_run(self, run_id):
        status, reply = self.request('/api/chat/stop', {'session_id':self.session, 'run_id':run_id})
        self.assertEqual(status, 202, reply)
        self.assertTrue(reply['accepted'])
        self.assertTrue(self.runtime.wait_idle(5))

    def test_busy_queue_query_returns_public_input_without_early_history(self):
        run_id = self.start_run()
        before = self.runtime.repository.messages(self.session)
        input_id = self.queue(command_id='queued')
        self.assertNotEqual(input_id, run_id)
        rows = self.inputs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], {'input_id':input_id, 'session_id':self.session, 'state':'queued',
            'mode':'queue', 'resolved_mode':'queue', 'message':'后续要求', 'error':'',
            'target_job_id':self.calls[0]['job_id']})
        self.assertEqual(self.runtime.repository.messages(self.session), before)
        status, snapshot = self.request('/api/state')
        self.assertEqual(status, 200)
        self.assertEqual(snapshot['run_id'], run_id)
        self.assertEqual(snapshot['queued_inputs'], rows)
        status, session = self.request('/api/sessions/' + self.session)
        self.assertEqual(status, 200)
        self.assertEqual(session['queued_inputs'], rows)
        self.release.set()
        self.assertTrue(self.runtime.wait_idle(5))
        self.assertEqual([call['message'] for call in self.calls], ['原要求', '后续要求'])
        self.assertEqual(self.inputs(), [])

    def test_default_auto_busy_input_is_accepted_without_real_model(self):
        run_id = self.start_run()
        status, reply = self.chat('稍后解释一下', expected_run_id=run_id, command_id='auto')
        self.assertEqual(status, 202, reply)
        self.assertNotEqual(reply['run_id'], run_id)
        deadline = time.monotonic() + 3
        rows = self.inputs()
        while rows[0]['state'] == 'pending' and time.monotonic() < deadline:
            time.sleep(.01)
            rows = self.inputs()
        self.assertEqual(rows[0]['input_id'], reply['run_id'])
        self.assertEqual(rows[0]['mode'], 'auto')
        self.assertEqual(rows[0]['resolved_mode'], 'queue')
        self.assertEqual(rows[0]['state'], 'queued')
        self.assertEqual(len(self.calls), 1)

    def test_cancel_queued_input_prevents_execution_and_duplicate_cancel_is_rejected(self):
        self.start_run()
        input_id = self.queue()
        status, reply = self.request('/api/chat/inputs/cancel', {'session_id':self.session, 'input_id':input_id})
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply, {'cancelled':True, 'input_id':input_id})
        self.assertEqual(self.inputs(), [])
        status, reply = self.request('/api/chat/inputs/cancel', {'session_id':self.session, 'input_id':input_id})
        self.assertEqual(status, 400, reply)
        self.assertIn('error', reply)
        self.release.set()
        self.assertTrue(self.runtime.wait_idle(5))
        self.assertEqual(len(self.calls), 1)

    def test_cross_session_query_is_scoped_and_cancel_is_rejected(self):
        self.start_run()
        input_id = self.queue()
        status, reply = self.request('/api/sessions', {'title':'另一个隔离会话'})
        self.assertEqual(status, 201, reply)
        other = reply['session']['session_id']
        self.assertEqual(self.inputs(other), [])
        status, reply = self.request('/api/chat/inputs/cancel', {'session_id':other, 'input_id':input_id})
        self.assertEqual(status, 400, reply)
        self.assertIn('不属于', reply['error'])
        self.assertEqual(self.inputs()[0]['input_id'], input_id)

    def test_user_stop_requires_explicit_resume_and_returns_reserved_input_run_id(self):
        run_id = self.start_run()
        input_id = self.queue()
        status, reply = self.request('/api/chat/inputs/resume', {'session_id':self.session})
        self.assertEqual(status, 400, reply)
        self.assertEqual(len(self.calls), 1)
        self.stop_run(run_id)
        self.assertEqual(self.inputs()[0]['state'], 'held')
        self.assertEqual(len(self.calls), 1)
        self.service.stop()
        self.open_service()  # 同一临时SQLite重开，不能自动执行held。
        self.assertEqual(self.inputs()[0]['state'], 'held')
        self.assertEqual(len(self.calls), 1)
        status, reply = self.request('/api/chat/inputs/resume', {'session_id':self.session})
        self.assertEqual(status, 202, reply)
        self.assertEqual(reply['run_id'], input_id)
        self.assertTrue(self.runtime.wait_idle(5))
        self.assertEqual([call['message'] for call in self.calls], ['原要求', '后续要求'])

    def test_stale_expected_run_id_rejects_all_modes_without_mutating_current_work(self):
        run_id = self.start_run()
        before = self.runtime.repository.messages(self.session)
        for mode in ('auto', 'queue', 'steer'):
            with self.subTest(mode=mode):
                status, reply = self.chat('过期调整', input_mode=mode, expected_run_id='stale', command_id='stale-' + mode)
                self.assertEqual(status, 400, reply)
                self.assertIn('目标', reply['error'])
                self.assertEqual(self.runtime.snapshot()['run_id'], run_id)
                self.assertFalse(self.runtime._run_control.stopped.is_set())
        self.assertEqual(self.inputs(), [])
        self.assertEqual(self.runtime.repository.messages(self.session), before)

    def test_explicit_steer_accepts_active_run_id_then_continues_same_job(self):
        run_id = self.start_run()
        status, reply = self.chat('不要保存，只解释', input_mode='steer', expected_run_id=run_id, command_id='steer')
        self.assertEqual(status, 202, reply)
        self.assertEqual(reply['run_id'], run_id)
        self.assertTrue(self.runtime.wait_idle(5))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0]['job_id'], self.calls[1]['job_id'])
        self.assertEqual(self.calls[1]['action'], 'steer')
        self.assertEqual(self.calls[1]['message'], '不要保存，只解释')

    def test_mode_and_identifier_types_are_validated_before_start(self):
        for value in ('unknown', '', None, 1, True, ['queue']):
            with self.subTest(input_mode=value):
                status, reply = self.chat('不能执行', input_mode=value)
                self.assertEqual(status, 400, reply)
                self.assertIn('error', reply)
        for value in (1, True, ['run']):
            with self.subTest(expected_run_id=value):
                status, reply = self.chat('不能执行', expected_run_id=value)
                self.assertEqual(status, 400, reply)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.runtime.jobs.list(self.session), [])

    def test_exact_resume_rejects_new_attachments_and_images_without_writing_history(self):
        run_id = self.start_run()
        self.stop_run(run_id)
        job = self.runtime.jobs.list(self.session)[0]
        before = self.runtime.repository.messages(self.session)
        attachment = {'name':'新资料.txt', 'content_base64':base64.b64encode('资料内容'.encode()).decode()}
        for media in ({'attachments':[attachment]}, {'image':{'content_base64':'fixture-not-decoded'}}):
            with self.subTest(media=next(iter(media))):
                status, reply = self.chat('继续原任务', task_action='resume', job_id=job['job_id'],
                    expected_revision=job['revision'], **media)
                self.assertEqual(status, 400, reply)
                self.assertIn('原样恢复不接收新附件', reply['error'])
                self.assertFalse(self.runtime.busy)
        self.assertEqual(self.runtime.repository.messages(self.session), before)
        self.assertEqual(len(self.calls), 1)

    def test_blocked_dispatch_remains_visible_after_reload_and_needs_cancel(self):
        run_id = self.start_run()
        input_id = self.queue('恢复一个不存在的任务', task_action='resume', job_id='missing-job', expected_revision=1)
        self.stop_run(run_id)
        status, reply = self.request('/api/chat/inputs/resume', {'session_id':self.session})
        self.assertEqual(status, 202, reply)
        self.assertIsNone(reply['run_id'])
        self.assertEqual(self.inputs()[0]['state'], 'blocked')
        self.service.stop()
        self.open_service()
        rows = self.inputs()
        self.assertEqual(rows[0]['input_id'], input_id)
        self.assertEqual(rows[0]['state'], 'blocked')
        self.assertTrue(rows[0]['error'])
        status, reply = self.request('/api/chat/inputs/resume', {'session_id':self.session})
        self.assertEqual(status, 202, reply)
        self.assertIsNone(reply['run_id'])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.inputs()[0]['state'], 'blocked')
        status, reply = self.request('/api/chat/inputs/cancel', {'session_id':self.session, 'input_id':input_id})
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.inputs(), [])

    def test_queue_endpoints_keep_cookie_origin_and_request_marker_checks(self):
        path = '/api/chat/inputs?' + urlencode({'session_id':self.session})
        self.assertEqual(self.request(path, authenticated=False)[0], 403)
        for route, body in (('/api/chat/inputs/resume', {'session_id':self.session}),
                            ('/api/chat/inputs/cancel', {'session_id':self.session, 'input_id':'unknown'})):
            for headers in ({'Cookie':None}, {'Origin':'https://example.invalid'}, {'X-Pet-Request':None}):
                with self.subTest(route=route, headers=headers):
                    status, reply = self.request(route, body, headers=headers)
                    self.assertEqual(status, 403, reply)
        self.assertEqual(self.calls, [])

    def test_missing_sessions_and_missing_required_queue_fields_are_rejected(self):
        status, reply = self.request('/api/chat/inputs?session_id=missing')
        self.assertEqual(status, 404, reply)
        for route, body in (('/api/chat/inputs/resume', {}),
                            ('/api/chat/inputs/cancel', {'session_id':self.session}),
                            ('/api/chat/inputs/cancel', {'session_id':1, 'input_id':'unknown'})):
            with self.subTest(route=route, body=body):
                status, reply = self.request(route, body)
                self.assertEqual(status, 400, reply)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
