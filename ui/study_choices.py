"""学习选项接在当前气泡旁；提问正文仍由气泡自己的播放器显示。"""
import json
from companion_harness import store_backend as storage
from PySide6.QtCore import Qt, QTimer, QEvent
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QScrollArea, QWidget


class StudyChoices(QFrame):
    def __init__(self, pet):
        super().__init__(pet, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.pet = pet
        self.signature = None
        self.setObjectName('studyChoices')
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(300)
        self.apply_theme({})
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.layout_ = QVBoxLayout(self.content)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(6)
        self.scroll.setWidget(self.content)
        outer.addWidget(self.scroll)
        # 跟随动作排到当前布局事件之后；由面板持有计时器，销毁时自动取消。
        self._anchor_timer = QTimer(self)
        self._anchor_timer.setSingleShot(True)
        self._anchor_timer.timeout.connect(self._follow_anchor)
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self.sync)
        chat = pet.chat
        chat.client.succeeded.connect(lambda _: self.sync())
        chat.client.failed.connect(lambda _: self.sync())
        chat.request_started.connect(self.hide)
        if hasattr(chat, 'snapshot_loaded'):
            chat.snapshot_loaded.connect(lambda _: self.sync())
        if hasattr(chat.client, 'settings_changed'):
            chat.client.settings_changed.connect(self.apply_theme)
        pet.installEventFilter(self)
        bubble = getattr(pet, 'bubble', None)
        if bubble is not None:
            bubble.installEventFilter(self)
        self._sync_timer.start(0)

    def apply_theme(self, settings):
        codex = settings.get('theme') == 'codex'
        background, border, text, pale, hover = (
            '#ffffff', '#e4e8f0', '#303b50', '#eaf2ff', '#dce9fd') if codex else (
            '#f6faf7', '#d6e3dc', '#293b32', '#e9f0eb', '#dce8e0')
        self.setStyleSheet(
            f'QFrame#studyChoices {{background:{background};border:1px solid {border};border-radius:12px;}}'
            'QScrollArea, QScrollArea > QWidget > QWidget {background:transparent;border:0;}'
            f'QLabel {{background:transparent;border:0;color:{text};}}'
            f'QPushButton {{background:{pale};color:{text};border:0;border-radius:8px;'
            'padding:10px;text-align:left;}'
            f'QPushButton:hover {{background:{hover};}}')

    def eventFilter(self, watched, event):
        if watched is self.pet and event.type() == QEvent.Type.Hide:
            self.hide()
        elif watched is self.pet and event.type() == QEvent.Type.Show:
            self._sync_timer.start(0)
        elif watched is getattr(self.pet, 'bubble', None) and event.type() in (
                QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide):
            # 正文逐字增加时气泡会变高；选项只跟着移动，不控制它的播放速度。
            self._anchor_timer.start(0)
        return super().eventFilter(watched, event)

    def _follow_anchor(self):
        if self.isVisible():
            self.reposition()

    def sync(self):
        runtime = self.pet.runtime
        if runtime is None or not self.pet.isVisible():
            self.hide()
            return
        try:
            snapshot = runtime.snapshot()
            session_id = snapshot['active_session_id']
            view = runtime.study_view(session_id)
        except (KeyError, ValueError, OSError, *storage.Error):
            self.hide()
            return
        if snapshot['busy'] or snapshot.get('side', {}).get('busy') or not view['question']:
            self.hide()
            return
        plan, question = view['plan'], view['question']
        self.apply_theme(snapshot.get('settings') or {})
        signature = (session_id, plan['plan_id'], plan['revision'])
        if signature != self.signature:
            self.signature = signature
            while self.layout_.count():
                self.layout_.takeAt(0).widget().deleteLater()
            # 题干保存在结构化问题中，正文气泡已经负责显示；这里仅放选项。
            for i, value in enumerate(question['options']):
                button = QPushButton(f'{chr(65 + i)} · {value}')
                button.setToolTip(value)
                button.setAccessibleName(button.text())
                label = QLabel(button.text())
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                label.setStyleSheet('background:transparent;border:0;padding:0;')
                button.setText('')
                button_layout = QVBoxLayout(button)
                button_layout.setContentsMargins(10, 10, 10, 10)
                button_layout.addWidget(label)
                button.setMinimumHeight(max(label.fontMetrics().height(),
                                            label.heightForWidth(self.width() - 40)) + 20)
                button.clicked.connect(lambda checked=False, value=value, sig=signature: self.choose(value, sig))
                self.layout_.addWidget(button)
            custom = QPushButton('我想自己输入 ↗')
            custom.clicked.connect(lambda: self.pet.open_chat_from_orb())
            self.layout_.addWidget(custom)
        self.content.adjustSize()
        area = self.pet.screen().availableGeometry()
        self.setFixedHeight(min(self.content.sizeHint().height() + 18, area.height()))
        self.reposition()
        self.show()

    def choose(self, value, signature):
        session_id, plan_id, revision = signature
        runtime = self.pet.runtime
        runtime.refresh_selection()
        if runtime.active_session_id != session_id:
            self.sync()
            return
        try:
            snapshot = runtime.snapshot()
            view = runtime.study_view(session_id)
            plan, question = view.get('plan'), view.get('question')
            if (snapshot.get('busy') or snapshot.get('side', {}).get('busy')
                    or not plan or not question or plan.get('plan_id') != plan_id
                    or plan.get('revision') != revision or value not in question['options']):
                self.sync()
                return
            message = '/plan-answer ' + json.dumps({'plan_id': plan_id, 'revision': revision,
                                                    'value': value}, ensure_ascii=False)
            # 选项不携带输入条里的附件，也不清除尚未发送的文字草稿。
            self.pet.chat.client.ask(message, session_id=session_id)
            self.hide()
        except (ValueError, RuntimeError, KeyError, OSError, *storage.Error) as error:
            self.pet.composer.set_error(str(error))
            self.pet.open_chat_from_orb()
            self.sync()

    def reposition(self):
        anchor = self.pet.companion_geometry()
        screen = self.pet.screen().availableGeometry()
        bubble = getattr(self.pet, 'bubble', None)
        if (bubble is not None and bubble.isVisible() and self.signature
                and bubble.session_id == self.signature[0]):
            anchor = bubble.frameGeometry()
            if hasattr(bubble, 'card_rect'):
                card = bubble.card_rect().toRect()
                card.moveTopLeft(bubble.mapToGlobal(card.topLeft()))
                anchor = card
            screen = bubble.screen().availableGeometry()
            candidates = [(anchor.left(), anchor.bottom() + 8),
                          (anchor.left(), anchor.top() - self.height() - 8),
                          (anchor.right() + 8, anchor.top()),
                          (anchor.left() - self.width() - 8, anchor.top())]
        else:
            # 重开应用时可能只有待回答问题，没有旧气泡；仍允许在小人旁继续答。
            candidates = [(anchor.left() - self.width() - 12, anchor.top()),
                          (anchor.right() + 12, anchor.top())]
        w, h = self.width(), self.height()
        chosen = next((p for p in candidates if screen.left() <= p[0] and p[0] + w - 1 <= screen.right()
                       and screen.top() <= p[1] and p[1] + h - 1 <= screen.bottom()), candidates[0])
        x, y = chosen
        self.move(max(screen.left(), min(x, screen.right() - w + 1)),
                  max(screen.top(), min(y, screen.bottom() - h + 1)))
