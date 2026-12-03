"""桌宠旁的精简输入条：文字和附件都先留在内存，不直接调用模型。

submitted 发出“想发送的文字”，是否真正接收由外层控制器决定。
外层接收成功后调用 accept_submission，输入条才会清空原来的草稿。
"""
import math
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QParallelAnimationGroup, QPropertyAnimation,
                           QBuffer, QIODevice, QRect, QRectF, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QGuiApplication, QIcon, QImage, QPainter,
                          QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QMenu,
                               QPlainTextEdit, QToolButton, QVBoxLayout)

from ui.attachment_strip import AttachmentStrip
from ui.composer_attachments import AttachmentDraft, IMAGE_SUFFIXES, MAX_IMAGE_PIXELS
from text_attachments import ALLOWED_SUFFIXES


class ComposerInput(QPlainTextEdit):
    """Enter 发送；Shift+Enter 换行；选中文输入法候选词不会误发送。"""
    returnPressed = Signal()
    composition_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.is_composing = False
        self.setObjectName('petComposerInput')
        self._idle_placeholder = '和我聊聊…'
        self.setPlaceholderText(self._idle_placeholder)
        self.setAccessibleName('聊天输入')
        self.setTabChangesFocus(True)
        self.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.document().setDocumentMargin(0)

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)

    def _update_placeholder(self):
        # 拼音预编辑尚未写入 document，不能只依赖 Qt 的“正文为空”判断。
        self.setPlaceholderText('' if self.hasFocus() or self.is_composing
                                else self._idle_placeholder)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._update_placeholder()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._update_placeholder()

    def inputMethodEvent(self, event):
        composing = bool(event.preeditString())
        changed = composing != self.is_composing
        self.is_composing = composing
        self._update_placeholder()
        super().inputMethodEvent(event)
        if changed:
            self.composition_changed.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.is_composing:
                event.accept()
                return
            if not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.returnPressed.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source):
        """粘贴先分辨本地文件、截图和文字，不把图片假装成普通文本。"""
        owner = self.parentWidget()
        if source.hasUrls():
            paths = [url.toLocalFile() for url in source.urls() if url.isLocalFile()]
            if paths:
                owner.import_files(paths)
                return
        if source.hasImage():
            value = source.imageData()
            image = value.toImage() if isinstance(value, QPixmap) else value
            if isinstance(image, QImage) and not image.isNull():
                owner.import_clipboard_image(image)
                return
        super().insertFromMimeData(source)

    def canInsertFromMimeData(self, source):
        return (source.hasImage() or source.hasText()
                or any(url.isLocalFile() for url in source.urls()))


