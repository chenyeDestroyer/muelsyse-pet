"""Run the existing graph on an independent side thread and relay its events."""

from copy import deepcopy
from threading import Thread
from uuid import uuid4

from execution_engine import error_message, interrupted_answer
from conversation_service import SessionConversation
from execution_trace import safe_text, stamp
from side_conversation import SideRepositoryAdapter, SideStore
from session_memory import capture_memory


class SideRuntime:
    def __init__(self, parent):
        self.parent = parent
        self.store = SideStore(parent.repository)
        self.active_run = None
        self.thread = None

    def snapshot(self, parent_session_id):
        result = self.store.for_parent(parent_session_id)
        result['busy'] = self.active_run is not None
        result['busy_parent_id'] = self.active_run['parent_session_id'] if self.active_run else None
        result['active_run'] = deepcopy(self.active_run) if self.active_run and self.active_run['parent_session_id'] == parent_session_id else None
        return result

    def add_quote(self, parent_session_id, source_position, quote):
        with self.parent._lock:
            item = self.store.add_quote(parent_session_id, source_position, quote)
            self.parent._publish('side_quote', {'quote': item}, parent_session_id)
            return item

    def remove_quote(self, parent_session_id, quote_id):
        with self.parent._lock:
            if self.active_run is not None and self.active_run['parent_session_id'] == parent_session_id:
                from app_runtime import BusyError

                raise BusyError('请等待本轮侧边回答完成后再删除引用')
            self.store.remove_quote(parent_session_id, quote_id)
            self.parent._publish('side_quote_removed', {'quote_id': quote_id}, parent_session_id)

    def submit(self, parent_session_id, message, quote_ids):
        if not isinstance(message, str) or not message.strip():
            raise ValueError('侧栏问题不能为空')
        message = message.strip()
        with self.parent._lock:
            if self.parent._active_run is not None or self.active_run is not None:
                from app_runtime import BusyError
                raise BusyError('已有任务正在执行，请等待本轮完成')
            side = self.store.ensure(parent_session_id)
            context = self.store.reference_context(parent_session_id, quote_ids)
            side_id, run_id = side['side_id'], uuid4().hex
            adapter = SideRepositoryAdapter(self.store, side_id)
            SessionConversation(adapter).user(side_id, message)
            user_position = adapter.messages(side_id)[-1]['position']
            adapter = capture_memory(adapter, side_id, message)
            self.active_run = {'run_id': run_id, 'parent_session_id': parent_session_id,
                               'side_id': side_id, 'message': message, 'quote_ids': quote_ids,
                               'user_position': user_position,
                               'partial_answer': '', 'started_at': stamp()}
            self.parent._publish('side_start', {'side_id': side_id, 'message': message,
                                                'quote_ids': quote_ids}, parent_session_id, run_id)
            self.thread = Thread(target=self._run, args=(adapter, side, parent_session_id, message, context, run_id), daemon=True)
            self.thread.start()
            return run_id

    def _run(self, adapter, side, parent_session_id, message, context, run_id):
        terminal = False

        def emit(kind, data):
            nonlocal terminal
            if terminal or kind == 'start':
                return
            with self.parent._lock:
                if kind == 'chunk':
                    chunk = data.get('text', '')
                    if isinstance(chunk, str):
                        self.active_run['partial_answer'] = self.active_run['partial_answer'] + chunk
                        for index in range(0, len(chunk), 8192):
                            self.parent._publish('side_chunk', {'text': chunk[index:index + 8192]}, parent_session_id, run_id)
                elif kind == 'task':
                    self.parent._publish('side_task', {'text': safe_text(data.get('text', ''))}, parent_session_id, run_id)
                elif kind in ('done', 'error'):
                    terminal = True
                    partial = self.active_run['partial_answer']
                    try:
                        if kind == 'done':
                            answer = data.get('answer', '')
                            if not isinstance(answer, str) or not answer.strip():
                                kind, data = 'error', {'message': '侧栏没有返回有效回答'}
                            else:
                                answer, conflict = SessionConversation(adapter).finish_reply(side['side_id'],
                                    self.active_run['user_position'],answer)
                                data = {**data,'answer':answer}
                                if conflict and data.get('status','completed') in ('complete','completed'):
                                    data.update(status='failed',task_status='failed',stop_reason='delivery_conflict',
                                                errors=[*data.get('errors',[]),{'code':'delivery_conflict'}])
                        if kind == 'error':
                            message_text = safe_text(data.get('message', '侧栏执行失败'))
                            if isinstance(partial, str) and partial.strip():
                                SessionConversation(adapter).reply_if_missing(side['side_id'],
                                    self.active_run['user_position'],interrupted_answer(partial))
                            SessionConversation(adapter).system(side['side_id'], message_text)
                            data = {'message': message_text, 'partial_answer': partial}
                    except Exception as error:
                        kind, data = 'error', {'message': f'侧栏记录保存失败：{type(error).__name__}'}
                    finally:
                        self.active_run = None
                    self.parent._publish('side_' + kind, data, parent_session_id, run_id)

        try:
            result = self.parent.runner(message, repository=adapter, session_id=side['side_id'],
                                        thread_id=side['thread_id'], emit=emit, reference_context=context)
            if not terminal:
                if isinstance(result, dict) and result.get('error'):
                    emit('error', {'message': result['error']})
                elif isinstance(result, dict) and result.get('answer'):
                    emit('done', result)
                else:
                    emit('error', {'message': '侧栏没有返回有效回答'})
        except Exception as error:
            emit('error', {'message': error_message(error)})

    def wait_idle(self, timeout=10):
        if self.thread:
            self.thread.join(timeout)
        return self.active_run is None
