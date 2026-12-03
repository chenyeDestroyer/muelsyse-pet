"""会话控制极端回归：真实 SQLite/文件、确定性竞态、脚本模型，无远端调用。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent_core.durable import CURRENT_JOB, DurableContext
from agent_core.run_control import RunControl
from app_runtime import AppRuntime
from companion_harness.input_store import InputStore
from companion_harness.jobs import JobConflict, JobStore
from companion_harness.workspace import ProjectWorkspace
from session_repository import SessionRepository
from settings_store import SettingsStore


def input_body(message, command):
    return dict(message=message, image=None, attachments=None, task_action='auto',
                job_id=None, expected_revision=None, command_id=command)


class ScriptModel:
    """只返回事先给定的控制工具调用；可停在模型响应之前。"""

    def __init__(self, response, *, blocked=False):
        self.response = response
        self.called, self.release = Event(), Event()
        self.tools, self.messages, self.config = None, None, None
        if not blocked:
            self.release.set()

    def bind_tools(self, tools):
        self.tools = tools
        return self

    async def ainvoke(self, messages, config=None):
        self.messages, self.config = messages, config
        self.called.set()
        while not self.release.is_set():
            await asyncio.sleep(.005)
        return self.response


def control_response(mode='queue', *, calls=None, invalid=None):
    return SimpleNamespace(tool_calls=(calls if calls is not None else [
        {'name': 'resolve_live_input', 'args': {'mode': mode}, 'id': 'route'}]),
        invalid_tool_calls=invalid or [])


class ScriptRouter:
    def __init__(self, mode):
        self.mode = mode
        self.called, self.release = Event(), Event()

    async def __call__(self, item):
        self.called.set()
        while not self.release.is_set():
            await asyncio.sleep(.005)
        return self.mode


class GateRunner:
    """第一轮持续经过真实边界；其余轮直接完成，以便断言实际调度顺序。"""

    def __init__(self, *, model=None, router=None):
        self.model, self.router = model, router
        self.ready, self.release, self.routed = Event(), Event(), Event()
        self.calls = []

    def __call__(self, message, run_control, **kwargs):
        durable = CURRENT_JOB.get()
        self.calls.append(dict(message=message, job_id=durable.job_id,
                               action=durable.action, run_id=durable.claim.run_id))

        async def work():
            if len(self.calls) == 1:
                run_control.input_model = self.model
                run_control.input_router = self.router
                self.ready.set()
                while not self.release.is_set():
                    has_input = bool(run_control.input_source())
                    try:
                        await run_control.boundary()
                    finally:
                        if has_input:
                            self.routed.set()
                    await asyncio.sleep(.005)
            return {'answer': '完成：' + message, 'status': 'completed'}

        try:
            return asyncio.run(run_control.run(work()))
        except asyncio.CancelledError:
            return {'answer': '已安全停止', 'status': 'cancelled', 'stop_reason': 'cancelled'}


class TemporaryData(unittest.TestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(prefix='session-extreme-', dir=reports)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


class InputStoreExtremeTests(TemporaryData):
    def setUp(self):
        super().setUp()
        self.jobs = JobStore(self.root / 'jobs.sqlite', 'u')
        self.inputs = InputStore(self.jobs)

    def test_sqlite_reopen_preserves_body_identity_and_resolved_mode(self):
        body = input_body('中文、换行\n附件', 'persistent')
        body['attachments'] = [{'name': '资料.txt', 'content_base64': 'YQ=='}]
        item, created = self.inputs.enqueue('s', body, 'auto', 'run', 'job')
        self.assertTrue(created)
        self.assertTrue(self.inputs.transition(item['input_id'], 'queued', allowed=('pending',), resolved_mode='queue'))
        reopened = InputStore(JobStore(self.jobs.path, 'u'))
        restored = reopened.get(item['input_id'])
        self.assertEqual(restored['body'], body)
        self.assertEqual((restored['target_run_id'], restored['target_job_id'], restored['resolved_mode']),
                         ('run', 'job', 'queue'))
        duplicate, created = reopened.enqueue('s', body, 'auto', 'different-run', 'different-job')
        self.assertFalse(created)
        self.assertEqual(duplicate['input_id'], item['input_id'])
        self.assertEqual(duplicate['target_run_id'], 'run')

    def test_concurrent_duplicate_command_has_one_durable_row(self):
        stores = [self.inputs, InputStore(JobStore(self.jobs.path, 'u'))]
        barrier = Barrier(16)

        def enqueue(index):
            barrier.wait(10)
            return stores[index % 2].enqueue('s', input_body('同一请求', 'same'), 'queue')

        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(enqueue, range(16)))
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len({row['input_id'] for row, _ in results}), 1)
        self.assertEqual(len(InputStore(JobStore(self.jobs.path, 'u')).list('s')), 1)

    def test_concurrent_distinct_commands_cannot_overfill_limit(self):
        def enqueue(index):
            try:
                return self.inputs.enqueue('s', input_body(str(index), 'c-' + str(index)), 'queue')[0]['input_id']
            except JobConflict:
                return None

        with ThreadPoolExecutor(max_workers=12) as pool:
            accepted = list(pool.map(enqueue, range(48)))
        self.assertEqual(len({item for item in accepted if item}), 32)
        self.assertEqual(len(self.inputs.list()), 32)

    def test_limit_counts_all_open_states_across_sessions_and_frees_cancelled_slot(self):
        states = InputStore.OPEN
        rows = []
        for index in range(32):
            row, _ = self.inputs.enqueue('s-' + str(index % 3), input_body(str(index), str(index)), 'queue')
            self.inputs.transition(row['input_id'], states[index % len(states)], allowed=('queued',))
            rows.append(row)
        with self.assertRaises(JobConflict):
            self.inputs.enqueue('new-session', input_body('溢出', 'overflow'), 'queue')
        self.inputs.transition(rows[0]['input_id'], 'cancelled', allowed=states)
        self.inputs.enqueue('new-session', input_body('腾出一格', 'replacement'), 'queue')
        self.assertEqual(len(self.inputs.list()), 32)

    def test_fifo_uses_sqlite_row_order_when_timestamps_tie(self):
        with patch('companion_harness.input_store.time.time', return_value=1000):
            rows = [self.inputs.enqueue('s', input_body(str(i), str(i)), 'queue')[0] for i in range(12)]
        self.inputs.transition(rows[3]['input_id'], 'cancelled', allowed=('queued',))
        reopened = InputStore(JobStore(self.jobs.path, 'u'))
        self.assertEqual([row['body']['message'] for row in reopened.list('s')],
                         [str(i) for i in range(12) if i != 3])

    def test_command_cannot_change_session_body_or_mode(self):
        body = input_body('原正文', 'same')
        original, _ = self.inputs.enqueue('s', body, 'queue')
        for session, changed, mode in [('other', body, 'queue'),
                                       ('s', {**body, 'message': '改正文'}, 'queue'),
                                       ('s', body, 'auto')]:
            with self.subTest(session=session, mode=mode, message=changed['message']):
                with self.assertRaises(JobConflict):
                    self.inputs.enqueue(session, changed, mode)
        self.assertEqual(self.inputs.get(original['input_id'])['body'], body)
        self.assertEqual(len(self.inputs.list()), 1)

    def test_cross_user_get_transition_command_and_capacity_are_isolated(self):
        other = InputStore(JobStore(self.jobs.path, 'other'))
        original, _ = self.inputs.enqueue('same-session', input_body('甲', 'same'), 'queue')
        foreign, _ = other.enqueue('same-session', input_body('乙', 'same'), 'queue')
        self.assertIsNone(other.get(original['input_id']))
        self.assertFalse(other.transition(original['input_id'], 'cancelled', allowed=('queued',)))
        self.assertEqual([row['input_id'] for row in other.list()], [foreign['input_id']])
        for i in range(31):
            self.inputs.enqueue('s', input_body(str(i), 'full-' + str(i)), 'queue')
        other.enqueue('s', input_body('不共享容量', 'independent'), 'queue')
        self.assertEqual(len(other.list()), 2)

    def test_recovery_holds_uncertain_states_without_touching_other_user_or_terminals(self):
        rows = {}
        for state in (*InputStore.OPEN, 'done', 'cancelled', 'blocked'):
            row, _ = self.inputs.enqueue('s', input_body(state, state), 'queue')
            self.inputs.transition(row['input_id'], state, allowed=('queued',))
            rows[state] = row['input_id']
        other = InputStore(JobStore(self.jobs.path, 'other'))
        foreign, _ = other.enqueue('s', input_body('别的用户', 'foreign'), 'auto')
        reopened = InputStore(JobStore(self.jobs.path, 'u'))
        reopened.recover()
        for previous, identifier in rows.items():
            with self.subTest(previous=previous):
                recovered = reopened.get(identifier)
                expected = 'held' if previous in ('pending', 'queued', 'steer', 'dispatching', 'running') else previous
                self.assertEqual(recovered['state'], expected)
                if expected != previous:
                    self.assertEqual(recovered['error'], 'process_restarted')
        self.assertEqual(other.get(foreign['input_id'])['state'], 'pending')


class RuntimeExtremeTests(TemporaryData):
    def setUp(self):
        super().setUp()
        self.runtimes, self.gates = [], []
        self.runner = GateRunner()
        self.runtime = self.make_runtime(self.runner)
        self.session = self.runtime.active_session_id
        self.addCleanup(self.cleanup_runtimes)

    def make_runtime(self, runner, *, user='u', folder=None):
        folder = folder or self.root
        runtime = AppRuntime(SessionRepository(folder / 'sessions.sqlite', user),
                             runner=runner, settings=SettingsStore(folder))
        self.runtimes.append(runtime)
        if isinstance(runner, GateRunner) and runner not in self.gates:
            self.gates.append(runner)
        return runtime

    def cleanup_runtimes(self):
        for runner in self.gates:
            runner.release.set()
            for script in (runner.model, runner.router):
                if script:
                    script.release.set()
        for runtime in reversed(self.runtimes):
            with runtime._lock:
                active = runtime._active_run
                if active:
                    runtime.stop_run(active['session_id'], active['run_id'])
            runtime.wait_idle(10)

    def start(self, runtime=None, runner=None):
        runtime, runner = runtime or self.runtime, runner or self.runner
        run = runtime.submit(runtime.active_session_id, '原任务', command_id='initial')
        self.assertTrue(runner.ready.wait(5), '第一轮执行未到达边界')
        return run

    def test_concurrent_duplicate_runtime_commands_execute_once_even_after_completion(self):
        self.start()
        barrier = Barrier(12)

        def submit(_):
            barrier.wait(10)
            return self.runtime.submit(self.session, '只执行一次', input_mode='queue', command_id='repeat')

        with ThreadPoolExecutor(max_workers=12) as pool:
            identifiers = list(pool.map(submit, range(12)))
        self.assertEqual(len(set(identifiers)), 1)
        self.assertEqual(len(self.runtime.pending_inputs(self.session)), 1)
        self.runner.release.set()
        self.assertTrue(self.runtime.wait_idle(10))
        before = self.runtime.repository.messages(self.session)
        self.assertEqual(self.runtime.submit(self.session, '只执行一次', input_mode='queue', command_id='repeat'), identifiers[0])
        self.assertEqual([call['message'] for call in self.runner.calls], ['原任务', '只执行一次'])
        self.assertEqual(self.runtime.repository.messages(self.session), before)

    def test_cross_session_auto_duplicate_is_idempotent_and_fifo_is_global(self):
        self.start()
        other = self.runtime.repository.create(title='另一个会话')['session_id']
        first = self.runtime.submit(other, '另会话第一项', command_id='cross')
        repeated = self.runtime.submit(other, '另会话第一项', command_id='cross')
        self.assertEqual(first, repeated)
        self.runtime.submit(self.session, '原会话第二项', input_mode='queue', command_id='next')
        self.assertEqual(self.runtime.repository.messages(other), [])
        self.runner.release.set()
        self.assertTrue(self.runtime.wait_idle(15))
        self.assertEqual([call['message'] for call in self.runner.calls], ['原任务', '另会话第一项', '原会话第二项'])
        self.assertEqual([row['text'] for row in self.runtime.repository.messages(other)],
                         ['另会话第一项', '完成：另会话第一项'])

    def test_expected_run_id_rejects_stale_foreign_and_finished_target_without_side_effects(self):
        run = self.start()
        other = self.runtime.repository.create(title='外会话')['session_id']
        before = self.runtime.repository.messages(self.session)
        for mode in ('auto', 'queue', 'steer'):
            for session, expected in ((self.session, 'stale'), (other, run)):
                with self.subTest(mode=mode, session=session):
                    with self.assertRaises(JobConflict):
                        self.runtime.submit(session, '不应接收', input_mode=mode,
                                            expected_run_id=expected, command_id=mode + session)
        self.assertEqual(self.runtime.pending_inputs(self.session), [])
        self.assertEqual(self.runtime.pending_inputs(other), [])
        self.assertEqual(self.runtime.repository.messages(self.session), before)
        self.assertFalse(self.runtime._run_control.stopped.is_set())
        self.runner.release.set()
        self.assertTrue(self.runtime.wait_idle(10))
        with self.assertRaises(JobConflict):
            self.runtime.submit(self.session, '过期执行', expected_run_id=run, command_id='finished')
        self.assertEqual(len(self.runner.calls), 1)

    def test_cross_user_cannot_inspect_or_cancel_input_in_same_sqlite_database(self):
        self.start()
        identifier = self.runtime.submit(self.session, '私有队列', input_mode='queue', command_id='private')
        other = self.make_runtime(GateRunner(), user='other')
        with self.assertRaises((KeyError, JobConflict)):
            other.pending_inputs(self.session)
        with self.assertRaises((KeyError, JobConflict)):
            other.cancel_input(other.active_session_id, identifier)
        self.assertEqual(self.runtime.inputs.get(identifier)['state'], 'queued')

    def test_reopened_queue_stays_held_after_unrelated_chat_until_explicit_resume(self):
        queued, _ = self.runtime.inputs.enqueue(self.session, input_body('重启前排队的请求', 'before-restart'), 'queue')
        reopened = self.make_runtime(self.runner)
        self.assertEqual(reopened.inputs.get(queued['input_id'])['state'], 'held')
        self.assertEqual(reopened.inputs.get(queued['input_id'])['error'], 'process_restarted')
        self.start(reopened, self.runner)
        self.runner.release.set()
        self.assertTrue(reopened.wait_idle(10))
        self.assertEqual([call['message'] for call in self.runner.calls], ['原任务'])
        self.assertEqual(reopened.inputs.get(queued['input_id'])['state'], 'held')
        reopened.resume_queue(self.session)
        self.assertTrue(reopened.wait_idle(10))
        self.assertEqual([call['message'] for call in self.runner.calls], ['原任务', '重启前排队的请求'])
        self.assertEqual(reopened.inputs.get(queued['input_id'])['state'], 'done')

    def test_stopping_dispatched_queue_holds_remaining_inputs_after_original_run_finished(self):
        first_ready, first_release, second_ready = Event(), Event(), Event()
        self.addCleanup(first_release.set)
        calls = []
        call_log = self.root / 'queue-stop-business.txt'

        def runner(message, run_control, **kwargs):
            async def work():
                calls.append(message)
                with call_log.open('a', encoding='utf-8') as stream:
                    stream.write(message + '\n')
                if message == 'A：原执行':
                    first_ready.set()
                    while not first_release.is_set():
                        await asyncio.sleep(.005)
                elif message == 'B：排队后自动开始':
                    second_ready.set()
                    await asyncio.Event().wait()
                return {'answer': '完成：' + message, 'status': 'completed'}

            try:
                return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer': '已停止', 'status': 'cancelled', 'stop_reason': 'cancelled'}

        runtime = self.make_runtime(runner, folder=self.root / 'stop-drained-queue')
        session = runtime.active_session_id
        original_run = runtime.submit(session, 'A：原执行', command_id='queue-owner-a')
        self.assertTrue(first_ready.wait(5))
        runtime.submit(session, 'B：排队后自动开始', input_mode='queue', command_id='queue-owner-b')
        remaining = runtime.submit(session, 'C：必须等待明确恢复', input_mode='queue', command_id='queue-owner-c')
        self.assertEqual(runtime.inputs.get(remaining)['target_run_id'], original_run)
        first_release.set()
        self.assertTrue(second_ready.wait(5))
        dispatched_run = runtime.snapshot()['active_run']['run_id']
        self.assertNotEqual(dispatched_run, original_run)
        runtime.stop_run(session, dispatched_run)
        self.assertTrue(runtime.wait_idle(10))
        self.assertEqual(calls, ['A：原执行', 'B：排队后自动开始'])
        with self.subTest(phase='stopping B holds the remaining C'):
            self.assertEqual(runtime.inputs.get(remaining)['state'], 'held')
            self.assertEqual(runtime.inputs.get(remaining)['error'], 'user_stopped')
        runtime.submit(session, 'D：之后独立发起的新执行', task_action='new', command_id='queue-owner-d')
        self.assertTrue(runtime.wait_idle(10))
        with self.subTest(phase='completing D cannot silently dispatch C'):
            self.assertEqual(calls, ['A：原执行', 'B：排队后自动开始', 'D：之后独立发起的新执行'])
            self.assertEqual(runtime.inputs.get(remaining)['state'], 'held')
        runtime.resume_queue(session)
        self.assertTrue(runtime.wait_idle(10))
        self.assertEqual(calls, ['A：原执行', 'B：排队后自动开始', 'D：之后独立发起的新执行', 'C：必须等待明确恢复'])
        self.assertEqual(call_log.read_text(encoding='utf-8').splitlines(), calls)
        self.assertEqual(runtime.inputs.get(remaining)['state'], 'done')

    def test_failed_queue_head_holds_normal_tail_for_explicit_resume_without_replaying_head(self):
        self.start()
        failed = self.runtime.submit(self.session, '队头恢复目标已不存在', input_mode='queue',
                                     task_action='resume', job_id='missing-job', expected_revision=0,
                                     command_id='invalid-queue-head')
        tail = self.runtime.submit(self.session, '仍然有效的后续请求', input_mode='queue', command_id='valid-tail')
        self.runner.release.set()
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual([call['message'] for call in self.runner.calls], ['原任务'])
        self.assertEqual(self.runtime.inputs.get(failed)['state'], 'blocked')
        self.assertEqual(self.runtime.inputs.get(failed)['error'], 'KeyError')
        self.assertEqual(self.runtime.inputs.get(tail)['state'], 'held')
        self.assertEqual(self.runtime.inputs.get(tail)['error'], 'queue_start_failed')
        self.assertFalse(any(row['text'] == '队头恢复目标已不存在'
                             for row in self.runtime.repository.messages(self.session)))
        self.runtime.resume_queue(self.session)
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual([call['message'] for call in self.runner.calls], ['原任务', '仍然有效的后续请求'])
        self.assertEqual(self.runtime.inputs.get(failed)['state'], 'blocked')
        self.assertEqual(self.runtime.inputs.get(tail)['state'], 'done')
        self.assertEqual([(item['input_id'], item['state']) for item in self.runtime.pending_inputs(self.session)],
                         [(failed, 'blocked')])

    def test_stopping_done_listener_direct_submit_holds_inherited_queue_before_later_chat(self):
        first_ready, first_release, second_ready = Event(), Event(), Event()
        listener_finished, old_cleanup_finished = Event(), Event()
        self.addCleanup(first_release.set)
        calls, listener_errors, handoff = [], [], {}
        call_log = self.root / 'direct-handoff-business.txt'

        def runner(message, run_control, **kwargs):
            async def work():
                calls.append(message)
                with call_log.open('a', encoding='utf-8') as stream:
                    stream.write(message + '\n')
                if message == 'A：等待完成回调':
                    first_ready.set()
                    while not first_release.is_set():
                        await asyncio.sleep(.005)
                elif message == 'B：回调直接启动':
                    second_ready.set()
                    await asyncio.Event().wait()
                return {'answer': '完成：' + message, 'status': 'completed'}

            try:
                return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer': '已停止', 'status': 'cancelled', 'stop_reason': 'cancelled'}

        runtime = self.make_runtime(runner, folder=self.root / 'stop-direct-handoff')
        session = runtime.active_session_id
        original_run = runtime.submit(session, 'A：等待完成回调', command_id='direct-owner-a')
        self.assertTrue(first_ready.wait(5))
        remaining = runtime.submit(session, 'C：继承自A的待办', input_mode='queue', command_id='direct-owner-c')

        def listener(event):
            if event['type'] != 'done' or event['run_id'] != original_run:
                return
            try:
                # 同步listener直接submit走_submit_now，不经队列的_dispatch_input。
                handoff['run_id'] = runtime.submit(session, 'B：回调直接启动', task_action='new',
                                                    command_id='direct-owner-b')
            except BaseException as error:
                listener_errors.append(repr(error))
            finally:
                listener_finished.set()

        original_after_worker = runtime._after_worker

        def observed_after_worker(run_id, control):
            try:
                return original_after_worker(run_id, control)
            finally:
                if run_id == original_run:
                    old_cleanup_finished.set()

        runtime.add_listener(listener)
        self.addCleanup(runtime.remove_listener, listener)
        with patch.object(runtime, '_after_worker', side_effect=observed_after_worker):
            first_release.set()
            self.assertTrue(listener_finished.wait(5))
            self.assertEqual(listener_errors, [])
            self.assertTrue(second_ready.wait(5))
            self.assertTrue(old_cleanup_finished.wait(5))
            self.assertEqual(calls, ['A：等待完成回调', 'B：回调直接启动'])
            self.assertEqual(runtime.snapshot()['active_run']['run_id'], handoff['run_id'])
            runtime.stop_run(session, handoff['run_id'])
            self.assertTrue(runtime.wait_idle(10))
            with self.subTest(phase='stopping directly submitted B holds inherited C'):
                self.assertEqual(runtime.inputs.get(remaining)['state'], 'held')
                self.assertEqual(runtime.inputs.get(remaining)['error'], 'user_stopped')
            runtime.submit(session, 'D：停止后另发的任务', task_action='new', command_id='direct-owner-d')
            self.assertTrue(runtime.wait_idle(10))
            with self.subTest(phase='D must not silently execute inherited C'):
                self.assertEqual(calls, ['A：等待完成回调', 'B：回调直接启动', 'D：停止后另发的任务'])
                self.assertEqual(runtime.inputs.get(remaining)['state'], 'held')
            runtime.resume_queue(session)
            self.assertTrue(runtime.wait_idle(10))
            self.assertEqual(calls, ['A：等待完成回调', 'B：回调直接启动', 'D：停止后另发的任务', 'C：继承自A的待办'])
            self.assertEqual(call_log.read_text(encoding='utf-8').splitlines(), calls)
            self.assertEqual(runtime.inputs.get(remaining)['state'], 'done')

    def _assert_reentrant_done_listener_preserves_input_ownership(self, stopped):
        first_ready, first_release = Event(), Event()
        second_ready, second_release = Event(), Event()
        listener_finished, old_cleanup_finished = Event(), Event()
        self.addCleanup(first_release.set)
        self.addCleanup(second_release.set)
        calls, listener_errors, new_inputs = [], [], {}

        def runner(message, run_control, **kwargs):
            calls.append(message)
            ordinal = len(calls)

            async def work():
                if ordinal in (1, 2):
                    ready, release = ((first_ready, first_release) if ordinal == 1 else
                                      (second_ready, second_release))
                    ready.set()
                    # 故意没有边界：模拟旧worker在最后一次模型调用后直接完成。
                    while not release.is_set():
                        await asyncio.sleep(.005)
                return {'answer': '完成：' + message, 'status': 'completed'}

            try:
                return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer': '已停止', 'status': 'cancelled', 'stop_reason': 'cancelled'}

        runtime = self.make_runtime(runner, folder=self.root / ('reentrant-stop' if stopped else 'reentrant-done'))
        session = runtime.active_session_id
        original_run = runtime.submit(session, '旧执行', command_id='old-run')
        self.assertTrue(first_ready.wait(5))
        old_input = runtime.submit(session, '旧执行未分类输入', command_id='old-pending')
        self.assertEqual(runtime.inputs.get(old_input)['state'], 'pending')

        def listener(event):
            if event['type'] != 'done' or event['run_id'] != original_run:
                return
            try:
                new_inputs['run_id'] = runtime.submit(session, '回执中同步启动的新执行',
                                                       task_action='new', command_id='new-run')
                new_inputs['input_id'] = runtime.submit(session, '只属于新执行的未分类输入', command_id='new-pending')
            except BaseException as error:
                listener_errors.append(repr(error))
            finally:
                listener_finished.set()

        original_after_worker = runtime._after_worker

        def observed_after_worker(run_id, control):
            try:
                return original_after_worker(run_id, control)
            finally:
                if run_id == original_run:
                    old_cleanup_finished.set()

        runtime.add_listener(listener)
        self.addCleanup(runtime.remove_listener, listener)
        with patch.object(runtime, '_after_worker', side_effect=observed_after_worker):
            if stopped:
                runtime.stop_run(session, original_run)
            else:
                first_release.set()
            self.assertTrue(listener_finished.wait(5))
            self.assertEqual(listener_errors, [])
            self.assertTrue(second_ready.wait(5))
            self.assertTrue(old_cleanup_finished.wait(5))
            self.assertEqual(runtime.snapshot()['active_run']['run_id'], new_inputs['run_id'])
            expected_state = 'held' if stopped else 'queued'
            self.assertEqual(runtime.inputs.get(old_input)['state'], expected_state,
                             '同步done回调启动新run后，旧run仍须先收尾自己的输入')
            if stopped:
                self.assertEqual(runtime.inputs.get(old_input)['error'], 'user_stopped')
            current_input = runtime.inputs.get(new_inputs['input_id'])
            self.assertEqual(current_input['state'], 'pending', '旧run不得hold新run的输入')
            self.assertEqual(current_input['target_run_id'], new_inputs['run_id'])
            second_release.set()
            self.assertTrue(runtime.wait_idle(10))
            if stopped:
                self.assertEqual(calls, ['旧执行', '回执中同步启动的新执行', '只属于新执行的未分类输入'])
                self.assertEqual(runtime.inputs.get(old_input)['state'], 'held')
                runtime.resume_queue(session)
                self.assertTrue(runtime.wait_idle(10))
                self.assertEqual(calls[-1], '旧执行未分类输入')
            else:
                self.assertEqual(calls, ['旧执行', '回执中同步启动的新执行', '旧执行未分类输入', '只属于新执行的未分类输入'])
            self.assertEqual(runtime.inputs.get(old_input)['state'], 'done')
            self.assertEqual(runtime.inputs.get(new_inputs['input_id'])['state'], 'done')

    def test_done_listener_starting_new_run_does_not_leave_old_input_pending(self):
        self._assert_reentrant_done_listener_preserves_input_ownership(stopped=False)

    def test_stopped_done_listener_holds_only_old_run_inputs_before_new_run_finishes(self):
        self._assert_reentrant_done_listener_preserves_input_ownership(stopped=True)

    def test_consecutive_explicit_steer_preserves_every_update_and_skips_intermediate_business(self):
        original_ready, allow_original_exit = Event(), Event()
        self.addCleanup(allow_original_exit.set)
        attempts, business = [], []
        target = self.root / 'last-steer-only.txt'
        updates = ['只讲概念，先别保存', '加一个生活中的例子', '现在按全部补充保存最终说明']

        def runner(message, run_control, **kwargs):
            durable = CURRENT_JOB.get()
            attempts.append({'message': message, 'job_id': durable.job_id, 'action': durable.action,
                             'pre_stopped': run_control.stopped.is_set(),
                             'instruction': durable.instruction_text})
            ordinal = len(attempts)

            async def work():
                if ordinal == 1:
                    original_ready.set()
                    # 多个steer重复取消同一旧attempt；直到三项都落库才交还所有权。
                    while True:
                        try:
                            await asyncio.Event().wait()
                        except asyncio.CancelledError:
                            while not allow_original_exit.is_set():
                                try:
                                    await asyncio.sleep(.005)
                                except asyncio.CancelledError:
                                    continue
                            raise
                await run_control.boundary()
                business.append(message)
                target.write_text(durable.instruction_text, encoding='utf-8')
                return {'answer': '最新要求完成', 'status': 'completed'}

            try:
                # 入口前已stop的中间attempt不得进入work；不能用runner调用次数当业务次数。
                return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer': '已安全停止', 'status': 'cancelled', 'stop_reason': 'cancelled'}

        runtime = self.make_runtime(runner, folder=self.root / 'consecutive-steer')
        session = runtime.active_session_id
        original_run = runtime.submit(session, '原始完整要求', command_id='original')
        self.assertTrue(original_ready.wait(5))
        original_job = attempts[0]['job_id']
        with runtime._lock:
            for index, message in enumerate(updates):
                returned = runtime.submit(session, message, input_mode='steer',
                                           expected_run_id=original_run, command_id='steer-' + str(index))
                self.assertEqual(returned, original_run)
            self.assertEqual(len(runtime.inputs.list(session, states=('steer',))), 3)
        self.assertFalse(target.exists())
        allow_original_exit.set()
        self.assertTrue(runtime.wait_idle(15))
        self.assertEqual([item['message'] for item in attempts], ['原始完整要求', *updates])
        self.assertEqual({item['job_id'] for item in attempts}, {original_job})
        self.assertEqual([item['pre_stopped'] for item in attempts[1:]], [True, True, False])
        self.assertEqual(business, [updates[-1]], '中间调整仅登记，只有最后一条开始业务')
        reopened = JobStore(runtime.jobs.path, 'u')
        saved_updates = reopened.load(original_job, 'user_updates', [])
        self.assertEqual([item['text'] for item in saved_updates], updates)
        self.assertEqual(len({item['message_id'] for item in saved_updates}), 3)
        final_instruction = target.read_text(encoding='utf-8')
        self.assertIn('原始完整要求', final_instruction)
        self.assertEqual([final_instruction.count(message) for message in updates], [1, 1, 1])
        self.assertEqual(final_instruction, attempts[-1]['instruction'])
        self.assertEqual([item['status'] for item in reopened.get(original_job, session)['attempts']],
                         ['cancelled', 'cancelled', 'cancelled', 'completed'])

    def test_auto_script_model_invalid_output_holds_input_and_stops_execution(self):
        responses = [control_response('erase'), control_response(calls=[]),
                     control_response(calls=[{'name': 'document_write', 'args': {}, 'id': 'bad'}]),
                     control_response(invalid=[{'name': 'broken'}]),
                     control_response(calls=[{'name': 'resolve_live_input', 'args': {'mode': 'queue'}, 'id': 'a'},
                                             {'name': 'resolve_live_input', 'args': {'mode': 'steer'}, 'id': 'b'}])]
        for index, response in enumerate(responses):
            with self.subTest(response=index):
                model = ScriptModel(response)
                runner = GateRunner(model=model)
                runtime = self.make_runtime(runner, folder=self.root / ('invalid-' + str(index)))
                session = runtime.active_session_id
                self.start(runtime, runner)
                identifier = runtime.submit(session, '语义不明确的后续输入', command_id='ambiguous')
                self.assertTrue(model.called.wait(5))
                self.assertTrue(runtime.wait_idle(10))
                item = runtime.inputs.get(identifier)
                self.assertEqual(item['state'], 'held')
                self.assertEqual(item['error'], 'routing_failed')
                self.assertEqual(len(runner.calls), 1)
                self.assertEqual(model.tools[0]['function']['name'], 'resolve_live_input')
                self.assertEqual(model.config['tags'], ['usage:input_control'])
                self.assertFalse(any(row['text'] == '语义不明确的后续输入' for row in runtime.repository.messages(session)))

    def test_auto_script_model_queue_and_steer_dispatch_only_the_resolved_action(self):
        for mode in ('queue', 'steer'):
            with self.subTest(mode=mode):
                model = ScriptModel(control_response(mode))
                runner = GateRunner(model=model)
                runtime = self.make_runtime(runner, folder=self.root / ('valid-' + mode))
                session = runtime.active_session_id
                original_run = self.start(runtime, runner)
                original_job = runner.calls[0]['job_id']
                identifier = runtime.submit(session, '根据语义决定这条输入', command_id='semantic')
                self.assertTrue(model.called.wait(5))
                self.assertTrue(runner.routed.wait(5))
                if mode == 'queue':
                    self.assertEqual(len(runner.calls), 1)
                    self.assertEqual(runtime.inputs.get(identifier)['state'], 'queued')
                    self.assertEqual(runtime.snapshot()['active_run']['run_id'], original_run)
                    self.assertFalse(any(row['text'] == '根据语义决定这条输入' for row in runtime.repository.messages(session)))
                    runner.release.set()
                self.assertTrue(runtime.wait_idle(10))
                self.assertEqual([call['message'] for call in runner.calls], ['原任务', '根据语义决定这条输入'])
                self.assertEqual(runtime.inputs.get(identifier)['resolved_mode'], mode)
                self.assertEqual(runtime.inputs.get(identifier)['state'], 'done')
                if mode == 'steer':
                    self.assertEqual(runner.calls[1]['job_id'], original_job)
                    self.assertEqual(runner.calls[1]['action'], 'steer')
                    attempts = runtime.jobs.get(original_job, session)['attempts']
                    self.assertEqual([attempt['status'] for attempt in attempts], ['cancelled', 'completed'])
                else:
                    self.assertNotEqual(runner.calls[1]['job_id'], original_job)
                self.assertIn('原任务', model.messages[1].content)
                self.assertIn('根据语义决定这条输入', model.messages[2].content)

    def test_cancel_during_classification_prevents_queue_steer_and_invalid_router_effects(self):
        for mode in ('queue', 'steer', 'invalid'):
            with self.subTest(mode=mode):
                router = ScriptRouter(mode)
                runner = GateRunner(router=router)
                runtime = self.make_runtime(runner, folder=self.root / ('race-' + mode))
                session = runtime.active_session_id
                self.start(runtime, runner)
                control = runtime._run_control
                identifier = runtime.submit(session, '随后撤回的消息', command_id='withdraw')
                self.assertTrue(router.called.wait(5))
                runtime.cancel_input(session, identifier)
                router.release.set()
                self.assertTrue(runner.routed.wait(5))
                self.assertEqual(runtime.inputs.get(identifier)['state'], 'cancelled')
                self.assertFalse(control.stopped.is_set(), '已取消输入的分类结果不得停止原任务')
                self.assertTrue(runtime.busy)
                runner.release.set()
                self.assertTrue(runtime.wait_idle(10))
                self.assertEqual(len(runner.calls), 1)

    def test_cancel_during_invalid_model_response_does_not_abort_original_run(self):
        model = ScriptModel(control_response('invalid'), blocked=True)
        self.runner.model = model
        self.start()
        control = self.runtime._run_control
        identifier = self.runtime.submit(self.session, '已撤回的输入', command_id='withdraw-model')
        self.assertTrue(model.called.wait(5))
        self.runtime.cancel_input(self.session, identifier)
        model.release.set()
        self.assertTrue(self.runner.routed.wait(5))
        self.assertFalse(control.stopped.is_set())
        self.assertTrue(self.runtime.busy, '已撤回输入的无效分类不能使原任务失败')
        self.runner.release.set()
        self.assertTrue(self.runtime.wait_idle(10))
        self.assertEqual(self.runtime.jobs.list(self.session)[0]['status'], 'completed')

    def test_restart_window_started_input_without_state_update_never_replays(self):
        for state in ('queued', 'dispatching', 'running'):
            with self.subTest(state=state):
                runner = GateRunner()
                runtime = self.make_runtime(runner, folder=self.root / ('crash-' + state))
                session = runtime.repository.get(runtime.active_session_id)
                identifier, _ = runtime.inputs.enqueue(session['session_id'], input_body('已经启动过', 'crashed'), 'queue')
                runtime.inputs.transition(identifier['input_id'], state, allowed=('queued',))
                job = runtime.jobs.create(session['session_id'], session.get('project_id') or 'session:' + session['session_id'],
                                          session['thread_id'], '已经启动过', 'ui-crash')
                claim = runtime.jobs.claim(job['job_id'], session['session_id'], job['revision'],
                                           'crashed', run_id=identifier['input_id'])
                claim.close()  # 模拟进程失去执行锁，attempt已持久化，input状态尚未可靠更新。
                reopened = self.make_runtime(runner, folder=runtime.repository.path.parent)
                reopened.resume_queue(session['session_id'])
                self.assertTrue(reopened.wait_idle(5))
                self.assertEqual(runner.calls, [], '存在旧attempt时不得以新输入再次执行')
                self.assertEqual(reopened.inputs.get(identifier['input_id'])['state'], 'blocked')
                self.assertEqual(len(reopened.jobs.get(job['job_id'], session['session_id'])['attempts']), 1)
                self.assertEqual(reopened.repository.messages(session['session_id']), [])

    def test_restart_window_completed_attempt_repairs_queue_without_duplicate_execution(self):
        for state in ('queued', 'dispatching', 'running'):
            with self.subTest(state=state):
                runner = GateRunner()
                runtime = self.make_runtime(runner, folder=self.root / ('complete-' + state))
                session = runtime.repository.get(runtime.active_session_id)
                identifier, _ = runtime.inputs.enqueue(session['session_id'], input_body('已完成', 'complete'), 'queue')
                runtime.inputs.transition(identifier['input_id'], state, allowed=('queued',))
                job = runtime.jobs.create(session['session_id'], session.get('project_id') or 'session:' + session['session_id'],
                                          session['thread_id'], '已完成', 'ui-complete')
                claim = runtime.jobs.claim(job['job_id'], session['session_id'], job['revision'],
                                           'complete', run_id=identifier['input_id'])
                runtime.jobs.finish(claim, {'status': 'completed'})
                claim.close()
                reopened = self.make_runtime(runner, folder=runtime.repository.path.parent)
                reopened.resume_queue(session['session_id'])
                self.assertTrue(reopened.wait_idle(5))
                self.assertEqual(reopened.inputs.get(identifier['input_id'])['state'], 'done')
                self.assertEqual(runner.calls, [])
                self.assertEqual(len(reopened.jobs.get(job['job_id'], session['session_id'])['attempts']), 1)

    def test_steer_waits_for_published_note_receipt_before_same_job_attempt_and_fifo(self):
        ready, release = Event(), Event()
        self.addCleanup(release.set)
        calls, workspaces = [], []

        def runner(message, run_control, **kwargs):
            durable = CURRENT_JOB.get()
            calls.append((message, durable.job_id, durable.action))
            workspace = ProjectWorkspace(self.root / 'work', 'u', durable.job['project_id'], durable.job['thread_id'])
            workspaces.append(workspace)
            durable.configure(workspace, {'script': 'write-once'})
            if len(calls) > 2:
                return {'answer': '后续任务完成', 'status': 'completed'}
            original_put = durable.store.put

            def blocked_put(job_id, key, value):
                if len(calls) == 1 and key.startswith('note:') and value.get('status') == 'committed':
                    ready.set()
                    if not release.wait(10):
                        raise TimeoutError('测试写入闩锁未释放')
                return original_put(job_id, key, value)

            async def work():
                request = SimpleNamespace(tool_call={'name': 'write_note', 'id': 'write-' + str(len(calls)),
                    'args': {'action': 'create', 'title': '同一成果', 'content': '只保存一份', 'operation_key': 'once'}})
                with patch.object(durable.store, 'put', side_effect=blocked_put):
                    await durable.tool(request, None, 'single')
                return {'answer': '写入完成', 'status': 'completed'}

            try:
                return asyncio.run(run_control.run(work()))
            except asyncio.CancelledError:
                return {'answer': '已停止并保留写入', 'status': 'cancelled', 'stop_reason': 'cancelled'}

        self.runtime = self.make_runtime(runner, folder=self.root / 'write-runtime')
        self.session = self.runtime.active_session_id
        run = self.runtime.submit(self.session, '保存成果', command_id='write-initial')
        self.assertTrue(ready.wait(5), '真实笔记发布未到达回执窗口')
        self.assertEqual(len(workspaces[0].notes.list()), 1)
        self.runtime.submit(self.session, '之后的任务', input_mode='queue', command_id='after-write')
        self.runtime.submit(self.session, '调整当前任务', input_mode='steer', expected_run_id=run, command_id='steer-write')
        self.runtime._run_control.stop('steer')  # 重复取消仍须等待同步写线程。
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.runtime.busy)
        old_job = self.runtime.jobs.get(calls[0][1], self.session)
        reopened_store = JobStore(self.runtime.jobs.path, 'u')
        with self.assertRaises(JobConflict):
            reopened_store.claim(old_job['job_id'], self.session, old_job['revision'], 'too-early')
        release.set()
        self.assertTrue(self.runtime.wait_idle(15))
        self.assertEqual([call[0] for call in calls], ['保存成果', '调整当前任务', '之后的任务'])
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(calls[1][2], 'steer')
        self.assertNotEqual(calls[1][1], calls[2][1])
        self.assertEqual(len(workspaces[0].notes.list()), 1)
        restored = JobStore(self.runtime.jobs.path, 'u')
        receipts = [value for _, value in restored.items(calls[0][1], 'tool:')]
        self.assertEqual(len(receipts), 2)
        self.assertTrue(all(receipt['status'] == 'done' for receipt in receipts))


class DurableSafetyExtremeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(prefix='session-safety-', dir=reports)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = JobStore(self.root / 'jobs.sqlite', 'u')
        self.workspace = ProjectWorkspace(self.root / 'work', 'u', 'p', 't')

    async def test_next_event_restores_result_completed_after_wake_snapshot(self):
        control = RunControl()
        control.input_source = lambda: []
        queue = asyncio.Queue()
        payload = {'task_id': 'child', 'event': 'completed'}
        original_wait = asyncio.wait

        async def publish_after_wait_snapshot(tasks, **kwargs):
            # 真实wait先只观察到输入唤醒，随后真实queue.get在finally前完成。
            control._wake.set()
            done, pending = await original_wait(tasks, **kwargs)
            self.assertNotIn(tasks[0], done)
            queue.put_nowait(payload)
            await asyncio.sleep(0)
            self.assertTrue(tasks[0].done())
            return done, pending

        with patch('agent_core.run_control.asyncio.wait', side_effect=publish_after_wait_snapshot):
            self.assertIsNone(await control.next_event(queue))
        self.assertIs(queue.get_nowait(), payload)
        self.assertTrue(queue.empty(), '后台结果只能交付一次')

    async def test_next_event_simultaneous_wake_and_result_delivers_exactly_once(self):
        for index in range(24):
            control = RunControl()
            control.input_source = lambda: []
            queue = asyncio.Queue()
            payload = {'task_id': 'child-' + str(index), 'event': 'completed'}
            waiting = asyncio.create_task(control.next_event(queue))
            await asyncio.sleep(0)
            queue.put_nowait(payload)
            control._wake.set()
            result = await asyncio.wait_for(waiting, 2)
            delivered = ([result] if result is not None else [])
            while not queue.empty():
                delivered.append(queue.get_nowait())
            self.assertEqual(delivered, [payload])

    def context(self, action='new', *, job=None, command='initial'):
        job = job or self.store.create('s', 'p', 't', '原要求', 'origin')
        claim = self.store.claim(job['job_id'], 's', job['revision'], command)
        self.addCleanup(claim.close)
        return DurableContext(claim, RunControl(), action)

    async def test_unknown_real_file_write_remains_blocked_after_reopen_resume_and_steer(self):
        from langchain_core.messages import ToolMessage
        context = self.context()
        context.configure(self.workspace, {'version': 1})
        target = self.root / 'actual-side-effect.txt'
        calls = []

        async def handler(request):
            calls.append(request.tool_call['id'])
            target.write_text('已经真实写入', encoding='utf-8')
            return ToolMessage(content='{"ok": false, "error": {"code": "lost_acknowledgement"}}',
                               status='error', tool_call_id=request.tool_call['id'])

        def request(identifier):
            value = SimpleNamespace(tool_call={'name': 'document_write', 'args': {'content': '已经真实写入'}, 'id': identifier})
            value.override = lambda **changes: SimpleNamespace(**{**vars(value), **changes})
            return value

        await context.tool(request('first'), handler, 'single')
        self.assertEqual(context.load('tool:single:first')['status'], 'unknown')
        context.claim.close()  # 模拟真实副作用后进程退出，没有完成业务任务。
        for action in ('resume', 'steer'):
            with self.subTest(action=action):
                self.store = JobStore(self.store.path, 'u')
                job = self.store.get(context.job_id, 's')
                reopened = self.context(action, job=job, command=action)
                with self.assertRaises(JobConflict):
                    reopened.configure(self.workspace, {'version': 1})
                with self.assertRaises(JobConflict):
                    await reopened.tool(request('different-' + action), handler, 'new-lane')
                reopened.claim.close()
        self.assertEqual(calls, ['first'])
        self.assertEqual(target.read_text(encoding='utf-8'), '已经真实写入')

    async def test_reopen_steer_does_not_relax_configuration_note_or_scope_guards(self):
        context = self.context()
        context.configure(self.workspace, {'version': 1})
        note = self.workspace.notes.save('输入资料', '原内容')
        context.save('guard:note:' + note.note_id,
                     {'id': note.note_id, 'version': self.workspace.read_note(note.note_id)['version']})
        context.claim.close()
        self.store = JobStore(self.store.path, 'u')
        job = self.store.get(context.job_id, 's')
        reopened = self.context('steer', job=job, command='steer')
        with self.assertRaises(JobConflict):
            reopened.configure(self.workspace, {'version': 2})
        wrong_user = ProjectWorkspace(self.root / 'other', 'other-user', 'p', 't')
        with self.assertRaises(JobConflict):
            reopened.configure(wrong_user, {'version': 1})
        note.path.write_text('用户改过的资料', encoding='utf-8')
        with self.assertRaises(JobConflict):
            reopened.configure(self.workspace, {'version': 1})


if __name__ == '__main__':
    unittest.main()
