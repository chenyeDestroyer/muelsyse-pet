"""把真实气泡的截图临时画成动画，结束后交还真实控件。

owner 始终保留最终布局；截图只负责短暂的视觉运动，不承接鼠标、
键盘或模型事件。角色遮挡直接用当前 pixmap 的 alpha，不扫描轮廓。
"""

from PySide6.QtCore import (
    QEvent, QEasingCurve, QPoint, QPointF, QRectF, QSizeF,
    QVariantAnimation, Signal, Qt,
)
from PySide6.QtGui import QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import QLabel, QStyle, QWidget
from shiboken6 import isValid


class BubbleMotion(QWidget):
    """720ms 身后浮现 / 220ms 内容切换；finished 只在自然完成时发出。"""

    finished = Signal()

    REVEAL_MS = 720
    TRANSITION_MS = 220

    def __init__(self, owner, pet):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._owner = owner
        self._pet = pet
        self._active = False
        self._mode = ''
        self._old_pixmap = QPixmap()
        self._new_pixmap = QPixmap()
        self._start_rect = QRectF()
        self._target_rect = QRectF()
        self._current_rect = QRectF()
        self._progress = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._advance)
        self._animation.finished.connect(self._finish)
        owner.installEventFilter(self)

    @property
    def active(self):
        return self._active and isValid(self) and isValid(self._owner)

    def reveal(self):
        """调用前，owner 已显示、完成排版并移到目标位置。"""
        self.cancel()
        if not self._can_start():
            return
        self._mode = 'reveal'
        self._capture_target()
        body = self._body_geometry()
        size = self._target_rect.size() * .24
        center = QPointF(body.center())
        self._start_rect = QRectF(center - QPointF(size.width() / 2, size.height() / 2), size)
        self._start(self.REVEAL_MS)

    def transition(self, old_pixmap, old_geometry):
        """在旧内容到新内容之间缩放并交叉淡化；浮现期间只刷新。"""
        if self.active and self._mode == 'reveal':
            self.refresh()
            return
        self.cancel()
        if not self._can_start():
            return
        self._mode = 'transition'
        self._old_pixmap = QPixmap(old_pixmap)
        self._start_rect = QRectF(old_geometry)
        self._capture_target()
        self._start(self.TRANSITION_MS)

    def refresh(self):
        """接收流式新内容/新布局，保留原动画的起点与播放时间。"""
        if not self.active:
            return
        self._capture_target()
        self._set_bounds()
        self._advance(self._animation.currentValue())

    def _can_start(self):
        return isValid(self) and isValid(self._owner) and self._owner.isVisible()

    def _capture_target(self):
        self._target_rect = QRectF(QPointF(self._owner.mapToGlobal(QPoint())),
                                   QSizeF(self._owner.size()))
        # QWidget.grab() 绘制的是控件本身，不受顶层 windowOpacity=0 影响。
        self._new_pixmap = self._owner.grab()

    def _body_geometry(self):
        if isValid(self._pet):
            if hasattr(self._pet, 'companion_geometry'):
                return self._pet.companion_geometry()
            return self._pet.frameGeometry()
        return self._owner.frameGeometry()

    def _set_bounds(self):
        body = self._body_geometry()
        screen = QGuiApplication.screenAt(body.center()) or self._owner.screen()
        area = screen.availableGeometry()
        bounds = self._start_rect.united(self._target_rect).toAlignedRect()
        self.setGeometry(bounds.intersected(area))

    def _start(self, duration):
        self._set_bounds()
        self._active = True
        self._animation.setDuration(duration)
        self._animation.setCurrentTime(0)
        self._advance(0.0)
        self._owner.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self._animation.start()

    def cancel(self):
        self._active = False
        if not isValid(self):
            return
        self._animation.stop()
        self.hide()
        if isValid(self._owner):
            self._owner.setWindowOpacity(1.0)
            self._owner.update()
        self._old_pixmap = QPixmap()
        self._new_pixmap = QPixmap()
        self._mode = ''

    def _finish(self):
        if not self.active:
            return
        self.cancel()
        self.finished.emit()

    def _advance(self, progress):
        self._progress = float(progress)
        start, end, t = self._start_rect, self._target_rect, self._progress
        self._current_rect = QRectF(
            start.topLeft() + (end.topLeft() - start.topLeft()) * t,
            start.size() + (end.size() - start.size()) * t,
        )
        self.update()

    def eventFilter(self, watched, event):
        # PySide can dispatch a final event while tearing down the owner and its Python wrapper.
        closing = event.type() in (QEvent.Type.Hide, QEvent.Type.Close, QEvent.Type.DeferredDelete)
        if closing and watched is getattr(self, '_owner', None) and self.active:
            self.cancel()
        return super().eventFilter(watched, event)

    def _erase_pet(self, painter):
        """按 QLabel 实际绘制位置擦除角色像素，保留半透明边缘。"""
        pet = self._pet
        if not isValid(pet) or not pet.isVisible() or not isinstance(pet, QLabel):
            return
        movie = pet.movie()
        pixmap = movie.currentPixmap() if movie is not None else pet.pixmap()
        if pixmap is None or pixmap.isNull():
            return
        contents = pet.contentsRect().adjusted(pet.margin(), pet.margin(), -pet.margin(), -pet.margin())
        if pet.hasScaledContents():
            local = QRectF(contents)
        else:
            local = QRectF(QStyle.alignedRect(pet.layoutDirection(), pet.alignment(),
                                            pixmap.deviceIndependentSize().toSize(), contents))
        origin = QPointF(pet.mapToGlobal(QPoint()) - self.pos())
        painter.setClipRect(QRectF(contents).translated(origin))
        painter.setOpacity(1.0)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        painter.drawPixmap(local.translated(origin), pixmap, QRectF(pixmap.rect()))

    def paintEvent(self, event):
        if not self.active or self._new_pixmap.isNull():
            return
        # 离屏透明画布使 DestinationOut 在不同平台的窗口后台都保持相同含义。
        ratio = self.devicePixelRatioF()
        frame = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
        frame.setDevicePixelRatio(ratio)
        frame.fill(Qt.GlobalColor.transparent)
        painter = QPainter(frame)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        target = self._current_rect.translated(-QPointF(self.pos()))
        if self._mode == 'transition' and not self._old_pixmap.isNull():
            painter.drawPixmap(target, self._old_pixmap, QRectF(self._old_pixmap.rect()))
            # Source 与 painter opacity 插值两幅预乘 alpha 图，避免叠加淡出
            # 与淡入时，中点整张卡额外变透明。
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.setOpacity(self._progress)
        elif self._mode == 'reveal':
            elapsed = self._animation.currentTime() / self.REVEAL_MS
            painter.setOpacity(min(1.0, elapsed * 1.7))
        painter.drawPixmap(target, self._new_pixmap, QRectF(self._new_pixmap.rect()))
        self._erase_pet(painter)
        painter.end()
        window_painter = QPainter(self)
        window_painter.drawPixmap(0, 0, frame)
