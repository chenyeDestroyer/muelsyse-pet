"""输入条附件缩略行：只展示内存草稿，点击 × 请求外层删除。"""
from io import BytesIO
from pathlib import Path
from PIL import Image

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QScrollArea,
                               QToolButton, QVBoxLayout, QWidget)


class AttachmentCard(QFrame):
    remove_requested = Signal(str)

    def __init__(self, item, parent=None):
        super().__init__(parent)
        self.item = item
        self.setObjectName('petAttachmentCard')
        self.setFixedSize(88 if item.kind == 'image' else 172, 72)
        self.setToolTip(item.name)
        self.remove_button = QToolButton(self)
        self.remove_button.setObjectName('petAttachmentRemove')
        self.remove_button.setText('×')
        self.remove_button.setFixedSize(20, 20)
        self.remove_button.setToolTip('移除此附件')
        self.remove_button.setAccessibleName(f'移除 {item.name}')
        self.remove_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(item.id))
        if item.kind == 'image':
            self.preview = QLabel(self)
            self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.preview.setGeometry(4, 4, 80, 64)
            pixmap = QPixmap()
            pixmap.loadFromData(item.data)
            if pixmap.isNull():
                # 个别 Qt 安装缺少 WebP 插件；Pillow 已被草稿校验使用，可作缩略图回退。
                with Image.open(BytesIO(item.data)) as original:
                    thumbnail = original.convert('RGBA')
                    thumbnail.thumbnail((80, 64))
                    raw = thumbnail.tobytes()
                    qimage = QImage(raw, thumbnail.width, thumbnail.height, thumbnail.width * 4,
                                    QImage.Format.Format_RGBA8888).copy()
                    pixmap = QPixmap.fromImage(qimage)
            self.preview.setPixmap(pixmap.scaled(80, 64, Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
        else:
            row = QHBoxLayout(self)
            row.setContentsMargins(10, 12, 26, 10)
            icon = QLabel(self)
            icon.setObjectName('petAttachmentFileIcon')
            icon.setFixedWidth(25)
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            file_icon = QPixmap(24, 28)
            file_icon.fill(Qt.GlobalColor.transparent)
            painter = QPainter(file_icon)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor('#70817a'), 1.6, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            outline = QPainterPath()
            outline.moveTo(5, 2)
            outline.lineTo(14, 2)
            outline.lineTo(20, 8)
            outline.lineTo(20, 26)
            outline.lineTo(5, 26)
            outline.closeSubpath()
            painter.drawPath(outline)
            painter.drawLine(14, 2, 14, 8)
            painter.drawLine(14, 8, 20, 8)
            painter.drawLine(9, 14, 16, 14)
            painter.drawLine(9, 19, 16, 19)
            painter.end()
            icon.setPixmap(file_icon)
            labels = QVBoxLayout()
            labels.setSpacing(4)
            title = QLabel(self)
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setText(title.fontMetrics().elidedText(item.name, Qt.TextElideMode.ElideRight, 96))
            title.setToolTip(item.name)
            suffix = QLabel(Path(item.name).suffix.lstrip('.').upper() or 'TXT', self)
            suffix.setObjectName('petAttachmentSuffix')
            labels.addWidget(title)
            labels.addWidget(suffix)
            row.addWidget(icon)
            row.addLayout(labels, 1)
        self.remove_button.move(self.width() - 22, 2)
        self.remove_button.raise_()


class AttachmentStrip(QScrollArea):
    remove_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('petAttachmentStrip')
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedHeight(82)
        self.setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget(self)
        self.content.setObjectName('petAttachmentContent')
        self.row = QHBoxLayout(self.content)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        self.setWidget(self.content)
        self.cards = []
        self._saved_scroll = 0
        self._restore_scroll_timer = QTimer(self)
        self._restore_scroll_timer.setSingleShot(True)
        self._restore_scroll_timer.timeout.connect(
            lambda: self.horizontalScrollBar().setValue(self._saved_scroll))
        self.hide()

    def set_items(self, items):
        self._saved_scroll = self.horizontalScrollBar().value()
        self._restore_scroll_timer.stop()
        while self.row.count():
            widget = self.row.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.cards = []
        for item in items:
            card = AttachmentCard(item, self.content)
            card.remove_requested.connect(self.remove_requested.emit)
            self.row.addWidget(card)
            self.cards.append(card)
        self.row.activate()
        width = sum(card.width() for card in self.cards) + max(0, len(self.cards) - 1) * 8
        self.content.setFixedSize(max(1, width), 72)
        self.setVisible(bool(self.cards))
        self.horizontalScrollBar().setValue(self._saved_scroll)
        if self.cards:
            self._restore_scroll_timer.start(0)

    def apply_theme(self, codex):
        self.setStyleSheet('''
            QScrollArea#petAttachmentStrip, QWidget#petAttachmentContent { background:transparent; }
            QFrame#petAttachmentCard { background:%s; border:1px solid %s; border-radius:12px; }
            QLabel { border:0; background:transparent; color:#293a33; font-size:12px; }
            QLabel#petAttachmentSuffix { color:#7c8983; font-size:10px; }
            QLabel#petAttachmentFileIcon { color:#70817a; font-size:26px; }
            QToolButton#petAttachmentRemove { border:0; border-radius:10px; color:white;
                background:#38453e; font-size:15px; padding:0; }
            QToolButton#petAttachmentRemove:hover { background:#ab5143; }
            QScrollBar:horizontal { border:0; height:5px; background:transparent; }
            QScrollBar::handle:horizontal { border-radius:2px; background:#c6d1cc; min-width:25px; }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width:0; }
        ''' % ('#ffffff' if codex else '#f6f9f5', '#dce3eb' if codex else '#d2ded7'))

    def wheelEvent(self, event):
        # 滚轮在附件这一排时横向移动，不改变下方输入的光标或正文。
        delta = event.pixelDelta().x() or event.pixelDelta().y()
        if not delta:
            delta = (event.angleDelta().x() or event.angleDelta().y()) / 3
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - int(delta))
        event.accept()

    def hideEvent(self, event):
        self._restore_scroll_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.cards:
            self._restore_scroll_timer.start(0)
