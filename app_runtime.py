"""One thread-safe authority for desktop/browser sessions and execution events."""

from collections import deque
from contextlib import ExitStack
from copy import deepcopy
import os
from pathlib import Path
from threading import Condition, RLock, Thread
from uuid import uuid4

from execution_engine import demo_runner, error_message, execute_request, interrupted_answer
from conversation_service import SessionConversation
from companion_harness.project_storage import SessionPaths
from execution_trace import TraceStore, safe_text, stamp
from pet_config import PROJECT_DIR
from session_repository import configured_repository
from vision_service import save_image
from text_attachments import decode_attachments
from side_runtime import SideRuntime
from agent_core.results import STATUSES
from agent_core.run_control import RunControl
from companion_harness.jobs import JobStore, JobConflict, ExecutionOwner
from agent_core.durable import DurableContext
from conversation_control import ConversationControl
from companion_harness.input_store import InputStore


class BusyError(RuntimeError):
    pass


class AppRuntime(ConversationControl):
    MAX_EVENTS = 512
    MAX_EVENT_BYTES = 2 * 1024 * 1024

    def __init__(self, repository=None, runner=execute_request, settings=None):
        self.repository = repository if repository is not None else configured_repository()
        self.conversation = SessionConversation(self.repository)
        if repository is None:
            self.repository.ensure_default()
        self.runner = demo_runner if runner is execute_request and os.getenv('PET_DEMO_MODE', '').lower() in ('1', 'true', 'yes') else runner
        if self.runner is execute_request and os.getenv('PET_AGENT_BACKEND', 'deepagents') != 'legacy':
            from companion_harness.request_pipeline import execute_request as agent_request
            self.runner = agent_request  # 正式入口接入主/子Agent循环；显式legacy可回退旧入口。
        self.settings = settings
        self._lock = RLock()
        self._changed = Condition(self._lock)
        self._events = deque()
        self._event_bytes = 0
        self._cursor = 0
        self._listeners = []
        self._active_run = None
        self._run_trace = []
        self._last_trace = None
        self._thread = None
        self.trace_store = TraceStore(self.repository)
        self.jobs = JobStore(SessionPaths(self.repository.path).jobs, self.repository.user_id)
        self.inputs = InputStore(self.jobs)
        try:
            input_owner = ExecutionOwner(self.jobs.lock_path)
        except JobConflict:
            pass
        else:
            try: self.inputs.recover()
            finally: input_owner.close()
        self._run_control = self._job_claim = None
        sessions = self.repository.sessions()
        selected = self.repository.last_selected()
        self.active_session_id = (selected or (sessions[0] if sessions else self.repository.create()))['session_id']
        self.repository.remember_selection(self.active_session_id)
        self.side = SideRuntime(self)
        from companion_harness.service import HarnessService
        self.harness = HarnessService(self)  # 独立观察窗口复用当前项目和HTTP会话权限。
        from companion_harness.store_backend import using_mysql
        if repository is None and not using_mysql() and getattr(self.runner, '__module__', '') == 'companion_harness.request_pipeline':
            from companion_harness.migration import migrate_legacy
            migrate_legacy(self, self.harness.root)  # 真实入口一次性复制旧资料；测试仓库不碰正式数据。

    @property
    def busy(self):
        with self._lock:
            return self._active_run is not None

    def add_listener(self, callback):
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback):
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _publish(self, kind, data, session_id=None, run_id=None):
        import json
        with self._changed:
            self._cursor += 1
            event = {'id': self._cursor, 'type': kind, 'session_id': session_id,
                     'run_id': run_id, 'data': deepcopy(data)}
            size = len(json.dumps(event, ensure_ascii=False).encode('utf-8'))
            history_event = event
            if size > self.MAX_EVENT_BYTES:
                history_event = {'id': self._cursor, 'type': 'reset', 'session_id': session_id,
                                 'run_id': run_id, 'data': {'event_cursor': self._cursor}}
                size = len(json.dumps(history_event).encode('utf-8'))
            self._events.append((history_event, size))
            self._event_bytes += size
            while len(self._events) > self.MAX_EVENTS or (self._event_bytes > self.MAX_EVENT_BYTES and len(self._events) > 1):
                self._event_bytes -= self._events.popleft()[1]
            listeners = list(self._listeners)
            self._changed.notify_all()
        for callback in listeners:
            try:
                callback(deepcopy(event))
            except Exception:
                pass  # A disconnected browser/widget cannot abort a model request.
        return event

    def events_since(self, after=0, timeout=0):
        after = max(0, int(after))
        with self._changed:
            if after > self._cursor:
                return [{'id': self._cursor, 'type': 'reset', 'session_id': self.active_session_id,
                         'run_id': None, 'data': {'event_cursor': self._cursor}}]
            if self._cursor <= after and timeout:
                self._changed.wait(min(max(float(timeout), 0), 15))
            if self._events and after < self._events[0][0]['id'] - 1:
                # The bounded buffer has expired: clients reload an atomic snapshot.
                return [{'id': self._cursor, 'type': 'reset', 'session_id': self.active_session_id,
                         'run_id': None, 'data': {'event_cursor': self._cursor}}]
            return [deepcopy(event) for event, _ in self._events if event['id'] > after]

    def _public_session(self, session):
        return {key: value for key, value in session.items() if key not in ('user_id', 'storage_key')}

    def catalog(self):
        with self._lock:
            data = self.repository.catalog()
            return {key: [self._public_session(row) for row in rows] for key, rows in data.items()} | {'event_cursor': self._cursor}

    def _change_catalog(self, action, *args):
        with self._lock:
            action(*args)
            data = self.catalog()
            data['event_cursor'] = self._cursor + 1
            self._publish('catalog', data)
            return data

    def create_project(self, name, parent_dir=''):
        return self._change_catalog(self.repository.create_project, name, parent_dir)

    def rename_project(self, project_id, name):
        return self._change_catalog(self.repository.rename_project, project_id, name)

    def dissolve_project(self, project_id):
        return self._change_catalog(self.repository.dissolve_project, project_id)

    def move_session(self, session_id, project_id):
        return self._change_catalog(self.repository.move_session, session_id, project_id)

    def _trace(self, session_id):
        if self._active_run and self._active_run['session_id'] == session_id:
            return deepcopy(self._run_trace)
        if self._last_trace is not None and self._last_trace[0] == session_id:
            return deepcopy(self._last_trace[1])
        return self.trace_store.latest(session_id)

    def snapshot(self):
        with self._lock:
            self.refresh_selection()
            catalog = self.catalog()
            sessions = catalog['sessions']
            session = self._public_session(self.repository.get(self.active_session_id))
            run = deepcopy(self._active_run)
            return {'sessions': sessions, 'projects': catalog['projects'], 'active_session_id': self.active_session_id, 'current_session': session,
                    'messages': self._messages_with_trace(self.active_session_id), 'settings': self.settings_get(),
                    'side': self.side.snapshot(self.active_session_id),
                    'busy': run is not None, 'run_id': run['run_id'] if run else None,
                    'busy_session_id': run['session_id'] if run else None, 'active_run': run,
                    'trace': self._trace(self.active_session_id), 'jobs': self.jobs.list(self.active_session_id),
                    'queued_inputs': self.pending_inputs(self.active_session_id), 'event_cursor': self._cursor}

    def get_session(self, session_id):
        with self._lock:
            session = self._public_session(self.repository.get(session_id))
            return {'session': session, 'messages': self._messages_with_trace(session_id), 'trace': self._trace(session_id),
                    'side': self.side.snapshot(session_id),
                    'active_run': deepcopy(self._active_run), 'busy': self._active_run is not None,
                    'jobs': self.jobs.list(session_id), 'queued_inputs': self.pending_inputs(session_id), 'event_cursor': self._cursor}

    def study_view(self, session_id):
        """同一份结构化学习状态供网页与桌宠显示，切换会话不混用选项。"""
        from pet_config import get_learning_settings
        from study_plan_repository import StudyPlanRepository
        from study_plan_dialogue import public_view
        session = self.repository.get(session_id)
        if getattr(self.runner, '__module__', '') == 'companion_harness.request_pipeline':
            workspace = self.harness.workspace(session_id)
            return public_view(workspace.plan_service.snapshot(session['thread_id']))
        path, _ = get_learning_settings()
        repo = StudyPlanRepository(path, self.repository.user_id)
        return public_view(repo.snapshot(session['thread_id']))

    def _messages_with_trace(self, session_id):
        """传入会话 ID；返回附带各自执行记录的消息列表；不改变数据库消息正文。"""
        traces = self.trace_store.for_messages(session_id)  # 只用持久化的明确关联，不把最新记录贴给所有回答。
        return [{**message, 'execution_trace': traces.get(message['position'], [])} for message in self.repository.messages(session_id)]  # 原字段完整保留。

    def refresh_selection(self):
        """不同入口共用持久化选择；显式发送仍绑定草稿原来的会话。"""
        with self._lock:
            selected = self.repository.last_selected()
            if selected is None:
                sessions = self.repository.sessions()
                selected = sessions[0] if sessions else self.repository.create()
                self.repository.remember_selection(selected['session_id'])
            self.active_session_id = selected['session_id']
            return self.active_session_id

    def set_active(self, session_id):
        with self._lock:
            session = self.repository.get(session_id)
            if session['archived']:
                raise ValueError('请先恢复归档会话再继续聊天')
            self.repository.remember_selection(session_id)
            self.active_session_id = session_id
        self._publish('session', {'active_session_id': session_id}, session_id)
        return self._public_session(session)

    def create(self, title='新会话', project_id=None):
        if not isinstance(title, str) or not title.strip() or len(title) > 80:
            raise ValueError('会话名称请填写 1 到 80 个字符')
        with self._lock:
            session = self.repository.create(title.strip(), project_id=project_id)
            self.repository.remember_selection(session['session_id'])
            self.active_session_id = session['session_id']
        self._publish('session', {'active_session_id': self.active_session_id}, self.active_session_id)
        return self._public_session(session)

    def rename(self, session_id, title):
        if not isinstance(title, str) or not title.strip() or len(title) > 80:
            raise ValueError('会话名称请填写 1 到 80 个字符')
        with self._lock:
            self.repository.rename(session_id, title)
            session = self.repository.get(session_id)
            data = self.catalog()
            data['event_cursor'] = self._cursor + 1
            self._publish('catalog', data)
        return self._public_session(session)

    def archive(self, session_id, archived):
        if not isinstance(archived, bool):
            raise ValueError('归档状态必须是布尔值')
        with self._lock:
            self.repository.get(session_id)
            if archived and (self._active_run is not None or self.side.active_run is not None):
                raise BusyError('请等待当前任务完成后再归档')
            self.repository.archive(session_id, archived)
            self.refresh_selection()
            session = self.repository.get(session_id)
        self._publish('session', {'active_session_id': self.active_session_id,
                                 'session': self._public_session(session)}, session_id)
        return self._public_session(session)

    def _submit_now(self, session_id, message, image=None, attachments=None, *, task_action='auto', job_id=None,
                    expected_revision=None, command_id=None, _run_id=None, executor="multi", selected_skill_ids=None, selected_skill_versions=None):
        files = decode_attachments(attachments)
        if not isinstance(message, str) or (not message.strip() and image is None and not files):
            raise ValueError('请输入消息或添加附件')
        if not message.strip():
            message = ''  # 仅附件消息使用默认提问；保留非空作答的缩进与换行。
        if task_action not in ('auto', 'new', 'resume', 'restart', 'steer'):
            raise ValueError('任务动作无效')
        # Natural input is interpreted by the main model inside accounting, never under this lock.
        candidates = []
        if task_action == 'auto':
            # 自动续聊只考虑本轮选择的架构；用户仍可从任务记录显式恢复原任务。
            candidates = [item for item in self.jobs.followup_candidates(session_id)
                          if item['extra'].get('executor', 'multi') == executor]
            task_action = 'followup' if candidates else 'new'
        if image is not None and (not isinstance(image, dict) or set(image) != {'content_base64'}):
            raise ValueError('图片参数无效')
        if image is not None and not message:
            message = '请描述这张图片。'
        if files and not message:
            message = '请阅读附件并帮助我理解。'
        with self._lock, ExitStack() as cleanup:
            session = self.repository.get(session_id)
            if session['archived']:
                raise ValueError('请先恢复归档会话再继续聊天')
            previous_command = self.jobs.command(command_id)
            if previous_command:
                if previous_command['session_id'] != session_id or (previous_command.get('input_text') or previous_command['original_text']) != message:
                    raise JobConflict('相同动作编号不能改变任务要求')
                submitted = self.jobs.load(previous_command['job_id'], 'skill-selection:'+previous_command['run_id'], [])
                if list(selected_skill_ids or []) != submitted:
                    raise JobConflict('相同动作编号不能更换本轮技能')
                if task_action == 'resume' and job_id and job_id != previous_command['job_id']:
                    raise JobConflict('相同动作编号不能更换任务')
                return previous_command['run_id']
            if self._active_run is not None or self.side.active_run is not None:
                if (task_action == 'resume' and self._active_run and self._active_run.get('job_id') == job_id
                        and self._active_run['session_id'] == session_id):
                    return self._active_run['run_id']
                raise BusyError('已有任务正在执行，请等待本轮完成')
            old = self.jobs.get(job_id, session_id) if task_action in ('resume', 'restart', 'steer') else None
            project_id = str(session.get('project_id') or 'session:' + session_id)
            if old and (old['project_id'] != project_id or old['thread_id'] != session['thread_id']):
                raise JobConflict('任务的项目或会话绑定已变化')
            if old and old['revision'] != expected_revision:
                raise JobConflict('任务版本已变化，请刷新后重试')
            display_message = message
            owner = ExecutionOwner(self.jobs.lock_path)
            cleanup.callback(owner.close)
            if old and old['status'] == 'running':
                with self.jobs.connect() as db:
                    db.execute("UPDATE resume_jobs SET status='interrupted' WHERE job_id=?", (old['job_id'],))
            image_ref = save_image(image['content_base64'], self.repository.user_id, session_id) if image is not None else ''
            run_id = uuid4().hex
            if files:
                metadata = self.conversation.user(session_id, display_message, image_ref=image_ref, attachments=files)
            elif image_ref:
                self.conversation.user(session_id, display_message, image_ref=image_ref)
                metadata = []
            else:
                self.conversation.user(session_id, display_message)
                metadata = []
            attachment_ids = [item['id'] for item in metadata]
            if task_action == 'restart' and image is None and not files:
                inherited = old
                image_ref = inherited['extra'].get('image_ref', '')
                attachment_ids = inherited['extra'].get('attachment_ids', [])
            position = self.repository.messages(session_id)[-1]['position']
            job = old if task_action in ('resume','steer') else self.jobs.create(session_id, project_id, session['thread_id'],
                message, 'ui-' + str(position), parent_id=old['job_id'] if task_action == 'restart' else None,
                extra={'executor': executor, 'selected_skill_versions': selected_skill_versions or {}, 'image_ref': image_ref, 'attachment_ids': attachment_ids,
                       'followup_candidates':[{'job_id':item['job_id'], 'revision':item['revision']} for item in candidates]})
            claim = self.jobs.claim(job['job_id'], session_id, job['revision'], command_id or uuid4().hex,
                                    owner=owner, input_text=display_message, run_id=_run_id)
            if task_action == 'steer':
                self.jobs.add_sources(claim,attachment_ids,image_ref)
            if task_action == 'resume':
                attachment_ids = claim.job['extra'].get('attachment_ids',[])
                image_ref = claim.job['extra'].get('image_ref','')
            run_id = claim.run_id
            self._run_control, self._job_claim = RunControl(), claim
            self._run_control.session_id = session_id
            self._run_control.input_source = lambda: self._pending_live_inputs(run_id)
            self._run_control.input_handler = self._resolve_live_input
            self._run_control.input_goal = claim.job['original_text']
            durable = DurableContext(claim, self._run_control, task_action, display_message)
            if task_action == 'resume':
                message = durable.instruction_text
            if selected_skill_ids:
                durable.save('skill-selection:'+run_id, list(selected_skill_ids))
            if task_action == 'steer' and selected_skill_versions:
                durable.save('requested_skill_versions', selected_skill_versions)
            if task_action == 'steer':
                updates = durable.load('user_updates', [])
                update = {'message_id':'ui-' + str(position), 'text':display_message}
                if update not in updates:
                    updates.append(update)
                    durable.save('user_updates', updates)
                durable.instruction_text = claim.job['original_text'] + '\n后续真实用户消息：\n' + '\n'.join(x['text'] for x in updates)
                if any(row['target_job_id']==claim.job['job_id'] for row in self.inputs.list(states=('steer',))):
                    self._run_control.stop('steer')  # 连续调整先全部登记，不让中间要求抢先执行。
            self._run_control.input_goal = durable.instruction_text
            if files and getattr(self.runner, '__module__', '') == 'companion_harness.request_pipeline':
                import json
                workspace = self.harness.workspace(session_id)
                mapping_path = workspace.root / 'attachment_map.json'
                with workspace.lock:
                    mapping = json.loads(mapping_path.read_text(encoding='utf-8')) if mapping_path.exists() else {}
                    for meta, file in zip(metadata, files):
                        imported = workspace.import_attachment(file['name'], file['_original_bytes'])
                        mapping[meta['id']] = {k:v for k,v in imported.items() if k != 'text'}
                    temporary = mapping_path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(mapping,ensure_ascii=False),encoding='utf-8')
                    temporary.replace(mapping_path)
            from session_memory import capture_memory
            request_repository = capture_memory(self.repository, session_id, message)
            self.inputs.retarget_waiting(run_id)
            self._active_run = {'executor': job['extra'].get('executor', 'multi'), 'run_id': run_id, 'session_id': session_id, 'message': display_message,
                                'job_id': job['job_id'], 'task_action': task_action,
                                'user_position': self.repository.messages(session_id)[-1]['position'],  # 记录本轮用户消息边界，防止绑定到上一轮答案。
                                'image_ref': image_ref, 'attachments': metadata,
                                'partial_answer': '', 'started_at': stamp()}
            self._run_trace = []
            self._publish('session', {'session': self._public_session(self.repository.get(session_id))}, session_id)
            self._publish('start', {'executor': self._active_run['executor'], 'message': display_message, 'job_id': job['job_id'], 'task_action': task_action,
                                   'image_ref': image_ref, 'attachments': metadata}, session_id, run_id)
            self._thread = Thread(target=self._run, args=(session_id, session['thread_id'], message, run_id, image_ref, attachment_ids, request_repository, durable), daemon=True)
            self._thread.start()
            cleanup.pop_all()  # Ownership is now released only by the execution thread.
            return run_id

    def stop_run(self, session_id, run_id):
        with self._lock:
            self.repository.get(session_id)
            if not self._active_run or self._active_run['run_id'] != run_id or self._active_run['session_id'] != session_id:
                raise JobConflict('该任务已结束或不属于当前会话，请刷新状态')
            if self._active_run.get('cancelling'):
                return {'accepted': True, 'run_id': run_id, 'status': 'cancelling'}
            self._active_run['cancelling'] = True
            self._run_control.stop()
            self._publish('task', {'text': '正在停止，核对已提交操作…'}, session_id, run_id)
            return {'accepted': True, 'run_id': run_id, 'status': 'cancelling'}

    def _run(self, session_id, thread_id, message, run_id, image_ref='', attachment_ids=None, request_repository=None, durable=None):
        terminal = False
        runner_finished, pending_terminal = False, None
        trace_storage_error = None

        def record_trace(data):
            nonlocal trace_storage_error
            data = {**data, 'run_id': run_id}
            self._run_trace.append(deepcopy(data))
            if len(self._run_trace) > TraceStore.MAX_RECORDS:
                self._run_trace.pop(1)
            try:
                self.trace_store.append(session_id, run_id, data)
            except Exception as error:
                trace_storage_error = type(error).__name__
            self._publish('trace', data, session_id, run_id)

        def emit(kind, data):
            nonlocal terminal, pending_terminal
            if kind == 'start' or terminal:
                return
            if kind in ('done', 'error') and not runner_finished:
                pending_terminal = (kind, deepcopy(data))
                return  # Do not announce idle or release ownership while the runner still owns work.
            if pending_terminal and not runner_finished:
                return
            if kind not in ('chunk', 'stage', 'usage', 'task', 'trace', 'done', 'error', 'task_binding'):
                return
            with self._lock:
                if kind == 'task_binding':
                    self._active_run['job_id'] = data['job_id']
                    self._publish('task', {'text':'已关联原任务，正在核对保存进度…'}, session_id, run_id)
                    return
                if kind in ('stage', 'usage'):
                    if kind == 'usage':
                        self._active_run['usage'] = deepcopy(data)
                        if durable:
                            self.jobs.observe_usage(durable.claim, data)
                    else:
                        stages = self._active_run.setdefault('stages', {})
                        stages[data['stage_id']] = deepcopy(data)
                    self._publish(kind, data, session_id, run_id)
                    return
                if kind == 'chunk':
                    text = data.get('text', '')
                    if not isinstance(text, str):
                        return
                    self._active_run['partial_answer'] += text
                    if durable:
                        durable.save('partial_answer', self._active_run['partial_answer'])
                    # Bound replay events independently from stored assistant messages.
                    for offset in range(0, len(text), 8192):
                        self._publish(kind, {'text': text[offset:offset + 8192]}, session_id, run_id)
                    return
                if kind == 'trace':
                    record_trace(data)
                    return
                if kind in ('done', 'error'):
                    terminal = True
                    # done 只是本轮传输结束；业务是否成功必须读取程序给出的状态。
                    raw_status = data.get('status', data.get('task_status', 'completed' if kind == 'done' else 'failed'))
                    status = 'completed' if raw_status == 'complete' else raw_status  # 旧入口的边界兼容。
                    if status not in STATUSES:
                        status = 'failed'
                    data = {**data, 'status': status, 'task_status': status,
                            'stop_reason': data.get('stop_reason', 'legacy_result'),
                            'errors': data.get('errors', []), 'warnings': data.get('warnings', [])}
                    partial = data.get('partial_answer') or self._active_run['partial_answer']
                    try:
                        if kind == 'done':
                            answer = data.get('answer', '')
                            if not isinstance(answer, str) or not answer.strip():
                                kind, data = 'error', {'message': '执行没有返回有效正文，请重新尝试',
                                                      'status': 'failed', 'task_status': 'failed',
                                                      'stop_reason': 'invalid_answer', 'errors': [{'code': 'invalid_answer'}]}
                            else:
                                stored_answer, conflict = self.conversation.finish_reply(session_id,
                                    self._active_run['user_position'], answer)
                                if not (conflict and data.get('practice_delivery')):
                                    answer = stored_answer
                                data = {**data, 'answer':answer}
                                if conflict and data['status'] == 'completed':
                                    data.update(status='failed',task_status='failed',stop_reason='delivery_conflict',
                                                errors=[*data['errors'], {'code':'delivery_conflict'}])
                                if trace_storage_error:
                                    kind, data = 'error', {**data,'message': f'回答已保存，但执行记录保存失败：{trace_storage_error}。请检查存储目录。',
                                                          'partial_answer': answer, 'task_status': data['status'],
                                                          'stop_reason': 'trace_storage_failed'}
                        if kind == 'error':
                            data = {**data, 'message': safe_text(data.get('message', '执行失败，请重试'))}
                            if data.get('task_status') != 'completed' and isinstance(partial, str) and partial.strip():
                                self.conversation.reply_if_missing(session_id, self._active_run['user_position'],
                                                                   interrupted_answer(partial))
                                data['partial_answer'] = partial
                                data['task_status'] = data['status'] = 'failed'
                            if not self._run_trace or self._run_trace[-1].get('event') != 'error':
                                record_trace({'event': 'error', 'status': 'failed', 'at': stamp(), 'output_preview': data['message']})
                            self.conversation.system(session_id, data['message'])
                    except Exception as error:
                        kind, data = 'error', {'message': f'会话保存失败：{type(error).__name__}。已恢复输入，请检查存储目录。',
                                              'partial_answer': partial, 'task_status': 'failed', 'status': 'failed',
                                              'stop_reason': 'conversation_storage_failed',
                                              'errors': [{'code': 'conversation_storage_failed', 'error_type': type(error).__name__}]}
                        record_trace({'event': 'error', 'status': 'failed', 'at': stamp(), 'output_preview': data['message']})
                    finally:
                        # 保存终态供刷新后查看；业务结果与回答文本分开，便于回归评测。
                        try:
                            record_trace({'event': 'request_outcome', 'status': data.get('status', 'failed'),
                                          'stop_reason': data.get('stop_reason', 'invalid_answer'),
                                          'errors': data.get('errors', []), 'warnings': data.get('warnings', []),
                                          'goal_results': data.get('goal_results', []),
                                          'label': '本轮结果',
                                          'output_preview': f"状态：{data.get('status', 'failed')}；停止原因：{data.get('stop_reason', 'invalid_answer')}",
                                          'at': stamp()})
                        except Exception:
                            pass  # 不能因记录系统自身失败而一直锁住输入框。
                        try:  # 关联失败不能卡住输入或丢失已保存的答案。
                            boundary = self._active_run['user_position']  # 仅绑定本轮新增的回答/错误消息。
                            positions = self.conversation.delivery(session_id, boundary,
                                data.get('usage') or self._active_run.get('usage'),
                                data.get('stages') or list(self._active_run.get('stages', {}).values()))
                            self.trace_store.link_answers(session_id, run_id, positions)  # 保存后刷新或重启仍能找到对应过程。
                        except Exception:
                            pass  # 前端会显示没有可用记录，不猜测其他轮次的轨迹。
                        self._last_trace = (session_id, deepcopy(self._run_trace))
                        try:
                            if durable:
                                self.jobs.finish(durable.claim, {**data, 'usage': data.get('usage') or self._active_run.get('usage')})
                        except Exception:
                            kind = 'error'
                            data = {**data, 'message': '任务状态保存失败；请查看运行记录，不能盲目重复写入。',
                                    'status': 'failed', 'stop_reason': 'job_storage_failed'}
                        finally:
                            if durable and runner_finished:
                                durable.claim.close()
                            self._settle_inputs(run_id,durable.control if durable else None)
                            self._active_run = None
                self._publish(kind, data, session_id, run_id)

        try:
            kwargs = {'repository': request_repository if request_repository is not None else self.repository,
                      'session_id': session_id, 'thread_id': thread_id, 'emit': emit}
            if image_ref:
                kwargs['image_ref'] = image_ref
            if attachment_ids:
                kwargs['attachment_ids'] = attachment_ids
            if durable:
                import inspect
                signature = inspect.signature(self.runner)
                if 'run_control' in signature.parameters or any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values()):
                    kwargs['run_control'] = durable.control
                with durable.bind():
                    result = self.runner(message, **kwargs)
            else:
                result = self.runner(message, **kwargs)
            runner_finished = True
            if not terminal:
                if pending_terminal:
                    emit(*pending_terminal)
                elif isinstance(result, dict) and result.get('error'):
                    emit('error', {**result, 'message': result['error']})
                elif isinstance(result, dict) and result.get('answer'):
                    emit('done', result)
                else:
                    emit('error', {'message': '执行没有返回有效正文，请重新尝试'})
        except Exception as error:
            runner_finished = True
            emit('error', {'message': str(error) if isinstance(error, JobConflict) else error_message(error),
                           'status': 'incomplete' if isinstance(error, JobConflict) else 'failed',
                           'stop_reason': 'recovery_conflict' if isinstance(error, JobConflict) else 'execution_failed'})
        except BaseException as error:
            import asyncio
            if not isinstance(error, asyncio.CancelledError):
                raise
            runner_finished = True
            emit('done', {'answer': '本轮已停止，已提交操作保留。', 'status': 'cancelled', 'stop_reason': 'cancelled'})
        finally:
            if durable:
                durable.claim.close()
            self._after_worker(run_id, durable.control if durable else None)

    def wait_idle(self, timeout=10):
        return super().wait_idle(timeout)

    def side_quote(self, session_id, source_position, quote):
        return self.side.add_quote(session_id, source_position, quote)

    def side_remove_quote(self, session_id, quote_id):
        self.side.remove_quote(session_id, quote_id)

    def side_submit(self, session_id, message, quote_ids):
        return self.side.submit(session_id, message, quote_ids)

    def side_snapshot(self, session_id):
        with self._lock:
            return self.side.snapshot(session_id)

    def _settings(self):
        if self.settings is None:
            from settings_store import SettingsStore
            self.settings = SettingsStore(project_dir=PROJECT_DIR)
        return self.settings

    def settings_get(self):
        with self._lock:
            return self._settings().public()

    def settings_save(self, payload):
        with self._lock:
            result = self._settings().save(payload)
        self._publish('settings', result['settings'])
        return result

    def import_persona(self, filename, content_bytes):
        from character_profile import import_persona
        return import_persona(filename, content_bytes)
