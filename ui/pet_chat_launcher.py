"""桌宠的对话小球入口。这里只管理鼠标与显示，不请求模型。

PetChatOrb 负责画一个按钮；PetChatLauncher 负责什么时候显示、何时收起。
小球点击展开精简输入条；悬停、草稿与收起都是本地界面规则。
"""
import os

from PySide6.QtCore import QObject, QEvent, QPoint, QRect, QRectF, Qt, QTimer, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QToolButton
from ui.voice_waveform import VoiceWaveform


DEFAULT_ORB_SIZE = 36
HIDE_DELAY_MS = 900


def orb_size(value):
    """设置页已校验；手写环境变量也要有合理的回退值。"""
    try:
        size = int(value)
    except (ValueError, TypeError, OverflowError):
        size = DEFAULT_ORB_SIZE
    return max(24, min(64, size))


class PetChatOrb(QToolButton):
    def __init__(self, pet):
        super().__init__(pet)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('打开桌边聊天')
        self.setAccessibleName('对话小球')
        self.setFixedSize(orb_size(os.getenv('PET_CHAT_ORB_SIZE', DEFAULT_ORB_SIZE)),
                          orb_size(os.getenv('PET_CHAT_ORB_SIZE', DEFAULT_ORB_SIZE)))
        self.accent = QColor('#205b4d')
        self.pale = QColor('#e9f0eb')
        self.animations = True
        self._fading_out = False
        self._fade = QPropertyAnimation(self, b'windowOpacity', self)
        self._fade.setDuration(160)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._fade_finished)

    def apply_settings(self, settings):
        values = {field['key']: field.get('value') for field in settings.get('fields', [])}
        size = orb_size(values.get('PET_CHAT_ORB_SIZE', self.width()))
        self.setFixedSize(size, size)
        codex = settings.get('theme') == 'codex'
        self.accent = QColor('#356fe0' if codex else '#205b4d')
        self.pale = QColor('#eaf2ff' if codex else '#e9f0eb')
        raw = values.get('PET_UI_ANIMATIONS', os.getenv('PET_UI_ANIMATIONS', 'true'))
        self.animations = str(raw).lower() not in ('false', '0', 'no', 'off')
        self.update()

    def show_orb(self):
        if self.isVisible() and not self._fading_out:
            return
        start = self.windowOpacity() if self.isVisible() else 0.0
        self._fade.stop()
        self._fading_out = False
        self.show()
        self.raise_()
        if self.animations:
            self._fade.setStartValue(start)
            self._fade.setEndValue(1.0)
            self._fade.start()
        else:
            self.setWindowOpacity(1.0)

    def hide_orb(self, immediate=False):
        if not self.isVisible():
            return
        if immediate or not self.animations:
            self._fade.stop()
            self._fading_out = False
            self.hide()
            self.setWindowOpacity(1.0)
        elif not self._fading_out:
            self._fade.stop()
            self._fading_out = True
            self._fade.setStartValue(self.windowOpacity())
            self._fade.setEndValue(0.0)
            self._fade.start()

    def _fade_finished(self):
        if self._fading_out:
            self._fading_out = False
            self.hide()
            self.setWindowOpacity(1.0)

    def hitButton(self, position):
        # 方形窗口内只接受圆内点击，不把四角透明部分当按钮。
        center = self.rect().center()
        return (position.x() - center.x()) ** 2 + (position.y() - center.y()) ** 2 <= (self.width() / 2) ** 2

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(self.pale if self.underMouse() or self.isDown() else QColor('#ffffff'))
        painter.setPen(QPen(QColor('#d8e1dd'), 1))
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        size = self.width()
        # 用几何线条画对话图标，不依赖字体或 emoji 在不同机器上的外观。
        body = QRectF(size * .27, size * .27, size * .46, size * .36)
        path = QPainterPath()
        path.addRoundedRect(body, size * .07, size * .07)
        path.moveTo(size * .38, body.bottom())
        path.lineTo(size * .36, size * .74)
        path.lineTo(size * .49, body.bottom())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self.accent, max(1.4, size / 24), Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(path)
        painter.drawLine(QPoint(round(size * .38), round(size * .43)),
                         QPoint(round(size * .62), round(size * .43)))


