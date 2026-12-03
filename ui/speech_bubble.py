"""桌边短回答气泡：默认显示最新片段，滚轮可回看本轮已显示的回答。

这里保存的 _full_text 是显示缓存；完整聊天由后端会话仓库持久保存。
session_id/run_id 只说明这张卡属于谁，事件筛选由 presentation_controller 做。
"""
import re
import math

from PySide6.QtCore import Qt, QTimer, Signal, QPropertyAnimation, QEasingCurve, QRect, QRectF
from PySide6.QtGui import (
    QFont, QPainter, QPainterPath, QPen, QGuiApplication, QPixmap,
    QLinearGradient, QColor,
    QTextDocument, QTextCursor, QTextBlockFormat, QTextOption, QPalette,
)
from PySide6.QtWidgets import QWidget, QLabel, QPushButton, QVBoxLayout

from pet_config import get_bubble_settings
from ui.color_utils import parse_color
from ui.bubble_motion import BubbleMotion
from ui.bubble_typewriter import BubbleTypewriter


class _QuestionLabel(QLabel):
    """问题只占一行，放不下的末尾淡出，避免把状态卡撑成大空框。"""
    def paintEvent(self, event):
        if self.fontMetrics().horizontalAdvance(self.text()) <= self.width():
            super().paintEvent(event)
            return
        ratio = self.devicePixelRatioF()
        image = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
        image.setDevicePixelRatio(ratio)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setClipRect(self.rect())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         self.text())
        gradient = QLinearGradient(max(0, self.width() - 34), 0, self.width(), 0)
        gradient.setColorAt(0, QColor(255, 255, 255, 255))
        gradient.setColorAt(1, QColor(255, 255, 255, 0))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        painter.fillRect(self.rect(), gradient)
        painter.end()
        screen_painter = QPainter(self)
        screen_painter.drawPixmap(0, 0, image)


