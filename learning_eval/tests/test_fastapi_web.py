"""Offline transport contracts: real loopback HTTP, temporary SQLite, no model."""

import asyncio
from http.cookies import SimpleCookie
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from fastapi import FastAPI
from fastapi.routing import APIRoute

from app_runtime import AppRuntime
from session_repository import SessionRepository
from settings_store import SettingsStore
from web_server import WebService


class FastAPIWebTests(unittest.TestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(dir=reports)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # Configuration helpers may be called by runtime code. Never load the
        # developer's real .env, even if a new runtime path starts using them.
        for name in ('pet_config.load_dotenv', 'execution_engine.load_dotenv',
                     'session_repository.load_dotenv'):
            loader = patch(name, return_value=False)
            loader.start()
            self.addCleanup(loader.stop)
        harness_root = patch('companion_harness.service.harness_root', return_value=self.root / 'harness')
        harness_root.start()
        self.addCleanup(harness_root.stop)
        self.ready, self.release = Event(), Event()
        self.block = False
        self.calls = []
        self.usage = {'input_tokens': 4, 'output_tokens': 3, 'total_tokens': 7,
                      'calls': 1, 'complete': True}
        self.stage = {'stage_id': 'fixture-stage', 'title': '离线讲解',
                      'kind': 'explanation', 'status': 'delivered'}

        def runner(message, emit, **kwargs):
            self.calls.append(message)
            emit('chunk', {'text': '第一段已经到达。'})
            emit('stage', self.stage)
            emit('usage', self.usage)
            emit('trace', {'event': 'model_started', 'agent': 'supervisor', 'step': 1})
            self.ready.set()
            if self.block and not self.release.wait(10):
                raise TimeoutError('The test did not release its scripted runner')
            emit('chunk', {'text': '处理完成。'})
            return {'answer': '第一段已经到达。处理完成。', 'status': 'completed',
                    'usage': self.usage, 'stages': [self.stage]}

        self.runtime = AppRuntime(
            SessionRepository(self.root / 'sessions.sqlite', 'fixture'),
            runner=runner,
            settings=SettingsStore(self.root),
        )
        self.runtime.harness.root = self.root / 'harness'
        self.session = self.runtime.active_session_id
        assets = self.root / 'web'
        assets.mkdir()
        (assets / 'index.html').write_text('<!doctype html><title>Offline fixture</title>', encoding='utf-8')
        (assets / 'app.js').write_text('window.offlineFixture = true;', encoding='utf-8')
        (self.root / 'outside.txt').write_text('private fixture sentinel', encoding='utf-8')
        self.service = WebService(self.runtime, assets_dir=assets, port=0)
        self.opener = build_opener(ProxyHandler({}))
        self.cookie = ''
        self.started = False
        self.streams = []
        self.stopped = False
        self.addCleanup(self._cleanup)

    def _stop_service(self):
        if self.stopped:
            return
        self.stopped = True
        complete, errors = Event(), []

        def stop():
            try:
                self.service.stop()
            except BaseException as error:
                errors.append(error)
            finally:
                complete.set()

        Thread(target=stop, daemon=True).start()
        self.assertTrue(complete.wait(5), 'WebService.stop did not finish within five seconds')
        if errors:
            raise errors[0]

    def _cleanup(self):
        self.release.set()
        if self.runtime.busy:
            active = self.runtime.snapshot()['active_run']
            self.runtime.stop_run(active['session_id'], active['run_id'])
        self.runtime.wait_idle(3)
        for stream in self.streams:
            stream.close()
        self._stop_service()

    def start(self):
        if not self.started:
            self.assertEqual(self.service.start(), self.service.url)
            self.started = True
            request = Request(self.service.url)
            with self.opener.open(request, timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.cookie = response.headers['Set-Cookie'].split(';', 1)[0]

    def request(self, path, data=None, *, method=None, headers=None, raw=None, authenticated=True):
        self.start()
        values = {'Cookie': self.cookie} if authenticated else {}
        if data is not None or raw is not None:
            values.update({'Content-Type': 'application/json',
                           'Origin': self.service.url.rstrip('/'), 'X-Pet-Request': '1'})
        for name, value in (headers or {}).items():
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
        payload = raw if raw is not None else (
            json.dumps(data, ensure_ascii=False).encode('utf-8') if data is not None else None)
        request = Request(self.service.url.rstrip('/') + path, data=payload,
                          headers=values, method=method)
        try:
            response = self.opener.open(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, response.headers, response.read()

    def json_request(self, path, data=None, **kwargs):
        status, headers, body = self.request(path, data, **kwargs)
        self.assertIn('application/json', headers.get('Content-Type', ''))
        return status, json.loads(body)

    def stream(self, *, after=0, last_event_id=None, allow_error=False):
        self.start()
        headers = {'Cookie': self.cookie}
        if last_event_id is not None:
            headers['Last-Event-ID'] = str(last_event_id)
        request = Request(self.service.url + 'api/events?' + urlencode({'after': after}), headers=headers)
        try:
            response = self.opener.open(request, timeout=3)
        except HTTPError as error:
            if not allow_error:
                raise
            response = error
        if response.status == 200:
            self.assertIn('text/event-stream', response.headers.get('Content-Type', ''))
            self.streams.append(response)
        return response

    def next_event(self, response, *, event_type=None, timeout=4):
        deadline = time.monotonic() + timeout
        frame = {}
        while time.monotonic() < deadline:
            line = response.readline()
            self.assertTrue(line, 'SSE connection closed before the expected event')
            text = line.decode('utf-8').rstrip('\r\n')
            if not text:
                if 'data' in frame:
                    result = json.loads(frame['data'])
                    self.assertEqual(int(frame['id']), result['id'])
                    self.assertEqual(frame['event'], result['type'])
                    if event_type is None or result['type'] == event_type:
                        return result
                frame = {}
            elif not text.startswith(':') and ':' in text:
                key, value = text.split(':', 1)
                frame[key] = value.lstrip()
        self.fail('Timed out waiting for SSE event ' + str(event_type))

    def test_exposes_fastapi_application(self):
        self.assertIsInstance(
            getattr(self.service, 'app', None), FastAPI,
            'WebService must expose its real FastAPI application as .app',
        )

    def test_openapi_describes_named_chat_and_event_routes(self):
        app = getattr(self.service, 'app', None)
        self.assertIsInstance(app, FastAPI)
        routes = {route.path: route for route in app.routes if isinstance(route, APIRoute)}
        for path in ('/api/chat', '/api/events'):
            self.assertIn(path, routes, 'The public API must use explicit FastAPI routes')
            self.assertTrue(routes[path].name)
        document = app.openapi()
        self.assertIn('/api/events', document['paths'])
        request_body = document['paths']['/api/chat']['post']['requestBody']
        self.assertIn('#/components/schemas/ChatRequest', json.dumps(request_body))
        self.assertIn('ChatRequest', document['components']['schemas'])

    def test_service_lifecycle_urls_and_cookie_security_headers(self):
        self.start()
        self.assertGreater(self.service.port, 0)
        self.assertEqual(self.service.url, f'http://127.0.0.1:{self.service.port}/')
        self.assertEqual(self.service.start(), self.service.url)
        self.assertEqual(self.service.chat_url(self.session, settings=True),
                         self.service.url + '?' + urlencode({'session': self.session}) + '#settings')
        with self.assertRaises(KeyError):
            self.service.chat_url('missing-session')
        status, headers, body = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'Offline fixture', body)
        cookie = SimpleCookie(headers['Set-Cookie'])['pet_session']
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'].lower(), 'strict')
        self.assertEqual(cookie['path'], '/')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(headers['Referrer-Policy'], 'no-referrer')
        self.assertEqual(headers['Cross-Origin-Resource-Policy'], 'same-origin')
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertIn("connect-src 'self'", headers['Content-Security-Policy'])
        self._stop_service()
        self.service.stop()  # Existing desktop shutdown callbacks may call twice.
        with self.assertRaises((URLError, OSError)):
            self.opener.open(self.service.url, timeout=1)

    def test_authentication_host_origin_and_request_marker(self):
        body = {'session_id': self.session, 'message': 'do not run'}
        for path in ('/api/state', '/api/events', '/character/avatar'):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, authenticated=False)[0], 403)
        for headers in ({'Host': 'evil.invalid'}, {'Origin': 'https://evil.invalid'},
                        {'Sec-Fetch-Site': 'cross-site'}, {'Cookie': 'pet_session=wrong'},
                        {'Cookie': None}, {'X-Pet-Request': None}, {'X-Pet-Request': '0'}):
            with self.subTest(headers=headers):
                status, result = self.json_request('/api/chat', body, headers=headers)
                self.assertEqual(status, 403)
                self.assertIsInstance(result.get('error'), str)
        self.assertEqual(self.request('/api/chat', method='OPTIONS')[0], 403)
        status, result = self.json_request('/api/catalog',
            headers={'Host': f'localhost:{self.service.port}'})
        self.assertEqual(status, 200)
        self.assertIn('sessions', result)
        self.assertEqual(self.calls, [])

    def test_malformed_and_oversized_json_keep_400_and_413(self):
        cases = [(b'{', None), (b'[]', None), (b'null', None),
                 (b'\xff', None), (b'{}', {'Content-Type': 'text/plain'}),
                 (b'{}', {'Transfer-Encoding': 'chunked'})]
        for raw, headers in cases:
            with self.subTest(raw=raw, headers=headers):
                status, result = self.json_request('/api/chat', raw=raw, headers=headers)
                self.assertEqual(status, 400)
                self.assertIsInstance(result.get('error'), str)
        for body in ({}, {'session_id': self.session, 'message': ''},
                     {'session_id': self.session, 'message': 'x', 'task_action': 'invalid'}):
            with self.subTest(kind=str(body)[:100]):
                self.assertEqual(self.json_request('/api/chat', body)[0], 400)
        from web_api.schemas import ChatRequest
        long_material = 'x' * 20000 + 'MATERIAL-END'
        self.assertEqual(ChatRequest(session_id=self.session, message=long_material).message, long_material)
        huge = {'session_id': self.session, 'message': 'x', 'padding': 'x' * self.service.MAX_JSON_BYTES}
        self.assertEqual(self.json_request('/api/chat', huge)[0], 413)
        self.assertEqual(self.json_request('/api/sessions', {'title': 'x' * self.service.MAX_JSON_BYTES})[0], 413)
        self.assertEqual(self.json_request('/api/chat', {'session_id': 'missing', 'message': 'x'})[0], 404)
        self.assertEqual(self.json_request('/api/not-an-endpoint', {})[0], 404)
        self.assertEqual(self.calls, [])

    def test_static_whitelist_and_encoded_traversal(self):
        status, headers, body = self.request('/app.js')
        self.assertEqual(status, 200)
        self.assertIn('javascript', headers['Content-Type'])
        self.assertIn(b'offlineFixture', body)
        for path in ('/outside.txt', '/../outside.txt', '/%2e%2e/outside.txt',
                     '/%2e%2e%2foutside.txt', '/vendor/%2e%2e/%2e%2e/outside.txt',
                     '/not-whitelisted.js', '/web_server.py'):
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertNotIn(b'private fixture sentinel', body)
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')

    def test_session_project_operations_persist_in_temporary_sqlite(self):
        status, catalog = self.json_request('/api/projects', {'name': '离线项目'})
        self.assertEqual(status, 201)
        project = next(row for row in catalog['projects'] if row['name'] == '离线项目')
        project_id = project['project_id']
        self.assertNotIn('user_id', project)
        self.assertNotIn('storage_key', project)
        status, result = self.json_request('/api/sessions', {'title': '离线会话', 'project_id': project_id})
        self.assertEqual(status, 201)
        session = result['session']['session_id']
        self.assertEqual(result['session']['project_id'], project_id)
        self.assertEqual(self.json_request('/api/sessions/' + session,
            {'title': '改名', 'active': True}, method='PATCH')[0], 200)
        status, result = self.json_request('/api/sessions/' + session)
        self.assertEqual(status, 200)
        self.assertEqual(result['session']['title'], '改名')
        self.assertEqual(self.json_request('/api/projects/' + project_id,
            {'name': '新项目名'}, method='PATCH')[0], 200)
        reopened = SessionRepository(self.root / 'sessions.sqlite', 'fixture')
        self.assertEqual(reopened.get(session)['title'], '改名')
        self.assertEqual(reopened.get_project(project_id)['name'], '新项目名')
        self.assertEqual(reopened.last_selected()['session_id'], session)
        status, archived = self.json_request('/api/sessions/' + session, {'archived': True}, method='PATCH')
        self.assertEqual(status, 200)
        self.assertTrue(archived['session']['archived'])
        self.assertEqual(self.json_request('/api/sessions/' + session, {'archived': False}, method='PATCH')[0], 200)
        self.assertEqual(self.json_request('/api/sessions/' + session, {'project_id': None}, method='PATCH')[0], 200)
        self.assertIsNone(reopened.get(session)['project_id'])
        self.assertEqual(self.json_request('/api/sessions/' + session, {'project_id': project_id}, method='PATCH')[0], 200)
        self.assertEqual(self.json_request('/api/projects/' + project_id, {}, method='DELETE')[0], 200)
        self.assertIsNone(reopened.get(session)['project_id'])
        self.assertEqual(reopened.get(session)['title'], '改名')
        self.assertEqual(self.json_request('/api/sessions/missing')[0], 404)

    def test_long_partial_answer_survives_refresh_checkpoint_and_interruption(self):
        from hashlib import sha256
        from execution_engine import interrupted_answer
        parts = ['起点🧭 e\u0301\r\n', ('观测记录甲乙丙丁。\n' * 16000), ('继续观测。\n' * 24000), '终点🌱']
        original = ''.join(parts)
        self.assertGreater(len(original), 256000)

        def runner(message, emit, **kwargs):
            for part in parts:
                emit('chunk', {'text':part})
            self.ready.set()
            if not self.release.wait(15):
                raise AssertionError('未观察到活动任务')
            raise TimeoutError('模拟输出流中断')

        self.runtime.runner = runner
        status, _ = self.json_request('/api/chat', {'session_id':self.session,'message':'输出观测记录'})
        self.assertEqual(status,202)
        self.assertTrue(self.ready.wait(5))
        try:
            status, state = self.json_request('/api/state')
            self.assertEqual(status,200)
            active = state['active_run']
            refreshed = active['partial_answer']
            checkpoint = self.runtime.jobs.load(active['job_id'], 'partial_answer', '')
        finally:
            self.release.set()
            self.assertTrue(self.runtime.wait_idle(10))

        saved = [row['text'] for row in SessionRepository(self.root/'sessions.sqlite', 'fixture').messages(self.session)
                 if row['role'] == '缪尔赛思']
        self.assertEqual(len(saved),1)
        for channel, actual, expected in [('刷新',refreshed,original), ('检查点',checkpoint,original),
                                          ('中断后的会话',saved[0],interrupted_answer(original))]:
            with self.subTest(channel=channel):
                self.assertEqual(len(actual),len(expected))
                self.assertEqual(sha256(actual.encode()).digest(),sha256(expected.encode()).digest())

    def test_chat_busy_duplicate_command_and_delivery_restore(self):
        self.block = True
        body = {'session_id': self.session, 'message': '离线问题', 'command_id': 'transport-command'}
        status, submitted = self.json_request('/api/chat', body)
        self.assertEqual(status, 202)
        self.assertTrue(self.ready.wait(3))
        status, duplicate = self.json_request('/api/chat', body)
        self.assertEqual(status, 202)
        self.assertEqual(duplicate['run_id'], submitted['run_id'])
        status, result = self.json_request('/api/chat', {**body, 'command_id': 'another-command'})
        self.assertEqual(status, 202)
        self.assertNotEqual(result['run_id'], submitted['run_id'])
        status, queued = self.json_request('/api/chat/inputs?' + urlencode({'session_id': self.session}))
        self.assertEqual(status, 200)
        self.assertEqual([row['input_id'] for row in queued['inputs']], [result['run_id']])
        self.assertEqual(queued['inputs'][0]['message'], body['message'])
        status, cancelled = self.json_request('/api/chat/inputs/cancel',
            {'session_id': self.session, 'input_id': result['run_id']})
        self.assertEqual(status, 200)
        self.assertTrue(cancelled['cancelled'])
        status, state = self.json_request('/api/state')
        self.assertEqual(status, 200)
        self.assertTrue(state['busy'])
        self.assertEqual(state['active_run']['partial_answer'], '第一段已经到达。')
        self.release.set()
        self.assertTrue(self.runtime.wait_idle(4))
        self.assertEqual(self.json_request('/api/chat', body), (202, submitted))
        self.assertEqual(self.calls, ['离线问题'])
        messages = SessionRepository(self.root / 'sessions.sqlite', 'fixture').messages(self.session)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[-1]['text'], '第一段已经到达。处理完成。')
        self.assertEqual(messages[-1]['usage'], self.usage)
        self.assertEqual(messages[-1]['stages'], [self.stage])

    def test_sse_delivers_partial_before_runner_finishes_then_replays(self):
        self.block = True
        stream = self.stream()
        status, submitted = self.json_request('/api/chat', {'session_id': self.session, 'message': '流式问题'})
        self.assertEqual(status, 202)
        first = self.next_event(stream, event_type='chunk')
        self.assertEqual(first['data']['text'], '第一段已经到达。')
        self.assertEqual(first['run_id'], submitted['run_id'])
        self.assertTrue(self.runtime.busy, 'A buffered whole-response SSE implementation would hide this chunk')
        self.assertFalse(self.release.is_set())
        self.assertEqual(self.next_event(stream, event_type='stage')['data'], self.stage)
        self.assertEqual(self.next_event(stream, event_type='usage')['data'], self.usage)
        trace = self.next_event(stream, event_type='trace')
        self.assertEqual(trace['data']['event'], 'model_started')
        stream.close()
        reconnected = self.stream(after=0, last_event_id=trace['id'])
        self.release.set()
        chunk = self.next_event(reconnected, event_type='chunk')
        self.assertGreater(chunk['id'], trace['id'])
        self.assertEqual(chunk['data']['text'], '处理完成。')
        done = self.next_event(reconnected, event_type='done')
        self.assertEqual(done['data']['status'], 'completed')
        self.assertTrue(self.runtime.wait_idle(3))
        status, restored = self.json_request('/api/sessions/' + self.session)
        self.assertEqual(status, 200)
        self.assertEqual(restored['messages'][-1]['usage'], self.usage)
        self.assertEqual(restored['messages'][-1]['stages'], [self.stage])
        self.assertTrue(restored['trace'])

    def test_sse_expired_and_future_cursors_reset_to_snapshot(self):
        for index in range(self.runtime.MAX_EVENTS + 2):
            self.runtime._publish('task', {'text': str(index)}, self.session)
        for after in (0, self.runtime._cursor + 100):
            with self.subTest(after=after):
                stream = self.stream(after=after)
                event = self.next_event(stream)
                self.assertEqual(event['type'], 'reset')
                self.assertEqual(event['data']['event_cursor'], self.runtime._cursor)
                stream.close()

    def test_sse_disconnect_releases_capacity_and_stop_finishes(self):
        connections = [self.stream() for _ in range(8)]
        with self.stream(allow_error=True) as rejected:
            self.assertEqual(rejected.status, 429)
            self.assertIn('error', json.loads(rejected.read()))
        connections.pop().close()
        deadline = time.monotonic() + 4
        accepted = None
        while time.monotonic() < deadline:
            candidate = self.stream(allow_error=True)
            if candidate.status == 200:
                accepted = candidate
                break
            candidate.close()
            time.sleep(.05)
        self.assertIsNotNone(accepted, 'A disconnected EventSource must release its stream slot')
        start = time.monotonic()
        self._stop_service()
        self.assertLess(time.monotonic() - start, 4, 'Open EventSources must not hold shutdown indefinitely')
        # A queued keepalive/retry frame may precede EOF; read() verifies closure.
        self.assertLess(len(accepted.read()), 4096)

    def test_cancel_endpoint_stops_scripted_runtime(self):
        def cancellable(message, emit, run_control, **kwargs):
            async def work():
                self.ready.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return {'answer': '本轮已停止。', 'status': 'cancelled', 'stop_reason': 'cancelled'}
            return asyncio.run(run_control.run(work()))

        self.runtime.runner = cancellable
        status, run = self.json_request('/api/chat', {'session_id': self.session, 'message': '等待取消'})
        self.assertEqual(status, 202)
        self.assertTrue(self.ready.wait(3))
        status, result = self.json_request('/api/chat/stop', {'session_id': self.session, 'run_id': run['run_id']})
        self.assertEqual(status, 202)
        self.assertTrue(result['accepted'])
        self.assertTrue(self.runtime.wait_idle(4))
        self.assertEqual(self.runtime.jobs.list(self.session)[0]['status'], 'cancelled')


if __name__ == '__main__':
    unittest.main()
