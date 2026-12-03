"""桌宠旁的声音音量条：只接收阶段与音量，不创建音频或模型服务。

28 柱保存最近约 0.9 秒的音量包络，并非频谱。左侧短标签区分等说话、
录音、识别和回答阶段，标签本身不判断声音。隐藏只停止界面刷新；
挂断按钮只发出请求，由 VoiceController 决定是否结束通话。
"""
import math
import time
from collections import deque

from PySide6.QtCore import (QEasingCurve, QPoint, QParallelAnimationGroup,
                           QPropertyAnimation, QRect, QRectF, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QCursor, QGuiApplication, QPainter,
                          QPainterPath, QPen, QRegion)
from PySide6.QtWidgets import QDialog, QGraphicsOpacityEffect, QToolButton


class WaveformHangupButton(QToolButton):
    """小巧的挂断听筒；不使用文字字体或 emoji 绘制图标。"""
    def __init__(self, parent):
        super().__init__(parent)
        self.background = QColor('#fafcf9')
        self.border = QColor('#d5e0d9')
        self.setFixedSize(28, 28)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('结束语音通话')
        self.setAccessibleName('结束语音通话')

    def hitButton(self, position):
        delta = position - self.rect().center()
        return delta.x() ** 2 + delta.y() ** 2 <= 13 ** 2

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        background = QColor('#fbefed') if self.underMouse() or self.isDown() else self.background
        painter.setBrush(background)
        painter.setPen(QPen(self.border, .8))
        painter.drawEllipse(QRectF(self.rect()).adjusted(.75, .75, -.75, -.75))
        handset = QPainterPath()
        handset.moveTo(7.3, 15.8)
        handset.cubicTo(10.8, 11.5, 17.2, 11.5, 20.7, 15.8)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor('#b75850'), 1.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(handset)
        painter.drawLine(QPoint(8, 15), QPoint(8, 18))
        painter.drawLine(QPoint(20, 15), QPoint(20, 18))