class _AnswerLabel(QLabel):
    """保留纯文本接口，用同一排版器测量/绘制舒适的行距。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.reset_scroll()

    def reset_scroll(self):
        self.scroll_enabled = False
        self.following_tail = True
        self._scroll_y = 0.0
        self._view_document = None
        self._view_key = None

    def _scroll_document(self):
        # 用户开始回看后才排版全文；滚轮移动时复用排版，避免反复处理长文本。
        key = (self.text(), self.font().toString(), self.width())
        if self._view_key != key:
            self._view_document = self.document_for(self.text(), self.width())
            self._view_key = key
        return self._view_document

    @property
    def scroll_maximum(self):
        if not self.scroll_enabled:
            return 0.0
        return max(0.0, self._scroll_document().size().height() - self.height())

    def _sync_scroll(self):
        maximum = self.scroll_maximum
        self._scroll_y = maximum if self.following_tail else min(self._scroll_y, maximum)

    @property
    def scroll_offset(self):
        self._sync_scroll()
        return self._scroll_y

    def set_scroll_text(self, text):
        # Markdown 标记闭合时末段可能被重新整理；这不代表用户要放弃回看位置。
        # 新请求/错误替换由调用方显式重置，普通流式改动只把位置夹在有效范围内。
        self.scroll_enabled = True
        self.setText(text)
        self._sync_scroll()
        self.update()

    def scroll_by(self, pixels):
        self._sync_scroll()
        maximum = self.scroll_maximum
        self._scroll_y = max(0.0, min(maximum, self._scroll_y + pixels))
        self.following_tail = self._scroll_y >= maximum
        self.update()

    def document_for(self, text, width):
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(self.font())
        option = document.defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        document.setDefaultTextOption(option)
        document.setPlainText(text)
        cursor = QTextCursor(document)
        cursor.select(QTextCursor.SelectionType.Document)
        block = QTextBlockFormat()
        block.setLineHeight(140, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.setBlockFormat(block)
        document.setTextWidth(max(1, width))
        return document

    def measure(self, text, width):
        return math.ceil(self.document_for(text, width).size().height())

    def paintEvent(self, event):
        document = self._scroll_document() if self.scroll_enabled else self.document_for(self.text(), self.width())
        painter = QPainter(self)
        painter.setClipRect(self.rect())
        if self.scroll_enabled:
            self._sync_scroll()
            painter.translate(0, -self._scroll_y)
        context = document.documentLayout().PaintContext()
        if self.scroll_enabled:
            context.clip = QRectF(0, self._scroll_y, self.width(), self.height())
        context.palette.setColor(QPalette.ColorRole.Text, self.palette().color(self.foregroundRole()))
        document.documentLayout().draw(painter, context)
        painter.end()


class SpeechBubble(QWidget):
    open_chat = Signal()
    presentation_changed = Signal()  # 通知协调器：桌边展示进度变了，不代表模型又返回一次。
    open_trace = Signal()  # 老的教学代码仍可连接；新版气泡不提供这个按钮。

    MAX_HEIGHT = 280  # 含阴影留白；正文仍最多六行。
    MAX_ANSWER_LINES = 6
    SHADOW_MARGIN = 20
    CARD_PADDING = 22

    def __init__(self, parent_pet):
        super().__init__(parent_pet)
        self.pet = parent_pet
        self.settings = get_bubble_settings()
        self._bg = parse_color(self.settings['background_color'], 'rgba(249,253,250,245)')
        self._border = parse_color(self.settings['border_color'], '#bdd3c7')
        self._text = parse_color(self.settings['text_color'], '#26332e')
        self._accent = QColor('#5974ac')
        self._shadow_cache = None
        self._shadow_key = None
        self._stream_height = 0
        self._preview_start = 0
        self._preview_source = ''
        self._pending_transition = None
        self._character_name = '缪尔赛思'
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('滚轮浏览已显示的回答；点击打开这条回答所属的完整会话')

        family = self.settings['font_family'] or self.font().family()
        font = QFont(family)
        font.setPointSize(int(self.settings['font_size']))
        self.question = _QuestionLabel(self)
        question_font = QFont(font)
        question_font.setWeight(QFont.Weight.DemiBold)
        self.question.setFont(question_font)
        self.question.setTextFormat(Qt.TextFormat.PlainText)
        self.question.setWordWrap(False)
        self.question.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.status = QLabel('正在思考', self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        status_font = QFont(font)
        status_font.setPointSize(max(9, font.pointSize() - 2))
        self.status.setFont(status_font)
        self.label = _AnswerLabel(self)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.label.setFont(font)
        self.caption = QLabel(self)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        caption_font = QFont(font)
        caption_font.setPointSize(max(9, font.pointSize() - 3))
        self.caption.setFont(caption_font)
        self.caption.hide()
        for label in (self.question, self.status, self.label, self.caption):
            # 标签上的左键也由整张气泡处理，不出现局部无法点击的区域。
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.layout_box = QVBoxLayout(self)
        inset = self.SHADOW_MARGIN + self.CARD_PADDING
        self.layout_box.setContentsMargins(inset, inset, inset, inset)
        self.layout_box.setSpacing(8)
        self.layout_box.addWidget(self.caption)
        self.layout_box.addWidget(self.question)
        self.layout_box.addWidget(self.status)
        self.layout_box.addWidget(self.label)

        # 保留隐藏兼容对象，让早期课程/调用方逐步迁移；它们不占布局或显示。
        self.pin = QPushButton('固定', self)
        self.pin.setCheckable(True)
        self.pin.toggled.connect(self._pin_changed)
        self.more = QPushButton('查看完整回答 ↗', self)
        self.more.clicked.connect(self.open_chat.emit)
        self.trace_button = QPushButton('执行过程', self)
        self.trace_button.clicked.connect(self.open_trace.emit)
        self.close_button = QPushButton('×', self)
        self.close_button.clicked.connect(self.hide)
        for button in (self.pin, self.more, self.trace_button, self.close_button):
            button.hide()

        self._session_id = ''
        self._run_id = ''
        self._full_text = ''
        self._display_text = ''
        self._answer_started = False
        self._active = False
        self._failed = False
        self._hovered = False
        self._remaining_ms = self.settings['dismiss_ms']
        self._dots = 0
        self._progress_text = '正在思考'
        self._last_trace = {}
        self._tail_side = 'bottom'
        self._fade_mode = ''
        self._thinking_timer = QTimer(self)
        self._thinking_timer.setInterval(400)
        self._thinking_timer.timeout.connect(self._tick_dots)
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(75)
        self._flush_timer.timeout.connect(self._flush)
        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self._fade_out)
        self._fade = QPropertyAnimation(self, b'windowOpacity', self)
        self._fade.setDuration(160)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._fade_finished)
        self.motion = BubbleMotion(self, self.pet)
        self.motion.finished.connect(self._start_dismiss)
        self.typewriter = BubbleTypewriter(self, speed=self.settings['chars_per_second'])
        self.typewriter.changed.connect(self._display_changed)
        self.typewriter.finished.connect(self._display_finished)
        self._apply_colors()
        self.setFixedSize(self.settings['width'], 70)
        self.hide()

    @property
    def session_id(self):
        return self._session_id

    @property
    def run_id(self):
        return self._run_id

    @property
    def output_state(self):
        """只描述当前正在展示的内容；阅读停留和主动回看不算说话。"""
        if not self.isVisible() or self._failed:
            return 'idle'
        if self._answer_started and (self._active or self.typewriter.pending):
            return 'speaking'
        return 'thinking' if self._active else 'idle'

    def begin_request(self, question='', *, session_id='', run_id=''):
        """开始一轮请求：绑定归属，并把上轮回答切回问题/状态卡。"""
        self._dismiss_timer.stop()
        self._flush_timer.stop()
        self._fade.stop()
        self.motion.cancel()
        self._fade_mode = ''
        self.setWindowOpacity(1.0)
        self._active = True
        self._failed = False
        self._answer_started = False
        self._full_text = ''
        self._display_text = ''
        self.typewriter.reset()
        self.label.reset_scroll()
        self._stream_height = 0
        self._preview_start = 0
        self._preview_source = ''
        self._pending_transition = None
        self._session_id = str(session_id or '')
        self._run_id = str(run_id or '')
        self._last_trace = {}
        self._dots = 0
        self._progress_text = '正在思考'
        self.question.setText(' '.join(str(question or '').split()))
        self.question.setVisible(bool(self.question.text()))
        self.status.setText(self._progress_text + '…')
        self.status.show()
        self.label.setText('')
        self.label.hide()
        self.caption.hide()
        self._thinking_timer.start()
        self._show_at_pet(reveal=True)
        self.presentation_changed.emit()

    def show_thinking(self, question='', *, session_id='', run_id=''):
        """兼容早期无参信号；正式请求应使用带归属的 begin_request。"""
        self.begin_request(question, session_id=session_id, run_id=run_id)

    def hide_preview(self):
        """退出或显式清理时，停止旧预览，清掉其请求归属。"""
        self._thinking_timer.stop()
        self._flush_timer.stop()
        self._dismiss_timer.stop()
        self._fade.stop()
        self.motion.cancel()
        self._fade_mode = ''
        self._active = False
        self._answer_started = False
        self._full_text = ''
        self._display_text = ''
        self.typewriter.reset()
        self.label.reset_scroll()
        self._session_id = self._run_id = ''
        self._last_trace = {}
        self.hide()

    def _apply_colors(self):
        color = self._text.name()
        self.question.setStyleSheet('color:%s;background:transparent;' % color)
        self.label.setStyleSheet('color:%s;background:transparent;' % color)
        muted = QColor(self._text)
        muted.setAlpha(150)
        muted_css = 'rgba(%d,%d,%d,150)' % (muted.red(), muted.green(), muted.blue())
        self.status.setStyleSheet('color:%s;background:transparent;' % muted_css)
        self.caption.setStyleSheet('color:%s;background:transparent;' % self._accent.name())

    def apply_theme(self, settings):
        """更新外观和播放速度，不擦掉请求或流式回答。"""
        codex = settings.get('theme') == 'codex'
        previous_settings = self.settings
        self.settings = get_bubble_settings()
        defaults = ('#ffffff', '#e4e6e9', '#30343b', '#5974ac') if codex else (
            '#f6faf7', '#d6e3dc', '#293b32', '#507966')
        fields = {item.get('key'): item.get('value') for item in settings.get('fields', [])}
        # public settings 已校验类型；测试/旧调用可只给部分字段。
        mapping = {'PET_BUBBLE_WIDTH': 'width', 'PET_BUBBLE_RADIUS': 'border_radius',
                   'PET_BUBBLE_FONT_SIZE': 'font_size', 'PET_BUBBLE_FONT_FAMILY': 'font_family',
                   'PET_BUBBLE_SHADOW': 'shadow', 'PET_BUBBLE_PREVIEW_CHARS': 'preview_chars',
                   'PET_BUBBLE_DISMISS_MS': 'dismiss_ms',
                   'PET_BUBBLE_CHARS_PER_SECOND': 'chars_per_second'}
        for key, name in mapping.items():
            if key in fields:
                self.settings[name] = fields[key]
        if 'PET_UI_ANIMATIONS' in fields:
            self.settings['animations'] = str(fields['PET_UI_ANIMATIONS']).lower() not in ('false', '0', 'no', 'off')
        self._remaining_ms = int(self.settings['dismiss_ms'])
        self._dismiss_timer.stop()
        self._cancel_fade_out()
        if any(previous_settings.get(key) != self.settings.get(key)
               for key in ('width', 'preview_chars', 'font_family', 'font_size')):
            self._preview_start = 0
            self._preview_source = ''
            self._stream_height = 0
        if not self.settings['animations']:
            self.motion.cancel()
            self._fade.stop()
            self._fade_mode = ''
            self.setWindowOpacity(1.0)
        self._bg = parse_color(fields.get('PET_BUBBLE_BG_COLOR') or defaults[0], defaults[0])
        self._border = parse_color(fields.get('PET_BUBBLE_BORDER_COLOR') or defaults[1], defaults[1])
        self._text = parse_color(fields.get('PET_BUBBLE_TEXT_COLOR') or defaults[2], defaults[2])
        self._accent = parse_color(fields.get('PET_BUBBLE_ACCENT_COLOR') or defaults[3], defaults[3])
        self._character_name = (settings.get('character') or {}).get('name') or self._character_name
        font = QFont(self.settings['font_family'] or self.font().family(), int(self.settings['font_size']))
        self.label.setFont(font)
        question_font = QFont(font)
        question_font.setWeight(QFont.Weight.Medium)
        self.question.setFont(question_font)
        small_font = QFont(font)
        small_font.setPointSize(max(9, font.pointSize() - 3))
        self.status.setFont(small_font)
        self.caption.setFont(small_font)
        self._update_caption()
        self._shadow_key = None
        self._apply_colors()
        self.typewriter.set_speed(self.settings['chars_per_second'])
        self._update_caption()
        if self._answer_started:
            self._flush()
        elif self.isVisible():
            self.reposition()
        self.update()
        if self.isVisible():
            self._start_dismiss()

    def _update_caption(self):
        state = ('需要检查' if self._failed else '正在回答' if self._active
                 else '正在显示' if self.typewriter.pending else '回答完成')
        self.caption.setText('•  %s  ·  %s' % (self._character_name, state))

    def _transition_source(self):
        if self.settings['animations'] and self.isVisible() and not self.motion.active:
            return self.grab(), QRect(self.geometry())
        return None

    def _tick_dots(self):
        if self._answer_started:
            return
        self._dots = (self._dots + 1) % 4
        self.status.setText(self._progress_text + '·' * self._dots)
        if self.motion.active:
            self.motion.refresh()

    def append_text(self, text):
        text = str(text or '')
        if not text:
            return
        first = not self._answer_started
        if first:
            self._pending_transition = self._transition_source()
        self._thinking_timer.stop()
        self._dismiss_timer.stop()
        self._active = True
        self._answer_started = True
        self.question.hide()
        self.status.hide()
        self.label.show()
        self.caption.show()
        self._update_caption()
        self._full_text += text
        self.typewriter.set_target(self._plain_preview(self._full_text))
        if first:
            self._show_at_pet()
        self.presentation_changed.emit()

    def _display_changed(self, text):
        self._display_text = text
        # 慢速模式的绘制由播放时钟驱动；即时模式合并密集的网络片段。
        if self.typewriter.speed or not self.label.text() or not self._active:
            self._flush_timer.stop()
            self._flush()
        elif not self._flush_timer.isActive():
            self._flush_timer.start()

    def _display_finished(self):
        self._update_caption()
        self._flush()
        self._remaining_ms = self.settings['dismiss_ms']
        self._start_dismiss()
        self.presentation_changed.emit()

    @staticmethod
    def _plain_preview(text):
        # 小卡只作易读预览；网页仍显示完整 Markdown，包括完整代码。
        text = re.sub(r'^\s*```[^\n]*\n?', '', str(text), flags=re.MULTILINE)
        text = re.sub(r'^\s*#{1,6}\s+', '', text, flags=re.MULTILINE)
        text = re.sub(r'\[([^\]]+)\]\([^\n)]*\)', r'\1', text)
        text = re.sub(r'\*{1,2}([^*\n]+)\*{1,2}', r'\1', text)
        text = re.sub(r'(?<!\w)_{1,2}([^_\n]+)_{1,2}(?!\w)', r'\1', text)
        text = text.replace('`', '')
        return re.sub(r'\n{3,}', '\n\n', re.sub(r'[^\S\n]+', ' ', text)).strip()

    def _fit_tail(self, text, width, height):
        limit = int(self.settings['preview_chars'])
        metrics = self.label.fontMetrics()
        # 超出窗口时按大约一行推进，而不是每到一个字就删开头一个字。
        step = max(6, width // max(1, metrics.horizontalAdvance('学')))
        if not text.startswith(self._preview_source):
            self._preview_start = 0
        required = max(0, len(text) - limit)
        if required > self._preview_start:
            self._preview_start = min(len(text), math.ceil(required / step) * step)
        candidate = text[self._preview_start:]
        # 标识符/URL 可能是一整个长单词；允许在必要时按字符换行，
        # 不能因测量出的宽度超过卡片就把 model.bind_tools 的开头删掉。
        while candidate:
            preview = ('…' if len(candidate) < len(text) else '') + candidate
            measured = self.label.measure(preview, width)
            if measured <= height:
                self._preview_source = text
                return preview, max(metrics.height(), measured)
            # 保留最后一小段，避免长标识符或非常小的屏幕返回空字符串。
            drop = min(step, max(1, len(candidate) - 1))
            self._preview_start += drop
            candidate = candidate[drop:]
        return '', metrics.height()

    def _flush(self):
        if not self._answer_started:
            return
        old = self._pending_transition or self._transition_source()
        change_content = self._pending_transition is not None
        self._pending_transition = None
        screen_area = self._screen_area()
        width = max(1, min(int(self.settings['width']) + 2 * self.SHADOW_MARGIN, screen_area.width()))
        text_width = max(1, width - 2 * (self.SHADOW_MARGIN + self.CARD_PADDING))
        metrics = self.label.fontMetrics()
        text_height = min(math.ceil(metrics.lineSpacing() * 1.4) * self.MAX_ANSWER_LINES,
                          max(1, min(self.MAX_HEIGHT, screen_area.height()) - 2 * (self.SHADOW_MARGIN + self.CARD_PADDING) - self.caption.fontMetrics().height() - 10))
        preview, actual_height = self._fit_tail(self._display_text, text_width, text_height)
        # 同一轮只长高不回缩，尾部换行时不会让卡片上下抖动。
        self._stream_height = min(text_height, max(self._stream_height, actual_height))
        self.label.setFixedHeight(self._stream_height)
        if self.label.scroll_enabled:
            self.label.set_scroll_text(self._display_text)
        else:
            self.label.setText(preview)
        self.reposition()
        if old and (change_content or old[1] != self.geometry()):
            self.motion.transition(*old)

    def show_text(self, text):
        self.complete(text)

    def can_replay_answer(self):
        """隐藏只收起窗口；本次运行中最近一轮成功回答仍留在内存里。"""
        return (self._answer_started and bool(self._full_text.strip())
                and not self._active and not self.typewriter.pending and not self._failed)

    def replay_answer(self):
        """显式回看直接显示全文预览，不重新逐字播放或变更 session_id。"""
        if not self.can_replay_answer():
            return False
        self._hovered = False
        self.label.reset_scroll()
        self.complete(self._full_text, immediate=True)
        return True

    def complete(self, text, *, immediate=False):
        self._failed = False
        if not self._answer_started:
            self._pending_transition = self._transition_source()
        self._thinking_timer.stop()
        self._flush_timer.stop()
        self._active = False
        self._answer_started = True
        # done 携带的是全文，应替换片段缓存，不能再 += 全文造成回答重复。
        self._full_text = str(text or '')
        self.question.hide()
        self.status.setText('回答已完成')
        self.status.hide()
        self.label.show()
        self.caption.show()
        # done 只确认接收完成；桌边尚未显示的内容继续排队，不阻塞网页。
        self.typewriter.set_target(self._plain_preview(self._full_text), complete=True, immediate=immediate)
        self._update_caption()
        self._flush()
        self._show_at_pet()
        self._remaining_ms = self.settings['dismiss_ms']
        self._start_dismiss()
        self.presentation_changed.emit()

    def show_error(self, error):
        # 异常详情属于网页的错误记录，不将可能含配置值的原始异常贴在桌面。
        self.label.reset_scroll()
        self.complete('这次没有完成，点击气泡查看错误信息。', immediate=True)
        self.status.setText('需要检查')
        self._failed = True
        self._update_caption()
        if self.motion.active:
            self.motion.refresh()

    def show_task_progress(self, text):
        self._progress_text = ' '.join(str(text or '').split())[:60] or '正在处理'
        if not self._answer_started:
            self.status.setText(self._progress_text)
            if self.motion.active:
                self.motion.refresh()

    def show_trace_progress(self, record):
        self._last_trace = dict(record or {})
        if self._answer_started:
            return
        label = self._last_trace.get('label') or self._last_trace.get('title') or ''
        if label:
            done = self._last_trace.get('status') in ('success', 'complete')
            self.show_task_progress(str(label)[:40] + (' · 已完成' if done else ' · 执行中'))

    def _start_dismiss(self):
        if (self.isVisible() and not self.motion.active and not self._active
                and not self.typewriter.pending and not self._hovered
                and not self.pin.isChecked() and self._remaining_ms > 0):
            self._dismiss_timer.start(self._remaining_ms)

    def _pin_changed(self, pinned):
        self.pin.setText('已固定' if pinned else '固定')
        if pinned:
            self._dismiss_timer.stop()
            self._cancel_fade_out()
        else:
            self._remaining_ms = self.settings['dismiss_ms']
            self._start_dismiss()

    def _cancel_fade_out(self):
        if self._fade_mode == 'out':
            self._fade.stop()
            self._fade_mode = ''
            self.setWindowOpacity(1.0)

    def _fade_out(self):
        if self._active or self.typewriter.pending or self._hovered or self.pin.isChecked():
            return
        if not self.settings['animations']:
            self.hide()
            return
        self._fade.stop()
        self.motion.cancel()
        self._fade_mode = 'out'
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _fade_finished(self):
        if self._fade_mode == 'out' and not self._active and not self.typewriter.pending and not self._hovered:
            self.hide()
        self._fade_mode = ''

    def enterEvent(self, event):
        self._hovered = True
        self._dismiss_timer.stop()
        self._cancel_fade_out()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        # 每次离开均有完整阅读缓冲时间，而不是继续上次剩余的几毫秒。
        self._remaining_ms = self.settings['dismiss_ms']
        self._start_dismiss()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_chat.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        # 子标签不接收鼠标事件，整张卡统一接收滚轮；无需抢键盘焦点。
        pixels = event.pixelDelta().y()
        angle = event.angleDelta().y()
        if not self._answer_started or not (pixels or angle):
            event.ignore()
            return
        self._flush_timer.stop()
        self._flush()
        self.motion.cancel()
        self._hovered = True
        self._dismiss_timer.stop()
        self._cancel_fade_out()
        self.label.set_scroll_text(self._display_text)
        # 触控板直接使用像素距离；普通滚轮每一格（120）移动约三行。
        delta = pixels or angle / 120 * self.label.fontMetrics().lineSpacing() * 1.4 * 3
        self.label.scroll_by(-delta)
        event.accept()

    def _screen_area(self):
        pet = self.pet.companion_geometry() if hasattr(self.pet, 'companion_geometry') else self.pet.frameGeometry()
        screen = QGuiApplication.screenAt(pet.center()) or self.pet.screen()
        return screen.availableGeometry().adjusted(8, 8, -8, -8)

    def reposition(self):
        pet = self.pet.companion_geometry() if hasattr(self.pet, 'companion_geometry') else self.pet.frameGeometry()
        area = self._screen_area()
        width = max(1, min(int(self.settings['width']) + 2 * self.SHADOW_MARGIN, area.width()))
        self.question.setFixedHeight(self.question.fontMetrics().height() + 2)
        self.status.setFixedHeight(self.status.fontMetrics().height() + 2)
        self.caption.setFixedHeight(self.caption.fontMetrics().height() + 2)
        if self._answer_started:
            content_height = self.label.height() + self.caption.height() + self.layout_box.spacing()
        else:
            content_height = self.status.height()
            if self.question.text():
                content_height += self.question.height() + self.layout_box.spacing()
            if not self.caption.isHidden():
                content_height += self.caption.height() + self.layout_box.spacing()
        height = max(1, min(content_height + 2 * (self.SHADOW_MARGIN + self.CARD_PADDING), self.MAX_HEIGHT, area.height()))
        self.setFixedSize(width, height)
        w, h = self.width(), self.height()
        candidates = [
            (pet.center().x() - w // 2, pet.top() - h - 2, 'bottom'),
            (pet.right() + 10, pet.center().y() - h // 2, 'none'),
            (pet.left() - w - 10, pet.center().y() - h // 2, 'none'),
            (pet.center().x() - w // 2, pet.bottom() + 10, 'top'),
        ]
        selected = next((p for p in candidates if area.left() <= p[0] and p[0] + w - 1 <= area.right()
                         and area.top() <= p[1] and p[1] + h - 1 <= area.bottom()), candidates[0])
        x, y, self._tail_side = selected
        self.move(max(area.left(), min(x, area.right() - w + 1)), max(area.top(), min(y, area.bottom() - h + 1)))
        self.layout_box.activate()
        self.update()
        if self.motion.active:
            self.motion.refresh()

    def _show_at_pet(self, reveal=False):
        was_visible = self.isVisible()
        self._cancel_fade_out()
        self.reposition()
        self.show()
        self.raise_()
        if (reveal or not was_visible) and self.settings['animations']:
            self._fade.stop()
            self._fade_mode = ''
            self.motion.reveal()

    def card_rect(self):
        """实际卡片边界；窗口外围留白用于阴影。"""
        pad = self.SHADOW_MARGIN
        return QRectF(self.rect()).adjusted(pad, pad, -pad, -pad)

    def _shadow(self):
        radius = float(self.settings['border_radius'])
        strength = max(0, min(24, int(self.settings.get('shadow', 10))))
        ratio = self.devicePixelRatioF()
        key = (self.width(), self.height(), radius, strength, ratio)
        if key != self._shadow_key:
            cache = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            cache.setDevicePixelRatio(ratio)
            cache.fill(Qt.GlobalColor.transparent)
            painter = QPainter(cache)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            if strength:
                for spread in range(16, 0, -1):
                    alpha = round(strength * .22 * math.exp(-spread * spread / 120))
                    painter.setBrush(QColor(30, 39, 60, alpha))
                    rect = self.card_rect().translated(0, 4).adjusted(-spread, -spread, spread, spread)
                    painter.drawRoundedRect(rect, radius + spread, radius + spread)
            painter.end()
            self._shadow_cache, self._shadow_key = cache, key
        return self._shadow_cache

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.drawPixmap(0, 0, self._shadow())
        rect = self.card_rect()
        path = QPainterPath()
        path.addRoundedRect(rect, float(self.settings['border_radius']), float(self.settings['border_radius']))
        painter.fillPath(path, self._bg)
        painter.setPen(QPen(self._border, 1.0))
        painter.drawPath(path)

    def hideEvent(self, event):
        self.typewriter.reset()
        self.motion.cancel()
        self._thinking_timer.stop()
        self._dismiss_timer.stop()
        self._flush_timer.stop()
        self._fade.stop()
        self._fade_mode = ''
        self.setWindowOpacity(1.0)
        super().hideEvent(event)
        self.presentation_changed.emit()