class PetChatLauncher(QObject):
    """悬停不是模型请求或唤醒。用一个小定时器检查全局鼠标位置。"""
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.orb = PetChatOrb(pet)
        self.voice_orb = None
        self.voice = None
        self.waveform = None
        self._waveform_drag_hidden = False
        self.hide_delay_ms = HIDE_DELAY_MS
        self._inside = False
        self._closed = False
        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.setInterval(self.hide_delay_ms)
        self._dismiss_timer.timeout.connect(self._dismiss)
        self._poll = QTimer(self)
        self._poll.setInterval(80)
        self._poll.timeout.connect(self.update_hover)
        self.orb.clicked.connect(self._clicked)
        pet.composer.draft_changed.connect(self._draft_changed)
        pet.installEventFilter(self)
        pet.chat.installEventFilter(self)

    def attach_voice(self, controller):
        if self.voice is not None:
            try:
                self.voice.phase_changed.disconnect(self._voice_phase)
                self.voice.waveform_level.disconnect(self._wave_level)
            except (AttributeError, RuntimeError):
                pass
            if self.waveform:
                self.waveform.close()
                self.waveform.deleteLater()
            if self.voice_orb:
                self.voice_orb.close()
                self.voice_orb.deleteLater()
        self.voice = controller
        self.voice_orb = PetVoiceOrb(self.pet)
        self.voice_orb.clicked.connect(controller.toggle_call)
        self.waveform = VoiceWaveform(self.pet)
        self.waveform.hangup_requested.connect(controller.end_call)
        self.waveform.retry_requested.connect(controller.retry_listening)
        controller.phase_changed.connect(self._voice_phase)
        controller.waveform_level.connect(self._wave_level)
        settings = self.pet.runtime.settings_get() if self.pet.runtime else {}
        self.waveform.apply_settings(settings, controller.config)
        self.reposition()

    def _wave_level(self, source, level):
        if self.waveform and self.voice.call_active:
            self.waveform.set_level(source, level)

    def _voice_phase(self, phase):
        if self.voice_orb:
            self.voice_orb.in_call = self.voice.call_active
            self.voice_orb.setToolTip(phase)
            self.voice_orb.update()
            settings = self.pet.runtime.settings_get() if self.pet.runtime else {}
            self.waveform.apply_settings(settings, self.voice.config)
            self.waveform.setToolTip(phase)
            self.waveform.set_phase(self.voice.phase_id)
            if self.voice.call_active:
                origin = self.voice_orb.frameGeometry()
                self.orb.hide_orb(immediate=True)
                self.voice_orb.hide_orb(immediate=True)
                if not self._closed and not self._waveform_drag_hidden and self.pet.isVisible():
                    if not self.waveform.isVisible() or self.waveform._fading_out:
                        self.waveform.open_from_orb(origin)
            else:
                self._waveform_drag_hidden = False
                self.waveform.dismiss()
                if not self._closed:
                    self.update_hover()

    def _update_voice_hover(self, position):
        if not self.voice_orb:
            return
        if self.voice.call_active:
            self.voice_orb.hide_orb(immediate=True)
            return
        if not self.pet.isVisible():
            self.voice_orb.hide_orb(immediate=True)
            return
        self.reposition()
        near = self._entry_near(position)
        if (near and not self.pet.composer.isVisible()
                and self.pet.animation.state in ('idle', 'sleep', 'touch')):
            self.voice_orb.show_orb()
        else:
            self.voice_orb.hide_orb()

    def _entry_near(self, position):
        """两入口共用悬停范围；覆盖走廊，不覆盖立绘透明特效的整张画布。"""
        body = self.pet.companion_hover_geometry().adjusted(-5, -5, 5, 5)
        if body.contains(position):
            return True
        for entry in (self.orb, self.voice_orb):
            if entry is None or not entry.isVisible():
                continue
            rect = entry.frameGeometry().adjusted(-5, -5, 5, 5)
            union = body.united(rect)
            corridor = QRect(rect.left(), union.top(), rect.width(), union.height())
            if rect.contains(position) or corridor.contains(position):
                return True
        return False

    def eventFilter(self, watched, event):
        if watched is self.pet:
            if event.type() == QEvent.Type.Show and not self._closed:
                self._poll.start()
            elif event.type() == QEvent.Type.Hide:
                self._poll.stop()
                self._dismiss_timer.stop()
                self.orb.hide_orb(immediate=True)
                self.pet.composer.dismiss(immediate=True)
                if self.voice_orb:
                    self.voice_orb.hide_orb(immediate=True)
                if self.waveform:
                    self.waveform.dismiss(immediate=True)
                if self.voice and self.voice.call_active:
                    self.voice.end_call()
        elif watched is self.pet.chat and event.type() == QEvent.Type.Show:
            self._dismiss_timer.stop()
            self.orb.hide_orb(immediate=True)
            self.pet.composer.dismiss(immediate=True)
        return super().eventFilter(watched, event)

    def apply_settings(self, settings):
        self.orb.apply_settings(settings)
        if self.voice_orb:
            self.voice_orb.apply_settings(settings)
            self.waveform.apply_settings(settings, self.voice.config)
        self.pet.composer.apply_settings(settings)
        self.reposition()

    def reposition(self):
        body = self.pet.companion_geometry()
        screen = QGuiApplication.screenAt(body.center()) or self.pet.screen()
        area = screen.availableGeometry().adjusted(6, 6, -6, -6)
        size = self.orb.width()
        group_width, group_height = size, self.orb.height()
        if self.voice_orb:
            voice_size = orb_size(self.voice.config.get('voice_orb_size', size))
            self.voice_orb.setFixedSize(voice_size, voice_size)
            group_width += 8 + self.voice_orb.width()
            group_height = max(group_height, self.voice_orb.height())
        # 两入口整体居中；下方放不下时一起翻到上方，边缘不交换左右顺序。
        x = body.center().x() - group_width // 2
        y = body.bottom() + 9
        if y + group_height > area.bottom() + 1:
            y = body.top() - group_height - 8
        x = max(area.left(), min(x, area.right() - group_width + 1))
        y = max(area.top(), min(y, area.bottom() - group_height + 1))
        self.orb.move(x, y + (group_height - self.orb.height()) // 2)
        if self.voice_orb:
            self.voice_orb.move(x + size + 8, y + (group_height - self.voice_orb.height()) // 2)
        if self.pet.composer.isVisible():
            self.pet.composer.reposition()
        if self.waveform and self.waveform.isVisible():
            self.waveform.reposition()

    def update_hover(self, position=None):
        if self._closed:
            return
        position = QCursor.pos() if position is None else position
        if self.pet.drag_offset is not None and self.pet.was_dragged:
            # 真正越过拖动门槛才藏起入口；普通按下/单击不提前消失。
            self._dismiss_timer.stop()
            self.orb.hide_orb(immediate=True)
            if self.voice_orb:
                self.voice_orb.hide_orb(immediate=True)
            if self.waveform and self.waveform.isVisible():
                self._waveform_drag_hidden = bool(self.voice.call_active)
                self.waveform.dismiss(immediate=True)
            self.reposition()
            return
        if self.voice and self.voice.call_active:
            self._dismiss_timer.stop()
            self.orb.hide_orb(immediate=True)
            self.voice_orb.hide_orb(immediate=True)
            if self.pet.isVisible():
                restoring = self._waveform_drag_hidden
                self._waveform_drag_hidden = False
                if not self.waveform.isVisible():
                    # 拖动只隐藏显示层；恢复不必重新从小球播放展开过程。
                    self.waveform.open_from_orb(None if restoring else self.voice_orb.frameGeometry())
                self.waveform.update_hover(position)
            return
        self._update_voice_hover(position)
        if not self.pet.isVisible() or self.pet.chat.isVisible():
            self._dismiss_timer.stop()
            self.orb.hide_orb(immediate=True)
            return
        # 尚未越过拖动门槛的按下，保持入口，避免一次普通点击闪烁。
        if self.pet.drag_offset is not None:
            self._dismiss_timer.stop()
            self.reposition()
            return
        # 输入条打开后，小球让位。思考/说话时仍允许写下一问的草稿。
        if self.pet.composer.isVisible():
            self.orb.hide_orb(immediate=True)
            self.reposition()
            position = QCursor.pos() if position is None else position
            body = self.pet.companion_hover_geometry().adjusted(-5, -5, 5, 5)
            composer = self.pet.composer.frameGeometry().adjusted(-5, -5, 5, 5)
            union = body.united(composer)
            corridor = QRect(body.left(), union.top(), body.width(), union.height())
            self._inside = body.contains(position) or composer.contains(position) or corridor.contains(position)
            if (self._inside or self.pet.composer.has_draft() or self.pet.composer.input.is_composing
                    or self.pet.composer.interaction_active):
                self._dismiss_timer.stop()
                self.pet.composer.keep_open()
            elif not self._dismiss_timer.isActive():
                self._dismiss_timer.start()
            return
        if self.pet.animation.state not in ('idle', 'sleep', 'touch'):
            self._dismiss_timer.stop()
            self.orb.hide_orb(immediate=True)
            return
        position = QCursor.pos() if position is None else position
        self.reposition()
        self._inside = self._entry_near(position)
        if self._inside:
            self._dismiss_timer.stop()
            self.orb.show_orb()
        else:
            # 900ms等待仅属于已展开输入条，不再用于两颗小球。
            self._dismiss_timer.stop()
            self.orb.hide_orb()

    def _dismiss(self):
        if not self._inside:
            if self.pet.composer.isVisible():
                if (not self.pet.composer.has_draft() and not self.pet.composer.input.is_composing
                        and not self.pet.composer.interaction_active):
                    self.pet.composer.dismiss()
            else:
                self.orb.hide_orb()

    def _draft_changed(self):
        # 字被删除后由下一次鼠标检查开始延迟；打字立即取消即将发生的收起。
        if (self.pet.composer.has_draft() or self.pet.composer.input.is_composing
                or self.pet.composer.interaction_active):
            self._dismiss_timer.stop()
            self.pet.composer.keep_open()

    def _clicked(self):
        self._dismiss_timer.stop()
        origin = self.orb.frameGeometry()
        self.orb.hide_orb(immediate=True)
        self.pet.open_chat_from_orb(origin)

    def close(self):
        self._closed = True
        self._poll.stop()
        self._dismiss_timer.stop()
        self.orb.hide_orb(immediate=True)
        self.orb.close()
        self.pet.composer.close()
        if self.voice_orb:
            self.voice_orb.close()
        if self.waveform:
            self.waveform.close()


class PetVoiceOrb(PetChatOrb):
    """话筒图标；通话中变为停止标记，点击同一个小球结束。"""
    def __init__(self, pet):
        super().__init__(pet)
        self.in_call = False
        self.setToolTip('开始语音通话 · 需要在网页设置GSV和ASR')
        self.setAccessibleName('语音通话小球')

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor('#fff0ee') if self.in_call else QColor('white'))
        painter.setPen(QPen(QColor('#d8e1dd'), 1))
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        size = self.width()
        color = QColor('#bf4b48') if self.in_call else self.accent
        painter.setPen(QPen(color, max(1.4, size / 24), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if self.in_call:
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(size * .35, size * .35, size * .3, size * .3), 2, 2)
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(size * .4, size * .23, size * .2, size * .38), size * .1, size * .1)
            painter.drawArc(QRectF(size * .29, size * .31, size * .42, size * .39), 180 * 16, 180 * 16)
            painter.drawLine(QPoint(round(size * .5), round(size * .7)), QPoint(round(size * .5), round(size * .81)))
            painter.drawLine(QPoint(round(size * .39), round(size * .81)), QPoint(round(size * .61), round(size * .81)))
