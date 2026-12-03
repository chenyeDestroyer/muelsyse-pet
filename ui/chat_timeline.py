"""本次窗口中每条提问的时间导航，悬停预览、点击发送消息索引。"""

import html
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget


class QuestionTimeline(QScrollArea):
    activated = Signal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName('questionTimeline')
        self.setFixedWidth(82)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas = QWidget()
        self.canvas.setObjectName('timelineCanvas')
        self.layout = QVBoxLayout(self.canvas)
        self.layout.setContentsMargins(6, 28, 6, 28)
        self.layout.setSpacing(5)
        title = QLabel('提问时间')
        title.setObjectName('timelineTitle')
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.layout.addWidget(title)
        self.layout.addSpacing(12)
        self.layout.addStretch()
        self.setWidget(self.canvas)
        self.entries = []

    def add_question(self, message_index, question, timestamp):
        button = QPushButton('—  ' + timestamp.toString('HH:mm'))
        button.setObjectName('timelineEntry')
        button.setCheckable(True)
        button.setFixedHeight(30)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAccessibleName('跳到提问：' + question)
        preview = html.escape(question).replace('\n', '<br>')
        button.setToolTip(f'<table width="300"><tr><td><b>{timestamp.toString("yyyy-MM-dd HH:mm:ss")}</b><br>{preview}</td></tr></table>')
        button.setProperty('message_index', message_index)
        button.clicked.connect(self.activate_question)
        self.layout.insertWidget(self.layout.count() - 1, button)
        self.entries.append((message_index, button))
        self.set_active(message_index)

    def activate_question(self):
        button = self.sender()
        if button is not None:
            self.activated.emit(button.property('message_index'))

    def clear(self):
        for _, button in self.entries:
            self.layout.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.entries = []

    def set_active(self, message_index):
        for index, button in self.entries:
            button.setChecked(index == message_index)
            if index == message_index:
                self.ensureWidgetVisible(button, 0, 15)
