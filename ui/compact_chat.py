"""桌宠旁的轻量聊天。与网页共用 AppRuntime，不另建模型或会话。"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from ui.chat_composer import ChatInput
from ui.execution_panel import ExecutionPanel
from ui.message_history import MessageHistory
from ui.runtime_bridge import RuntimeClient


class CompactChat(QDialog):
    request_started = Signal()
    open_web = Signal()
    snapshot_loaded = Signal(dict)

    def __init__(self, pet, runtime):
        super().__init__(pet)
        self.pet, self.runtime = pet, runtime
        self.repository = runtime.repository
        self.client = RuntimeClient(runtime, self)
        self.setObjectName('compactChat')
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(380, 490)
        self.setMinimumSize(310, 330)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(9)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName('compactTitle')
        self.web_button = QPushButton('完整聊天 ↗')
        self.web_button.clicked.connect(self.open_web.emit)
        header.addWidget(self.title, 1)
        header.addWidget(self.web_button)
        layout.addLayout(header)
        self.status = QLabel('就绪')
        self.status.setObjectName('compactStatus')
        layout.addWidget(self.status)
        self.history = MessageHistory()
        self.history.column_layout.setSpacing(12)
        self.history.canvas.layout().setContentsMargins(2, 6, 2, 8)
        layout.addWidget(self.history, 1)
        self.execution = ExecutionPanel()
        layout.addWidget(self.execution)
        self.input = ChatInput()
        self.input.setPlaceholderText('和我聊聊…  Shift+Enter 换行')
        self.input.setMaximumHeight(90)
        self.input.returnPressed.connect(self.send_message)
        layout.addWidget(self.input)
        footer = QHBoxLayout()
        self.hint = QLabel('本机同步 · 与网页共用会话')
        self.hint.setObjectName('compactHint')
        self.send_button = QPushButton('发送 ↑')
        self.send_button.setObjectName('compactSend')
        self.send_button.clicked.connect(self.send_message)
        footer.addWidget(self.hint, 1)
        footer.addWidget(self.send_button)
        layout.addLayout(footer)
        self._answer = ''
        self._stream_index = None
        self._submitting = False
        self.client.request_started.connect(self._start)
        self.client.chunk_received.connect(self._chunk)
        self.client.succeeded.connect(self._done)
        self.client.failed.connect(self._error)
        self.client.task_progress.connect(self.status.setText)
        self.client.trace_received.connect(self.execution.append)
        self.client.sessions_changed.connect(self.refresh)
        self.client.settings_changed.connect(self.apply_theme)
        self.client.event_received.connect(self._input_event)
        self.apply_theme(runtime.snapshot().get('settings') or {})
        self.refresh()

    @property
    def session_id(self):
        return self.runtime.active_session_id

    @staticmethod
    def _history_text(row):
        """旧历史窗显示附件标记；不把文件全文重新塞入消息正文。"""
        labels = []
        if row.get('image_ref'):
            labels.append('图片：1 张')
        for file in row.get('attachments', []):
            labels.append(f"文件：{file['name']}（{file['size']} 字节）")
        from study_plan_dialogue import display_input
        text = display_input(row['text']) if row.get('role') == '你' else row['text']
        return text + ('\n\n' + '\n'.join(labels) if labels else '')

    def apply_theme(self, settings):
        character = settings.get('character') or {}
        name = character.get('name') or '缪尔赛思'
        self.title.setText(name)
        self.setWindowTitle(name + ' · 桌边聊天')
        codex = settings.get('theme') == 'codex'
        accent, pale = ('#356fe0', '#eaf2ff') if codex else ('#205b4d', '#e9f0eb')
        self.setStyleSheet('''
            QDialog#compactChat { background:#fafbf9; color:#25342e; }
            QLabel#compactTitle { font-size:15px; font-weight:600; }
            QLabel#compactStatus, QLabel#compactHint { color:#728279; font-size:11px; }
            QPushButton { color:ACCENT; background:transparent; border:0; padding:6px 9px; border-radius:6px; }
            QPushButton:hover { background:PALE; }
            QPushButton#compactSend { color:white; background:ACCENT; }
            QPushButton:disabled { color:#9ba5a0; background:#edf0ed; }
            QScrollArea, QWidget#messageCanvas, QWidget#messageColumn { border:0; background:transparent; }
            QFrame#userCard { background:PALE; border-radius:12px; }
            QFrame#assistantCard { background:transparent; }
            QFrame#systemCard { background:#fff0ed; border-radius:8px; }
            QTextBrowser { background:transparent; color:#26362f; border:0; font-size:13px; }
            QPlainTextEdit { background:white; color:#26362f; border:1px solid #dbe3dd; padding:8px; border-radius:9px; }
            QLabel#messageCaption { color:#6f8176; font-size:10px; }
            QFrame#executionPanel { border-top:1px solid #e1e7e2; }
        '''.replace('ACCENT', accent).replace('PALE', pale))

    def refresh(self):
        # 一次快照包含历史、运行中的正文和事件位置，避免切换时混入旧片段。
        data = self.runtime.snapshot()
        self.client.discard_through(data['event_cursor'])
        self.apply_theme(data.get('settings') or {})
        self.history.clear()
        name = (data.get('settings', {}).get('character') or {}).get('name', '缪尔赛思')
        for row in data.get('messages', []):
            role = row['role'] if row['role'] in ('你', '系统') else name
            self.history.add_message(role, self._history_text(row), finished=True)
        expanded = self.execution.toggle.isChecked()
        self.execution.reset(data.get('trace', []))
        self.execution.toggle.setChecked(expanded)
        self._stream_index = None
        self._answer = ''
        run = data.get('active_run') or {}
        if run.get('session_id') == data['active_session_id']:
            self._answer = run.get('partial_answer', '')
            if self._answer:
                self._stream_index = self.history.add_message(name, self._answer)
            self.status.setText('正在执行…')
        elif data['busy']:
            self.status.setText('另一个会话正在执行，请稍候')
        else:
            self.status.setText('就绪')
        self._busy(data['busy'])
        self.snapshot_loaded.emit(data)

    def send_message(self):
        message = self.input.text()
        if not message.strip() or self._submitting:
            return
        self._submitting = True
        try:
            self.client.ask(message)
        except (ValueError, RuntimeError, KeyError) as error:
            self.status.setText(str(error))
            return
        finally:
            self._submitting = False
        if self.input.text() == message:
            self.input.clear()

    def _input_event(self, event):
        if event.get('session_id') != self.session_id or not event.get('type', '').startswith('input_'):
            return
        labels = {'pending':'输入已接收，正在判断用途', 'queued':'输入已排队', 'steer':'正在调整当前任务',
                  'held':'待办已保留，请在完整聊天中继续队列', 'blocked':'输入暂未执行，已保留在完整聊天中',
                  'cancelled':'已取消待办'}
        text = labels.get((event.get('data') or {}).get('state'))
        if text:
            self.status.setText(text)

    def _start(self):
        self._answer = ''
        self._stream_index = None
        self.execution.reset()
        self.history.clear()
        for row in self.repository.messages(self.session_id):
            role = row['role'] if row['role'] in ('你', '系统') else self.title.text()
            self.history.add_message(role, self._history_text(row), finished=True)
        self._busy(True)
        self.status.setText('正在规划…')
        self.request_started.emit()

    def _chunk(self, text):
        self._answer += text
        if self._stream_index is None:
            self._stream_index = self.history.add_message(self.title.text(), '')
        self.history.update_last(self._answer)

    def _done(self, answer):
        self._answer = answer
        if self._stream_index is not None:
            self.history.update_last(answer, finished=True)
        self._busy(False)
        self.status.setText('已完成')

    def _error(self, error):
        self._busy(False)
        self.history.add_message('系统', error, finished=True)
        self.status.setText('这次没有完成')

    def _busy(self, busy):
        self.input.setEnabled(True)
        self.send_button.setEnabled(not self._submitting)
        self.input.setPlaceholderText('可补充输入，助手会判断用途' if busy else '和我聊聊…  Shift+Enter 换行')

    def show_trace(self):
        self.show()
        self.reposition()
        self.execution.toggle.setChecked(True)
        self.raise_()

    def reposition(self):
        pet = self.pet.companion_geometry() if hasattr(self.pet, 'companion_geometry') else self.pet.frameGeometry()
        screen = QGuiApplication.screenAt(pet.center()) or self.pet.screen()
        area = screen.availableGeometry().adjusted(8, 8, -8, -8)
        # 优先角色左侧，不够再放右侧；始终限制在可用屏幕内。
        x = pet.left() - self.width() - 12
        if x < area.left():
            x = pet.right() + 12
        x = max(area.left(), min(x, area.right() - self.width() + 1))
        y = max(area.top(), min(pet.bottom() - self.height(), area.bottom() - self.height() + 1))
        self.move(x, y)

    def dispose(self):
        self.client.close()
        self.close()
