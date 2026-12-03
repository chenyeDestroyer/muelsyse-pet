"""多行输入：Enter 发送，Shift+Enter 换行，兼容前几课的 text/setText。"""

import math
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPlainTextEdit


class ChatInput(QPlainTextEdit):
    returnPressed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName('chatInput')
        self.setPlaceholderText('发消息，或一起聊聊今天的学习…')
        self.setTabChangesFocus(True)
        self.setMinimumHeight(48)
        self.setMaximumHeight(140)
        self._resizing_input = False
        self.textChanged.connect(self._resize_input)
        self._resize_input()

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)

    def _resize_input(self):
        if self._resizing_input:
            return
        self._resizing_input = True
        lines = max(1, self.document().documentLayout().documentSize().height())
        self.setFixedHeight(min(140, max(48, math.ceil(lines * self.fontMetrics().lineSpacing()) + 12)))
        self._resizing_input = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_input()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)