class VoiceWaveform(QDialog):
    hangup_requested = Signal()
    retry_requested = Signal()

    WIDTH = 160
    BODY_HEIGHT = 32
    BUTTON_GAP = 8
    BUTTON_SIZE = 28
    HEIGHT = BODY_HEIGHT + BUTTON_GAP + BUTTON_SIZE
    BAR_COUNT = 28
    FRAME_MS = 33
    WAITING_PHASES = frozenset(('transcribing', 'thinking', 'synthesizing'))
    QUIET_PHASES = frozenset(('idle', 'ended', 'error', 'unavailable', 'closed', 'paused'))
    PHASE_LABELS = {'listening': '等待说话', 'recording': '正在录音',
                    'transcribing': '正在识别', 'thinking': '正在思考',
                    'synthesizing': '合成语音', 'speaking': '正在说话'}

    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.setObjectName('voiceWaveform')
        self.setWindowTitle('桌边语音')
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setSizeGripEnabled(False)
        self.resize(self.WIDTH, self.HEIGHT)
        self.animations = True
        self.style = 'pill'
        self.phase_id = 'idle'
        self.background = QColor('#fafcf9')
        self.border = QColor('#d5e0d9')
        self.user_color = QColor('#34725d')
        self.assistant_color = QColor('#9b8158')
        self.quiet_color = QColor('#9dada4')
        self._history = deque([(0.0, 'user')] * self.BAR_COUNT, maxlen=self.BAR_COUNT)
        self._levels = {'user': 0.0, 'assistant': 0.0}
        self._level_times = {'user': 0.0, 'assistant': 0.0}
        self._envelope = 0.0
        self._source = 'user'
        self._breath = 0.0
        self._last_frame = time.monotonic()
        self._fading_out = False
        self._anchor_geometry = None
        self._screen_area = None
        self._input_region = QRegion()

        self.hangup_button = WaveformHangupButton(self)
        self.hangup_button.clicked.connect(self.hangup_requested.emit)
        self._button_effect = QGraphicsOpacityEffect(self.hangup_button)
        self._button_effect.setOpacity(0)
        self.hangup_button.setGraphicsEffect(self._button_effect)
        self.hangup_button.hide()
        self._button_target = False
        self._button_fade = QPropertyAnimation(self._button_effect, b'opacity', self)
        self._button_fade.setDuration(140)
        self._button_fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._button_fade.finished.connect(self._button_fade_finished)

        self._transition = QParallelAnimationGroup(self)
        self._fade = QPropertyAnimation(self, b'windowOpacity', self)
        self._expand = QPropertyAnimation(self, b'geometry', self)
        for animation in (self._fade, self._expand):
            animation.setDuration(180)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._transition.addAnimation(animation)
        self._transition.finished.connect(self._transition_finished)
        self._timer = QTimer(self)
        self._timer.setInterval(self.FRAME_MS)
        self._timer.timeout.connect(self._tick)
        self._layout_button()
        self._refresh_input_region()

    @property
    def body_rect(self):
        """主体的窗口坐标；下方留给按钮的透明区不属于主体。"""
        return QRect(0, 0, self.width(), min(self.BODY_HEIGHT, self.height()))

    @property
    def body_global_geometry(self):
        return QRect(self.mapToGlobal(self.body_rect.topLeft()), self.body_rect.size())

    @property
    def input_region(self):
        """实际拦截点击的形状；悬停安全走廊不放进这个区域。"""
        return QRegion(self._input_region)

    def apply_settings(self, settings, config=None):
        settings, config = settings or {}, config or {}
        values = {field['key']: field.get('value') for field in settings.get('fields', [])}
        self.animations = str(values.get('PET_UI_ANIMATIONS', 'true')).lower() not in (
            'false', '0', 'no', 'off')
        self.style = config.get('voice_waveform_style', 'pill')
        if self.style not in ('pill', 'bare'):
            self.style = 'pill'
        codex = settings.get('theme') == 'codex'
        self.background = QColor('#ffffff' if codex else '#fafcf9')
        self.border = QColor('#dce3eb' if codex else '#d5e0d9')
        self.user_color = QColor('#4b79ce' if codex else '#34725d')
        self.assistant_color = QColor('#64877d' if codex else '#9b8158')
        self.quiet_color = QColor('#a3afbd' if codex else '#9dada4')
        self.hangup_button.background = QColor(self.background)
        self.hangup_button.border = QColor(self.border)
        self.hangup_button.update()
        self._refresh_input_region()
        self.update()
        if self.isVisible():
            self.reposition()

    def set_phase(self, phase_id):
        self.phase_id = str(phase_id or 'idle')
        self.setAccessibleName(self.status_text or '语音音量条')
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.phase_id == 'paused'
                       else Qt.CursorShape.ArrowCursor)
        if self.phase_id in self.WAITING_PHASES | self.QUIET_PHASES:
            self._levels = {'user': 0.0, 'assistant': 0.0}
            self._envelope = 0.0
            self._history = deque([(0.0, self._source)] * self.BAR_COUNT,
                                  maxlen=self.BAR_COUNT)
        if self.isVisible():
            self._refresh_input_region()
            self.update()

    @property
    def status_text(self):
        return ('通话暂停 · 点击重试' if self.phase_id == 'paused'
                else self.PHASE_LABELS.get(self.phase_id, ''))

    @property
    def status_rect(self):
        """固定短标签位置；小球展开尚窄时先不画字，防止挤成半个词。"""
        if self.phase_id == 'paused':
            return self.body_rect.adjusted(6, 0, -6, 0)
        if not self.status_text or self.width() < 110:
            return QRect()
        return QRect(8, 7, 49, 18)

    def set_level(self, source, level):
        if source not in self._levels:
            return
        try:
            value = float(level)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(value):
            return
        if self.phase_id in self.WAITING_PHASES | self.QUIET_PHASES:
            return
        self._levels[source] = max(0.0, min(1.0, value))
        self._level_times[source] = time.monotonic()

    def _tick(self):
        if not self.isVisible():
            self._timer.stop()
            return
        now = time.monotonic()
        elapsed = min(.1, max(.001, now - self._last_frame))
        self._last_frame = now
        self._advance_frame(elapsed)
        self._refresh_input_region()
        self.update()

    def _advance_frame(self, elapsed):
        """按真实输入更新包络；指数平滑与帧率无关，停话后自动回到基线。"""
        self._breath = (self._breath + elapsed) % 3.2
        if self.phase_id in self.WAITING_PHASES | self.QUIET_PHASES:
            return
        now = time.monotonic()
        levels = {source: value if now - self._level_times[source] < .25 else 0.0
                  for source, value in self._levels.items()}
        source = max(levels, key=levels.get)
        target = levels[source]
        if target > 0.0:
            self._source = source
        time_constant = .035 if target > self._envelope else .16
        self._envelope += (target - self._envelope) * (1 - math.exp(-elapsed / time_constant))
        if target == 0.0 and self._envelope < .00001:
            self._envelope = 0.0
        self._history.append((self._envelope, self._source))

    def _bars(self):
        # 标签占左侧，真实历史放右侧；默认/无标签状态保持原居中布局。
        # “正在录音”仍读真实音量，不能用标签伪造说话或屏蔽音量。
        with_label = bool(self.status_text and self.phase_id != 'paused'
                          and not self.status_rect.isEmpty())
        width = min(128.0, max(12.0, self.width() - (80.0 if with_label else 30.0)))
        pitch = width / self.BAR_COUNT
        bar_width = min(2.8, pitch * .62)
        start = (64.0 if with_label else (self.width() - width) / 2) + (pitch - bar_width) / 2
        center = self.body_rect.height() / 2
        for index, (level, source) in enumerate(self._history):
            # 显示层放大小音量，ASR收到的录音数据与实际音量不变。
            height = 2.4 + 20 * math.sqrt(min(1.0, level * 6))
            yield QRectF(start + index * pitch, center - height / 2,
                         bar_width, height), level, source

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.style == 'pill' or self.phase_id == 'paused':
            painter.setBrush(self.background)
            painter.setPen(QPen(self.border, .85))
            painter.drawRoundedRect(QRectF(self.body_rect).adjusted(.65, .65, -.65, -.65),
                                    15.0, 15.0)
        if self.phase_id == 'paused':
            painter.setPen(self.user_color)
            font = painter.font()
            font.setPixelSize(12)
            painter.setFont(font)
            painter.drawText(self.body_rect, Qt.AlignmentFlag.AlignCenter, self.status_text)
            return
        if self.status_text and not self.status_rect.isEmpty():
            painter.setPen(self.assistant_color if self.phase_id == 'speaking' else self.user_color)
            font = painter.font()
            font.setPixelSize(11)
            painter.setFont(font)
            label = painter.fontMetrics().elidedText(
                self.status_text, Qt.TextElideMode.ElideRight, self.status_rect.width())
            painter.drawText(self.status_rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.setPen(Qt.PenStyle.NoPen)
        waiting = self.phase_id in self.WAITING_PHASES
        for rect, level, source in self._bars():
            if level > 0:
                color = QColor(self.assistant_color if source == 'assistant' else self.user_color)
                # 历史左端轻淡，最新音量清楚；颜色仍由真实来源决定。
                color.setAlphaF(.50 + .46 * (rect.center().x() / max(1, self.width())))
            else:
                color = QColor(self.quiet_color)
                opacity = .72 + .16 * math.sin(self._breath * math.tau / 3.2) if waiting else .7
                color.setAlphaF(opacity)
            painter.setBrush(color)
            painter.drawRoundedRect(rect, min(1.4, rect.width() / 2), 1.4)

    def _layout_button(self):
        self.hangup_button.move((self.width() - self.BUTTON_SIZE) // 2,
                                self.BODY_HEIGHT + self.BUTTON_GAP)

    def _refresh_input_region(self):
        if self.style == 'pill' or self.phase_id == 'paused':
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.body_rect), 15, 15)
            region = QRegion(path.toFillPolygon().toPolygon())
        else:
            region = QRegion()
            for rect, _, _ in self._bars():
                region |= QRegion(rect.toAlignedRect())
            if not self.status_rect.isEmpty():
                # 裸样式也让实际可见文字可悬停查看说明；外围透明区仍穿透。
                region |= QRegion(self.status_rect)
        if self.hangup_button.isVisible():
            region |= QRegion(self.hangup_button.geometry(), QRegion.RegionType.Ellipse)
        if region == self._input_region:
            return
        self._input_region = region
        # offscreen 平台无法设置原生窗口掩膜；保留同一 region 供离线验收。
        # Windows 的掩膜让柱间空隙、圆角和下方透明区域不拦截桌面点击。
        if QGuiApplication.platformName() != 'offscreen':
            self.setMask(region)

    def mouseReleaseEvent(self, event):
        if (self.phase_id == 'paused' and event.button() == Qt.MouseButton.LeftButton
                and self.body_rect.contains(event.position().toPoint())):
            self.retry_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def update_hover(self, globalPoint=None):
        if not self.isVisible() or self._fading_out:
            return
        point = QCursor.pos() if globalPoint is None else globalPoint
        body = self.body_global_geometry
        button = QRect(self.hangup_button.mapToGlobal(QPoint()), self.hangup_button.size())
        corridor = QRect(button.left() - 8, body.bottom() - 3,
                         button.width() + 16, button.bottom() - body.bottom() + 10)
        near = body.contains(point) or (self.hangup_button.isVisible() and (
            button.adjusted(-5, -5, 5, 5).contains(point) or corridor.contains(point)))
        self._set_button_visible(near)

    def _set_button_visible(self, visible):
        visible = bool(visible)
        if visible == self._button_target:
            return
        self._button_target = visible
        self._button_fade.stop()
        if visible:
            self.hangup_button.show()
            self._refresh_input_region()
        if not self.animations:
            self._button_effect.setOpacity(1.0 if visible else 0.0)
            self.hangup_button.setVisible(visible)
            self._refresh_input_region()
            return
        self._button_fade.setStartValue(self._button_effect.opacity())
        self._button_fade.setEndValue(1.0 if visible else 0.0)
        self._button_fade.start()

    def _button_fade_finished(self):
        if not self._button_target:
            self.hangup_button.hide()
            self._refresh_input_region()

    def reposition(self):
        body = (self.pet.companion_geometry() if hasattr(self.pet, 'companion_geometry')
                else self.pet.frameGeometry())
        screen = QGuiApplication.screenAt(body.center()) or self.pet.screen()
        if screen is None:
            return
        area = screen.availableGeometry().adjusted(6, 6, -6, -6)
        running = self._transition.state() == QParallelAnimationGroup.State.Running
        if running:
            if body == self._anchor_geometry and area == self._screen_area:
                return
            if self._fading_out:
                # 已挂断的收起动画遇到角色移动，直接完成隐藏；不能复活旧窗口。
                self.dismiss(immediate=True)
                return
            # 锚点真的移动时立刻跟随。隐藏/通话状态由外层入口管理。
            self._transition.stop()
            self._fading_out = False
            self.setWindowOpacity(1)
        self._anchor_geometry, self._screen_area = QRect(body), QRect(area)
        # QRect 的偶数宽度中心落在左侧整数像素，用同一规则才能严格居中。
        x = body.center().x() - (self.WIDTH - 1) // 2
        y = body.bottom() + 9
        if y + self.HEIGHT > area.bottom() + 1:
            y = body.top() - self.HEIGHT - 8
        x = max(area.left(), min(x, area.right() - self.WIDTH + 1))
        y = max(area.top(), min(y, area.bottom() - self.HEIGHT + 1))
        self.setGeometry(x, y, self.WIDTH, self.HEIGHT)

    def open_from_orb(self, origin=None):
        self._transition.stop()
        self._fading_out = False
        self.reposition()
        target = QRect(self.geometry())
        self._set_button_visible(False)
        self.show()
        self.raise_()
        if self.animations:
            start = QRect(origin) if origin is not None else QRect(target)
            self._fade.setStartValue(0.0)
            self._fade.setEndValue(1.0)
            self._expand.setStartValue(start)
            self._expand.setEndValue(target)
            self._transition.start()
        else:
            self.setGeometry(target)
            self.setWindowOpacity(1.0)

    def dismiss(self, immediate=False):
        if not self.isVisible():
            return
        if self._fading_out and not immediate:
            return
        self._transition.stop()
        if immediate or not self.animations:
            self.hide()
            self.setWindowOpacity(1.0)
            return
        self._fading_out = True
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._expand.setStartValue(self.geometry())
        self._expand.setEndValue(self.geometry())
        self._transition.start()

    def _transition_finished(self):
        if self._fading_out:
            self.hide()
            self.setWindowOpacity(1.0)
        else:
            self.reposition()

    def showEvent(self, event):
        now = time.monotonic()
        if now - self._last_frame > .25:
            # 拖动时可能藏了好几秒，不能重开后再显示隐藏前的旧声音。
            self._envelope = 0.0
            self._history = deque([(0.0, self._source)] * self.BAR_COUNT,
                                  maxlen=self.BAR_COUNT)
        self._last_frame = now
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        self._transition.stop()
        self._button_fade.stop()
        self._fading_out = False
        self._button_target = False
        self._button_effect.setOpacity(0)
        self.hangup_button.hide()
        self._refresh_input_region()
        super().hideEvent(event)

    def resizeEvent(self, event):
        # Qt 在创建期间也会发 resize；子按钮创建后再参与布局。
        if hasattr(self, 'hangup_button'):
            self._layout_button()
            self._refresh_input_region()
        super().resizeEvent(event)

    def reject(self):
        # Esc 不自行结束通话，也不让 QDialog 的默认行为隐藏音量条。
        pass