class ComposerSendButton(QToolButton):
    """自己画上箭头，避免不同字体把箭头画成不同样式。"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.accent = QColor('#356fe0')
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('发送（Enter）')
        self.setAccessibleName('发送消息')

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = QColor(self.accent)
        if not self.isEnabled():
            fill.setAlpha(95)
        elif self.isDown():
            fill = fill.darker(112)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        painter.setPen(QPen(QColor('white'), 1.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(14, 20, 14, 8)
        painter.drawLine(14, 8, 9, 13)
        painter.drawLine(14, 8, 19, 13)


class ComposerAddButton(QToolButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('添加文件和图片')
        self.setAccessibleName('添加文件和图片')

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#e7edeb' if self.underMouse() else '#f0f3f1'))
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        painter.setPen(QPen(QColor('#42534a'), 1.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap))
        painter.drawLine(14, 8, 14, 20)
        painter.drawLine(8, 14, 20, 14)


class PetComposer(QDialog):
    submitted = Signal(str)
    draft_changed = Signal()
    dismissed = Signal()

    WIDTH = 420
    MIN_HEIGHT = 36
    MAX_HEIGHT = 124

    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.setObjectName('petComposer')
        self.setWindowTitle('桌边输入')
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setSizeGripEnabled(False)
        self._busy = False
        self._submitting = False
        self._resizing = False
        self._menu_open = False
        self._dialog_open = False
        self.attachment_draft = AttachmentDraft()
        self._fading_out = False
        self._anchor_geometry = None
        self._screen_area = None
        self.animations = True
        self.background = QColor('#ffffff')
        self.border = QColor('#dbe2df')

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 4, 12, 4)
        self._layout.setSpacing(6)
        self.attachment_strip = AttachmentStrip(self)
        self.attachment_strip.remove_requested.connect(self.remove_attachment)
        self._layout.addWidget(self.attachment_strip)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.input = ComposerInput(self)
        self.input.setFixedHeight(self.input.fontMetrics().lineSpacing() + 4)
        self.add_button = ComposerAddButton(self)
        self.send_button = ComposerSendButton(self)
        row.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignBottom)
        row.addWidget(self.input, 1, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        self._layout.addLayout(row)
        self.error_label = QLabel(self)
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.setObjectName('petComposerError')
        self.error_label.hide()
        self._layout.addWidget(self.error_label)
        self.resize(self.WIDTH, self.MIN_HEIGHT)

        self._transition = QParallelAnimationGroup(self)
        self._fade = QPropertyAnimation(self, b'windowOpacity', self)
        self._expand = QPropertyAnimation(self, b'geometry', self)
        for animation in (self._fade, self._expand):
            animation.setDuration(180)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._transition.addAnimation(animation)
        self._transition.finished.connect(self._transition_finished)
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.timeout.connect(self._focus_if_visible)
        self.input.textChanged.connect(self._draft_updated)
        self.input.composition_changed.connect(self._composition_updated)
        self.input.returnPressed.connect(self.send_message)
        self.send_button.clicked.connect(self.send_message)
        self._attachment_menu = QMenu(self)
        self._attachment_menu.setObjectName('petAttachmentMenu')
        icon = QPixmap(22, 22)
        icon.fill(Qt.GlobalColor.transparent)
        painter = QPainter(icon)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor('#61776b'), 1.4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        folder = QPainterPath()
        folder.moveTo(2, 6)
        folder.lineTo(8, 6)
        folder.lineTo(10, 9)
        folder.lineTo(18, 9)
        folder.lineTo(18, 18)
        folder.lineTo(2, 18)
        folder.closeSubpath()
        painter.drawPath(folder)
        painter.setBrush(QColor('#fbfdfa'))
        painter.drawRoundedRect(QRectF(10, 3, 10, 13), 1.5, 1.5)
        painter.drawLine(13, 7, 17, 7)
        painter.drawLine(13, 10, 17, 10)
        painter.end()
        self.file_action = self._attachment_menu.addAction(QIcon(icon), '文件和图片')
        self.file_action.triggered.connect(self.choose_files)
        self.text_action = self._attachment_menu.addAction('将输入框全文作为 TXT 附件')
        self.text_action.triggered.connect(self.attach_draft_text)
        self._attachment_menu.aboutToShow.connect(lambda: self._set_menu_open(True))
        self._attachment_menu.aboutToHide.connect(lambda: self._set_menu_open(False))
        self.add_button.clicked.connect(self.show_attachment_menu)
        self.apply_settings({})

    @property
    def interaction_active(self):
        """菜单和系统文件选择框打开时，外层悬停控制器应暂缓收起。"""
        return self._menu_open or self._dialog_open

    def _set_menu_open(self, value):
        self._menu_open = bool(value)
        self.draft_changed.emit()

    def show_attachment_menu(self):
        if self._attachment_menu.isVisible():
            self._attachment_menu.hide()
            return
        self.text_action.setEnabled(bool(self.input.text().strip()))
        self.keep_open()
        point = self.add_button.mapToGlobal(self.add_button.rect().topLeft())
        hint = self._attachment_menu.sizeHint()
        point.setY(point.y() - hint.height() - 8)
        self._attachment_menu.popup(point)

    def choose_files(self):
        self.keep_open()
        self._dialog_open = True
        self.draft_changed.emit()
        try:
            extensions = ' '.join('*' + suffix for suffix in sorted(
                set(IMAGE_SUFFIXES) | ALLOWED_SUFFIXES))
            paths, _ = QFileDialog.getOpenFileNames(
                self, '添加文件和图片', '',
                f'图片与文本代码 ({extensions});;所有文件 (*)')
            if paths:
                self.import_files(paths)
        finally:
            self._dialog_open = False
            self.draft_changed.emit()
            if self.isVisible():
                self.input.setFocus(Qt.FocusReason.OtherFocusReason)

    def import_files(self, paths):
        failures = []
        added = False
        for path in paths:
            try:
                self.attachment_draft.add_file(path)
                added = True
            except (ValueError, OSError) as error:
                failures.append(f'{Path(path).name}：{error}')
        if added:
            self._attachments_updated()
        self.set_error('；'.join(failures))

    def import_clipboard_image(self, image):
        if image.width() * image.height() > MAX_IMAGE_PIXELS:
            self.set_error(f'图片不能超过 {MAX_IMAGE_PIXELS // 10_000} 万像素')
            return
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, 'PNG'):
            self.set_error('剪贴板图片无法读取，请尝试保存图片后从加号导入。')
            return
        try:
            self.attachment_draft.add_image(bytes(buffer.data()))
        except ValueError as error:
            self.set_error(str(error))
            return
        self._attachments_updated()
        self.set_error('')

    def attach_draft_text(self):
        text = self.input.text()
        if not text.strip():
            return
        try:
            self.attachment_draft.add_draft_text(text)
        except ValueError as error:
            self.set_error(str(error))
            return
        self.input.clear()
        self._attachments_updated()
        self.set_error('')

    def remove_attachment(self, item_id):
        if self.attachment_draft.remove(item_id):
            self._attachments_updated()
            self.set_error('')

    def _attachments_updated(self):
        self.attachment_strip.set_items(self.attachment_draft.items)
        self._update_send_button()
        self._resize_to_text(force_reanchor=True)
        self.draft_changed.emit()

    def snapshot_draft(self):
        return {'text': self.input.text(), 'items': self.attachment_draft.snapshot()}

    def restore_draft(self, snapshot):
        # 先校验附件再改文字，避免恢复失败损坏现有草稿。
        self.attachment_draft.restore(snapshot.get('items', ()))
        self.input.setText(snapshot.get('text', ''))
        self._attachments_updated()
        self.set_error('')

    def has_draft(self):
        # 保留空格与换行也算草稿；防止鼠标离开时静默删除用户输入。
        return bool(self.input.text() or self.attachment_draft.items)

    def send_message(self):
        message = self.input.text()
        if self._submitting or self.input.is_composing or not (message.strip() or self.attachment_draft.items):
            return
        if self._busy and self.attachment_draft.items:
            self.set_error('带附件的草稿请在当前任务结束后发送。')
            return
        self.set_submitting(True)
        try:
            self.set_error('')
            self.submitted.emit(message)
        finally:
            self.set_submitting(False)

    def accept_submission(self, original_text, original_items=None):
        # 后台接收期间如果用户已经写了下一条，就不要清空下一条。
        if self.input.text() == original_text:
            self.input.clear()
        if original_items is not None:
            self.attachment_draft.clear_sent(item.id for item in original_items)
            self._attachments_updated()
        self.set_error('')

    def set_busy(self, busy):
        self._busy = bool(busy)
        self._update_send_button()

    def set_submitting(self, submitting):
        """只在外层接收草稿期间防重入，模型运行时仍能继续输入。"""
        self._submitting = bool(submitting)
        self._update_send_button()

    def set_error(self, text):
        changed = self.error_label.text() != str(text)
        self.error_label.setText(str(text))
        self.error_label.setToolTip(str(text))
        self.error_label.setVisible(bool(text))
        self._resize_to_text(force_reanchor=changed)

    def _update_send_button(self):
        self.send_button.setEnabled(not self._submitting and not (self._busy and self.attachment_draft.items) and bool(self.input.text().strip()
                                                          or self.attachment_draft.items)
                                    and not self.input.is_composing)
        self.send_button.setToolTip('带附件的草稿请在当前任务结束后发送。' if self._busy and self.attachment_draft.items
                                   else '补充输入（助手会判断用途）' if self._busy else '发送（Enter）')
        self.send_button.update()

    def _draft_updated(self):
        self._update_send_button()
        self._resize_to_text(force_reanchor=True)
        self.draft_changed.emit()

    def _composition_updated(self):
        self._draft_updated()

    def _resize_to_text(self, force_reanchor=False):
        if self._resizing:
            return
        if (self._transition.state() == QParallelAnimationGroup.State.Running
                and not force_reanchor):
            # 展开过程的临时窄宽度会制造很多折行；等动画结束再测量正文。
            return
        old_height = self.height()
        self._resizing = True
        try:
            # documentSize 的 height 在 QPlainTextEdit 中表示实际显示行数。
            line_count = max(1.0, self.input.document().documentLayout().documentSize().height())
            wanted = math.ceil(line_count * self.input.fontMetrics().lineSpacing()) + 4
            error_height = 0
            if not self.error_label.isHidden():
                error_height = min(34, max(18, self.error_label.heightForWidth(max(1, self.width() - 24)))) + 6
                self.error_label.setFixedHeight(error_height - 6)
            margins = self._layout.contentsMargins()
            vertical_padding = margins.top() + margins.bottom()
            input_height = min(self.MAX_HEIGHT - vertical_padding - error_height, wanted)
            self.input.setFixedHeight(input_height)
            row_height = max(input_height, self.add_button.height(), self.send_button.height())
            attachment_height = (self.attachment_strip.height() + self._layout.spacing()
                                 if self.attachment_draft.items else 0)
            self.setFixedHeight(vertical_padding + row_height + error_height + attachment_height)
            self._layout.activate()
        finally:
            self._resizing = False
        if self.isVisible():
            if force_reanchor or self.height() != old_height:
                self._transition.stop()
                self._fading_out = False
                self.setWindowOpacity(1.0)
                self.reposition()
            elif self._transition.state() != QParallelAnimationGroup.State.Running:
                self.reposition()

    def apply_settings(self, settings):
        # 设置修改是用户的明确操作，立即应用新主题与文字尺寸。
        self._transition.stop()
        self._fading_out = False
        self.setWindowOpacity(1.0)
        values = {field['key']: field.get('value') for field in settings.get('fields', [])}
        self.animations = str(values.get('PET_UI_ANIMATIONS', 'true')).lower() not in (
            'false', '0', 'no', 'off')
        codex = settings.get('theme') == 'codex'
        self.send_button.accent = QColor('#356fe0' if codex else '#205b4d')
        self.background = QColor('#ffffff' if codex else '#fafcf9')
        self.border = QColor('#dce3eb' if codex else '#d2ded7')
        self.attachment_strip.apply_theme(codex)
        self._attachment_menu.setStyleSheet('''
            QMenu#petAttachmentMenu { background:%s; color:#293a33; border:1px solid %s;
                border-radius:12px; padding:8px; font-size:13px; }
            QMenu::item { padding:10px 24px 10px 14px; border-radius:7px; }
            QMenu::item:selected { background:#e8eee9; }
        ''' % (self.background.name(), self.border.name()))
        self.setStyleSheet('''
            QPlainTextEdit#petComposerInput { border:0; background:transparent;
                color:#26362f; font-size:14px; padding:0; }
            QLabel#petComposerError { color:#a5493b; background:transparent; font-size:11px; }
            QScrollBar:vertical { border:0; background:transparent; width:4px; }
            QScrollBar::handle:vertical { background:#c6d1cc; border-radius:2px; min-height:12px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
        ''')
        self.send_button.update()
        self._resize_to_text()
        self.reposition()
        self.update()

    def reposition(self):
        body = (self.pet.companion_geometry() if hasattr(self.pet, 'companion_geometry')
                else self.pet.frameGeometry())
        screen = QGuiApplication.screenAt(body.center()) or self.pet.screen()
        area = screen.availableGeometry().adjusted(6, 6, -6, -6)
        if self._transition.state() == QParallelAnimationGroup.State.Running:
            # 悬停检测会反复询问位置；角色没动时，不打断展开或收起动画。
            if body == self._anchor_geometry and area == self._screen_area:
                return
            # 真实拖动或屏幕范围改变时立即跟随，避免动画拉回旧位置。
            self._transition.stop()
            self._fading_out = False
            self.setWindowOpacity(1.0)
        self._anchor_geometry = QRect(body)
        self._screen_area = QRect(area)
        width = min(self.WIDTH, area.width())
        if self.width() != width:
            # 不能固定宽度，否则中断动画后再次打开就无法从小球逐渐展开。
            self.resize(width, self.height())
            self._resize_to_text()
        x = body.center().x() - width // 2
        y = body.bottom() + 9
        if y + self.height() > area.bottom() + 1:
            y = body.top() - self.height() - 8
        x = max(area.left(), min(x, area.right() - width + 1))
        y = max(area.top(), min(y, area.bottom() - self.height() + 1))
        self.move(x, y)

    def open_from_orb(self, origin=None):
        self._transition.stop()
        self._fading_out = False
        self._resize_to_text()
        self.reposition()
        target = QRect(self.geometry())
        self.show()
        self.raise_()
        if self.animations:
            start = QRect(origin) if origin is not None else target
            self._fade.setStartValue(0.0)
            self._fade.setEndValue(1.0)
            self._expand.setStartValue(start)
            self._expand.setEndValue(target)
            self._transition.start()
        else:
            self.setGeometry(target)
            self.setWindowOpacity(1.0)
        # 只有用户点小球才主动聚焦；悬停显示小球不抢其他程序的焦点。
        self.activateWindow()
        self.input.setFocus(Qt.FocusReason.MouseFocusReason)
        self._focus_timer.start(0)

    def _focus_if_visible(self):
        if self.isVisible() and not self._fading_out:
            self.activateWindow()
            self.input.setFocus(Qt.FocusReason.MouseFocusReason)

    def dismiss(self, immediate=False):
        if not self.isVisible():
            return
        if self._fading_out and not immediate:
            return
        self._transition.stop()
        if immediate or not self.animations:
            self._fading_out = False
            self.hide()
            self.setWindowOpacity(1.0)
            self.dismissed.emit()
            return
        self._fading_out = True
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._expand.setStartValue(self.geometry())
        self._expand.setEndValue(self.geometry())
        self._transition.start()

    def keep_open(self):
        """鼠标返回或开始输入时取消尚未完成的淡出，不修改草稿或焦点。"""
        if self._fading_out:
            self._transition.stop()
            self._fading_out = False
            self.setWindowOpacity(1.0)

    def _transition_finished(self):
        if self._fading_out:
            self._fading_out = False
            self.hide()
            self.setWindowOpacity(1.0)
            self.dismissed.emit()
        else:
            self._resize_to_text()
            self.reposition()

    def hideEvent(self, event):
        self._attachment_menu.hide()
        self._menu_open = False
        self._transition.stop()
        self._focus_timer.stop()
        self._fading_out = False
        super().hideEvent(event)

    def closeEvent(self, event):
        self._attachment_menu.hide()
        self._menu_open = False
        self._transition.stop()
        self._focus_timer.stop()
        self._fading_out = False
        super().closeEvent(event)

    def reject(self):
        # QDialog 默认 Escape 会关闭；有草稿时不能让默认行为丢掉输入。
        if not self.has_draft() and not self.input.is_composing:
            self.dismiss()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'input') and hasattr(self, '_transition'):
            self._resize_to_text()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(self.background)
        painter.setPen(QPen(self.border, 1))
        radius = min(30, self.height() / 2)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), radius, radius)
