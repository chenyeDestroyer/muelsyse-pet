"""把共享内核的线程事件交给 Qt 主线程，不在网络线程里操作窗口。"""

from PySide6.QtCore import QObject, Signal


class RuntimeClient(QObject):
    event_received = Signal(dict)
    request_started = Signal()
    chunk_received = Signal(str)
    succeeded = Signal(str)
    failed = Signal(str)
    task_progress = Signal(str)
    trace_received = Signal(dict)
    sessions_changed = Signal()
    catalog_changed = Signal(dict)
    settings_changed = Signal(dict)

    def __init__(self, runtime, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self._applied_cursor = 0
        self._disposed = False
        self._submitting = False
        self.event_received.connect(self._receive)
        # emit 可在后台线程调用；连接到本 QObject 的方法会回到 Qt 主线程。
        self._listener = self.event_received.emit
        runtime.add_listener(self._listener)

    def ask(self, text, *, session_id=None, image=None, attachments=None, input_mode='auto', expected_run_id=None):
        # 新输入条将草稿绑定到明确会话；原调用仍默认使用当前会话。
        if self._submitting:
            raise RuntimeError('上一条输入正在接收，请稍候')
        self._submitting = True
        try:
            target = self.runtime.refresh_selection() if session_id is None else session_id
            payload = {'input_mode': input_mode}
            if expected_run_id is not None:
                payload['expected_run_id'] = expected_run_id
            if image is not None:
                payload['image'] = image
            if attachments:
                payload['attachments'] = attachments
            return self.runtime.submit(target, text, **payload)
        finally:
            self._submitting = False

    def close(self):
        self._disposed = True
        self.runtime.remove_listener(self._listener)

    def discard_through(self, cursor):
        """窗口已用快照恢复到此位置；跳过队列里更早的片段，避免重复。"""
        self._applied_cursor = max(self._applied_cursor, int(cursor))

    def _receive(self, event):
        if self._disposed:
            return  # remove_listener 无法撤回已经排入 Qt 队列的通知。
        if event.get('id', 0) <= self._applied_cursor:
            return
        self._applied_cursor = event.get('id', self._applied_cursor)
        kind, data = event['type'], event.get('data') or {}
        if kind == 'settings':
            self.settings_changed.emit(data.get('settings', data))
            return
        if kind == 'session':
            self.sessions_changed.emit()
            return
        if kind == 'catalog':
            # Metadata must not run the full history/stream restoration path.
            self.catalog_changed.emit(data)
            return
        if event.get('session_id') != self.runtime.active_session_id:
            if kind in ('start', 'done', 'error'):
                # 会话正文独立；忙碌锁属于共享内核，别的会话结束也要解锁。
                self.sessions_changed.emit()
            return
        if kind == 'start':
            self.request_started.emit()
        elif kind == 'chunk':
            self.chunk_received.emit(data.get('text', ''))
        elif kind == 'task':
            self.task_progress.emit(data.get('text', ''))
        elif kind == 'trace':
            self.trace_received.emit(data)
        elif kind == 'done':
            self.succeeded.emit(data.get('answer', ''))
            self.sessions_changed.emit()
        elif kind == 'error':
            self.failed.emit(data.get('message', '这次请求没有完成。'))
            self.sessions_changed.emit()
