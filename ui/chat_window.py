"""聊天界面组装与信号协调，模型和业务功能仍由原来的客户端负责。"""

import os
from companion_harness import store_backend as storage
from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QPushButton, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget
from model_client import ModelClient, DB_PATH
from session_repository import configured_repository
from session_memory import topic_preview
from ui.chat_composer import ChatInput
from ui.chat_style import CHAT_STYLE
from ui.chat_timeline import QuestionTimeline
from ui.message_history import MessageHistory
from ui.session_sidebar import SessionSidebar


class ChatWindow(QDialog):
    request_started = Signal()

    def __init__(self, parent, repository=None):
        super().__init__(parent)
        self.setObjectName('chatWindow')
        self.setWindowTitle('缪尔赛思 · 学习陪伴')
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.resize(1180, 780)
        self.setMinimumSize(620, 500)
        self.setStyleSheet(CHAT_STYLE)
        self.repository = repository or configured_repository()
        initial = self.repository.ensure_default()
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.session_sidebar = SessionSidebar()
        root.addWidget(self.session_sidebar)
        content = QWidget()
        root.addWidget(content, 1)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 16)
        layout.setSpacing(0)

        header = QWidget()
        header.setObjectName('chatHeader')
        header_row = QHBoxLayout(header)
        header_row.setContentsMargins(28, 17, 26, 17)
        self.session_toggle = QPushButton('会话')
        self.session_toggle.setObjectName('sessionToggle')
        self.session_toggle.setToolTip('展开或收起会话栏')
        self.session_toggle.clicked.connect(self.toggle_sidebar)
        header_row.addWidget(self.session_toggle)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        title = QLabel('缪尔赛思')
        title.setObjectName('chatTitle')
        self.subtitle = QLabel('学习陪伴  /  本次对话')
        self.subtitle.setObjectName('chatSubtitle')
        self.subtitle.setMaximumWidth(260)
        titles.addWidget(title)
        titles.addWidget(self.subtitle)
        header_row.addLayout(titles)
        header_row.addStretch()
        self.status = QLabel('●  就绪')
        self.status.setObjectName('chatStatus')
        self.status.setMaximumWidth(230)
        self.copy_button = QPushButton('复制回答')
        self.copy_button.setObjectName('copyButton')
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self.copy_reply)
        header_row.addWidget(self.status)
        header_row.addSpacing(12)
        header_row.addWidget(self.copy_button)
        layout.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 12, 0)
        body.setSpacing(0)
        self.timeline = QuestionTimeline()
        self.history = MessageHistory()
        self.timeline.activated.connect(self.history.jump_to)
        self.history.question_visible.connect(self.timeline.set_active)
        body.addWidget(self.timeline)
        body.addWidget(self.history, 1)
        layout.addLayout(body, 1)

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(90, 0, 28, 6)
        bottom_row.addStretch()
        self.bottom_button = QPushButton('↓  回到底部')
        self.bottom_button.setObjectName('bottomButton')
        self.bottom_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bottom_button.setVisible(False)
        self.bottom_button.clicked.connect(self.history.scroll_to_bottom)
        self.history.follow_changed.connect(self.update_bottom_button)
        bottom_row.addWidget(self.bottom_button)
        bottom_row.addStretch()
        layout.addLayout(bottom_row)

        composer_row = QHBoxLayout()
        composer_row.setContentsMargins(108, 0, 38, 0)
        composer_row.addStretch()
        composer = QFrame()
        composer.setObjectName('composer')
        composer.setMaximumWidth(820)
        composer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(17, 12, 17, 12)
        composer_layout.setSpacing(6)
        self.input = ChatInput()
        composer_layout.addWidget(self.input)
        actions = QHBoxLayout()
        hint = QLabel('Enter 发送 · Shift+Enter 换行')
        hint.setObjectName('inputHint')
        actions.addWidget(hint)
        actions.addStretch()
        self.send_button = QPushButton('↑')
        self.send_button.setObjectName('sendButton')
        self.send_button.setFixedSize(34, 34)
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setToolTip('发送消息（Enter）')
        self.send_button.setAccessibleName('发送消息')
        actions.addWidget(self.send_button)
        composer_layout.addLayout(actions)
        composer_row.addWidget(composer, 1)
        composer_row.addStretch()
        layout.addLayout(composer_row)

        self.messages = []
        self.send_button.clicked.connect(self.send_message)
        self.input.returnPressed.connect(self.send_message)
        self.client = ModelClient(self)
        self.client.succeeded.connect(self.show_reply)
        self.client.chunk_received.connect(self.show_chunk)
        self.client.failed.connect(self.show_error)
        self.client.task_progress.connect(self.show_task_progress)
        self.client.sessions_changed.connect(self.refresh_sessions)
        self.session_sidebar.selected.connect(self.switch_session)
        self.session_sidebar.new_requested.connect(self.new_session)
        self.session_sidebar.rename_requested.connect(self.rename_session)
        self.session_sidebar.memory_requested.connect(self.show_memory)
        self.current_task_label = ''
        self.reply_started = False
        self.session_id = None
        self.switch_session(initial['session_id'])

    def send_message(self):
        message = self.input.text()
        if not message.strip() or not self.send_button.isEnabled():
            return
        self.messages.append(('你', message))
        index = self.history.add_message('你', message, finished=True)
        self.timeline.add_question(index, message, self.history.cards[index].timestamp)
        self.history.scroll_to_bottom()
        self.input.clear()
        if not self.save_transcript():
            self.show_error('会话保存失败，请检查会话数据库目录和写入权限。')
            return
        self.refresh_sessions()
        self.input.setEnabled(False)
        self.send_button.setEnabled(False)
        self.session_sidebar.set_busy(True)
        self.status.setText('●  思考中…')
        self.current_task_label = ''
        self.reply_started = False
        self.request_started.emit()
        self.client.ask(message)

    def show_chunk(self, text):
        if not self.reply_started:
            self.reply_started = True
            self.status.setText('●  ' + (self.current_task_label or '回答中…'))
            self.messages.append(('缪尔赛思', ''))
            self.history.add_message('缪尔赛思', '')
        role, previous = self.messages[-1]
        self.messages[-1] = (role, previous + text)
        self.history.update_last(previous + text)

    def show_reply(self, reply):
        if not self.reply_started:
            self.show_chunk(reply)
        self.render_history()
        self.copy_button.setEnabled(True)
        self.finish_request()
        if not self.save_transcript():
            self.status.setText('●  回答已完成，会话暂未保存')
        self.refresh_sessions()

    def show_error(self, error):
        if self.reply_started:
            self.messages.append(('系统', '本次回答中断，上方内容不完整。'))
        self.messages.append(('系统', error))
        self.render_history()
        self.finish_request(error=True)
        self.save_transcript()

    def render_history(self):
        # 已有卡片原地更新，不重建整个滚动区域或时间导航。
        for index, (role, text) in enumerate(self.messages):
            if index >= len(self.history.cards):
                self.history.add_message(role, text, finished=True)
            else:
                card = self.history.cards[index]
                if card.text != text or not card.finished:
                    card.set_body(text, finished=True)
        self.history._schedule_follow()

    def copy_reply(self):
        for role, text in reversed(self.messages):
            if role == '缪尔赛思' and text:
                QApplication.clipboard().setText(text)
                break

    def finish_request(self, error=False):
        self.input.setEnabled(True)
        self.send_button.setEnabled(True)
        self.session_sidebar.set_busy(False)
        self.status.setText('●  请求未完成' if error else '●  就绪')
        self.input.setFocus()

    def update_bottom_button(self, follows):
        self.bottom_button.setVisible(not follows)

    def show_task_progress(self, text):
        self.current_task_label = text
        self.status.setText('●  ' + text)
        self.status.setToolTip(text)

    def save_transcript(self):
        try:
            self.repository.save_transcript(self.session_id, self.messages)
            return True
        except (OSError, *storage.Error):
            return False

    def refresh_sessions(self):
        self.session_sidebar.refresh(self.repository.sessions(), self.session_id)
        title = self.repository.get(self.session_id)['title']
        self.subtitle.setText(title)
        self.subtitle.setToolTip(title)

    def switch_session(self, session_id):
        if not self.send_button.isEnabled() or session_id == self.session_id:
            return
        session = self.repository.get(session_id)
        self.session_id = session_id
        self.client.set_session(self.repository, session_id)
        stored = self.repository.messages(session_id)
        if not stored:
            self.repository.save_transcript(session_id, [('缪尔赛思', '今天想一起学什么？')])
            stored = self.repository.messages(session_id)
        self.history.clear()
        self.timeline.clear()
        self.messages = [(message['role'], message['text']) for message in stored]
        for message in stored:
            index = self.history.add_message(message['role'], message['text'], finished=True)
            card = self.history.cards[index]
            stamp = QDateTime.fromString(message['created_at'], Qt.DateFormat.ISODateWithMs)
            if stamp.isValid():
                card.timestamp = stamp.toLocalTime()
            if message['role'] == '你':
                self.timeline.add_question(index, message['text'], card.timestamp)
        self.reply_started = False
        self.current_task_label = ''
        self.input.clear()
        self.copy_button.setEnabled(any(role == '缪尔赛思' for role, _ in self.messages[1:]))
        self.status.setText('●  就绪')
        self.refresh_sessions()
        self.history.scroll_to_bottom()

    def new_session(self):
        if self.send_button.isEnabled():
            session = self.repository.create()
            self.switch_session(session['session_id'])

    def rename_session(self):
        if not self.send_button.isEnabled():
            return
        session = self.repository.get(self.session_id)
        title, accepted = QInputDialog.getText(self, '会话名称', '给这段聊天起个名字：', text=session['title'])
        if accepted and title.strip():
            self.repository.rename(self.session_id, title)
            self.refresh_sessions()

    def show_memory(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('会话话题 · ' + self.repository.get(self.session_id)['title'])
        dialog.resize(620, 540)
        layout = QVBoxLayout(dialog)
        text = QTextBrowser()
        text.setOpenExternalLinks(False)
        sections = []
        for session in self.repository.sessions():
            content = topic_preview(self.repository, session) or '还没有积累聊天内容。'
            sections.append(('【当前会话】' if session['session_id'] == self.session_id else '【其他会话】') + session['title']
                + '\n' + content)
        text.setPlainText('这里只展示各会话的原话话题摘录；完整对话请打开对应会话查看。\n\n' + '\n\n'.join(sections))
        layout.addWidget(text)
        close = QPushButton('关闭')
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def toggle_sidebar(self):
        self.session_sidebar.setVisible(not self.session_sidebar.isVisible())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'session_sidebar') and self.width() < 900:
            self.session_sidebar.hide()
