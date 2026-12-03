"""桌边文字播放队列；不参与模型调用、会话保存或网页事件发送。"""
from PySide6.QtCore import QObject, QTimer, Signal, QTextBoundaryFinder


class BubbleTypewriter(QObject):
    changed = Signal(str)
    finished = Signal()

    def __init__(self, parent=None, *, speed=10):
        super().__init__(parent)
        self.speed = max(0, min(60, int(speed)))
        self.target = ''
        self.visible = ''
        self._complete = False
        self._announced = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.advance)

    @property
    def pending(self):
        return self.visible != self.target

    def reset(self):
        self.timer.stop()
        self.target = self.visible = ''
        self._complete = self._announced = False

    def stop(self):
        self.timer.stop()

    def set_speed(self, speed):
        speed = max(0, min(60, int(speed)))
        if speed == self.speed:
            return
        self.speed = speed
        if self.pending:
            if not speed:
                self.advance()
            else:
                self.timer.start(self.delay_after(self.visible[-1:] or '字'))

    def set_target(self, text, *, complete=False, immediate=False):
        text = str(text)
        # Markdown 去标记或最终全文修正时，仅撤回变化的尾部，不重播前文。
        if not text.startswith(self.visible):
            common = 0
            for before, after in zip(self.visible, text):
                if before != after:
                    break
                common += 1
            self.visible = self.visible[:common]
            self.target = text
            self.changed.emit(self.visible)
        self.target = text
        self._complete = complete
        if self.pending:
            self._announced = False
            if immediate or not self.timer.isActive() or not self.speed:
                self.advance(immediate=immediate)
        else:
            self._finish_if_ready()

    def delay_after(self, character):
        base = round(1000 / max(1, self.speed))
        if character in '。！？!?；;':
            return base + 280
        if character in '，、,:：':
            return base + 120
        if character == '\n':
            return base + 350
        if character == '.':
            return base + 180
        return base

    def advance(self, *, immediate=False):
        # 每个 timeout 只前进一步；主线程忙了一阵后也不突然补播一大段。
        self.timer.stop()
        if not self.pending:
            self._finish_if_ready()
            return
        if immediate or not self.speed:
            unit = self.target[len(self.visible):]
        else:
            rest = self.target[len(self.visible):]
            boundary = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, rest)
            end = boundary.toNextBoundary()
            unit = rest.encode('utf-16-le')[:end * 2].decode('utf-16-le') if end > 0 else rest[:1]
        self.visible += unit
        self.changed.emit(self.visible)
        if self._complete and not self.pending:
            self._finish_if_ready()
        elif self.speed:
            self.timer.start(self.delay_after(unit[-1]))

    def _finish_if_ready(self):
        if self._complete and not self.pending:
            self.timer.stop()
            if not self._announced:
                self._announced = True
                self.finished.emit()
