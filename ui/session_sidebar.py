"""会话侧栏只发出用户操作信号，存储与模型不放进这个控件。"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget


class SessionSidebar(QWidget):
    selected = Signal(str)
    new_requested = Signal()
    rename_requested = Signal()
    memory_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName('sessionSidebar')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(214)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 23, 14, 18)
        layout.setSpacing(12)
        title = QLabel('一起积累的小事')
        title.setObjectName('sessionHeading')
        layout.addWidget(title)
        self.new_button = QPushButton('＋  新会话')
        self.new_button.setObjectName('newSessionButton')
        self.new_button.clicked.connect(self.new_requested)
        layout.addWidget(self.new_button)
        label = QLabel('会话')
        label.setObjectName('chatSubtitle')
        layout.addWidget(label)
        self.list = QListWidget()
        self.list.setObjectName('sessionList')
        self.list.currentItemChanged.connect(self._selected)
        layout.addWidget(self.list, 1)
        self.rename_button = QPushButton('重命名')
        self.rename_button.clicked.connect(self.rename_requested)
        layout.addWidget(self.rename_button)
        self.memory_button = QPushButton('查看记忆摘要')
        self.memory_button.clicked.connect(self.memory_requested)
        layout.addWidget(self.memory_button)

    def refresh(self, sessions, active_id):
        self.list.blockSignals(True)
        self.list.clear()
        for session in sessions:
            item = QListWidgetItem(session['title'])
            item.setData(Qt.ItemDataRole.UserRole, session['session_id'])
            item.setToolTip(session['title'] + '\n' + (session['summary'] or '摘要随聊天逐步积累'))
            self.list.addItem(item)
            if session['session_id'] == active_id:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)

    def _selected(self, current, previous):
        if current is not None:
            self.selected.emit(current.data(Qt.ItemDataRole.UserRole))

    def set_busy(self, busy):
        for widget in (self.list, self.new_button, self.rename_button, self.memory_button):
            widget.setEnabled(not busy)
