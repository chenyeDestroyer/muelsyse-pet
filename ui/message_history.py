"""独立消息卡片与滚动容器，不重新绘制整份聊天来追加流式文本。"""

import math
import re
from PySide6.QtCore import QDateTime, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QFontMetricsF, QTextDocument, QTextOption
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget
from ui.chat_style import DOCUMENT_STYLE


class MessageText(QTextBrowser):
    def __init__(self):
        super().__init__()
        self.setObjectName('messageText')
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setReadOnly(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        font = QFont(self.font())
        font.setPointSize(11)
        font.setWeight(QFont.Weight.Normal)
        self.setFont(font)
        self.document().setDocumentMargin(0)
        self.document().setDefaultStyleSheet(DOCUMENT_STYLE)
        option = self.document().defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDefaultTextOption(option)
        # 不在 documentSizeChanged 回调里修改同一份文档尺寸：
        # Qt 正在排版时重入会导致原生控件不稳定，统一在更新/resize 后测量。
        self._measuring = False

    def set_body(self, text, markdown=False):
        if markdown:
            # GitHub 方言启用表格；同时禁用模型回答中的原始 HTML。
            features = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML
            draft = QTextDocument()
            draft.setDefaultFont(self.font())
            draft.setMarkdown(text, features)
            safe_html = draft.toHtml()
            # Qt 的 HTML 带有内联字重/字号；统一正文与强调层级，避免样式来回跳。
            safe_html = re.sub(r'font-weight:\s*700', 'font-weight:600', safe_html)
            for size, points in (('xx-large', 17), ('x-large', 15), ('large', 12)):
                safe_html = safe_html.replace(f'font-size:{size}', f'font-size:{points}pt')
            # 只装饰 Qt 已解析过的安全 HTML，用一个容器包住连续代码行。
            safe_html = re.sub(r'((?:<pre\b[^>]*>.*?</pre>\s*)+)',
                               lambda match: '<table border="0" bgcolor="#f3f5f7" cellpadding="12" cellspacing="0" width="100%"><tr><td>' + match.group(0) + '</td></tr></table>',
                               safe_html, flags=re.DOTALL)
            safe_html = safe_html.replace('cellpadding="4"', 'cellpadding="8"')
            safe_html = safe_html.replace('<table border="1"', '<table width="100%" border="1"')
            self.setHtml(safe_html)
        else:
            self.setPlainText(text)
        self._fit_height()

    def _fit_height(self, *args):
        if self._measuring:
            return
        self._measuring = True
        width = max(40, self.viewport().width())
        if self.document().textWidth() != width:
            self.document().setTextWidth(width)
        extra = self.horizontalScrollBar().sizeHint().height() if self.horizontalScrollBar().isVisible() else 0
        height = max(26, math.ceil(self.document().size().height()) + 4 + extra)
        if self.height() != height:
            self.setFixedHeight(height)
        self._measuring = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()


class MessageCard(QWidget):
    def __init__(self, role, text):
        super().__init__()
        self.role = role
        self.text = text
        self.timestamp = QDateTime.currentDateTime()
        self.finished = False
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_body)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame = QFrame()
        self.frame.setObjectName('userCard' if role == '你' else 'systemCard' if role == '系统' else 'assistantCard')
        inner = QVBoxLayout(self.frame)
        if role == '你':
            inner.setContentsMargins(20, 15, 20, 14)
        else:
            inner.setContentsMargins(12, 12, 12, 12)
        inner.setSpacing(8)
        if role != '你':
            caption = QLabel(role)
            caption.setObjectName('systemCaption' if role == '系统' else 'messageCaption')
            inner.addWidget(caption)
        self.body = MessageText()
        inner.addWidget(self.body)
        if role == '你':
            outer.addStretch()
        outer.addWidget(self.frame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_body(text)

    def set_body(self, text, finished=False):
        self.text = text
        self.finished = finished
        if finished or self.role in ('你', '系统'):
            self._render_timer.stop()
            self._render_body()
        elif not self._render_timer.isActive():
            # 逐片段接收、每60ms渲染一次；完整原文保留，流式过程也显示 Markdown。
            self._render_timer.start(60)

    def _render_body(self):
        self.body.set_body(self.text, markdown=self.role not in ('你', '系统'))
        self._fit_user_width()

    def _fit_user_width(self):
        if self.role == '你':
            limit = max(60, min(660, int(self.width() * 0.82)))
            metrics = QFontMetricsF(self.body.font())
            natural = max((metrics.horizontalAdvance(line) for line in self.text.splitlines()), default=0) + 44
            self.frame.setFixedWidth(min(limit, max(76, math.ceil(natural))))

    def resizeEvent(self, event):
        self._fit_user_width()
        super().resizeEvent(event)


class MessageHistory(QScrollArea):
    follow_changed = Signal(bool)
    question_visible = Signal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName('messageHistory')
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas = QWidget()
        self.canvas.setObjectName('messageCanvas')
        row = QHBoxLayout(self.canvas)
        row.setContentsMargins(18, 22, 24, 22)
        row.addStretch()
        self.column = QWidget()
        self.column.setObjectName('messageColumn')
        self.column.setMaximumWidth(820)
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.column_layout = QVBoxLayout(self.column)
        self.column_layout.setContentsMargins(0, 0, 0, 0)
        self.column_layout.setSpacing(24)
        self.column_layout.addStretch()
        row.addWidget(self.column, 1)
        row.addStretch()
        self.setWidget(self.canvas)
        self.cards = []
        self._follow = True
        self._scrolling = False
        # 定时器跟随容器的生命周期；窗口销毁后不会留下全局 singleShot 回调。
        self._follow_timer = QTimer(self)
        self._follow_timer.setSingleShot(True)
        self._follow_timer.timeout.connect(self._follow_bottom)
        self.verticalScrollBar().valueChanged.connect(self._scroll_changed)
        self.verticalScrollBar().rangeChanged.connect(self._range_changed)

    def add_message(self, role, text, finished=False):
        card = MessageCard(role, text)
        card.set_body(text, finished)
        self.column_layout.insertWidget(self.column_layout.count() - 1, card)
        self.cards.append(card)
        self._schedule_follow()
        return len(self.cards) - 1

    def clear(self):
        self._follow_timer.stop()
        for card in self.cards:
            self.column_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []
        self._follow = True
        self.follow_changed.emit(True)

    def update_last(self, text, finished=False):
        self.cards[-1].set_body(text, finished)
        self._schedule_follow()

    def toPlainText(self):
        return '\n\n'.join(card.role + '：' + card.body.toPlainText() for card in self.cards)

    def _schedule_follow(self):
        if self._follow:
            self._follow_timer.start(0)

    def _follow_bottom(self):
        if self._follow:
            self._scrolling = True
            self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
            self._scrolling = False
            self._mark_question()

    def _range_changed(self, minimum, maximum):
        self._follow_bottom()

    def _scroll_changed(self, value):
        if not self._scrolling:
            self._follow = value >= self.verticalScrollBar().maximum() - 36
            self.follow_changed.emit(self._follow)
        self._mark_question()

    def _mark_question(self):
        position = self.verticalScrollBar().value() + 50
        selected = None
        for index, card in enumerate(self.cards):
            if card.role == '你':
                top = card.mapTo(self.canvas, QPoint(0, 0)).y()
                if top <= position or selected is None:
                    selected = index
        if selected is not None:
            self.question_visible.emit(selected)

    def jump_to(self, message_index):
        if not 0 <= message_index < len(self.cards):
            return
        self._follow = False
        self.follow_changed.emit(False)
        self.canvas.layout().activate()
        card = self.cards[message_index]
        self._scrolling = True
        self.verticalScrollBar().setValue(max(0, card.mapTo(self.canvas, QPoint(0, 0)).y() - 22))
        self._scrolling = False
        self.question_visible.emit(message_index)

    def scroll_to_bottom(self):
        self._follow = True
        self.follow_changed.emit(True)
        self._follow_bottom()
        self._schedule_follow()
