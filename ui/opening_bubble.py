"""启动问候复用回答卡片的外观与浮现动画，生成流程仍由 presentation 管理。"""

from PySide6.QtCore import Qt

from pet_config import get_bubble_settings, get_opening_greeting_settings
from ui.speech_bubble import SpeechBubble


class OpeningBubble(SpeechBubble):
    """同一张纸卡的问候变体；没有聊天点击行为，也不绑定会话请求。"""

    MAX_ANSWER_LINES = 30  # 实际高度仍受问候高度上限和屏幕可用空间约束。

    def __init__(self, parent_pet):
        super().__init__(parent_pet)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip('')
        self.apply_theme({'theme': 'codex'})

    @property
    def _big_visible(self):
        """兼容旧课程的可见性检查；现在没有独立的小圆泡阶段。"""
        return self.isVisible()

    def apply_theme(self, settings):
        opening = get_opening_greeting_settings()
        chat = get_bubble_settings()
        fields = {field['key']: field.get('value') for field in settings.get('fields', [])}

        def value(key, name):
            return fields.get('PET_OPENING_' + key, opening[name])

        # 把问候的独立配置转换成公共卡片的配置，不修改全局环境和聊天气泡。
        mapped = dict(fields)
        for opening_key, name, card_key in (
            ('BUBBLE_WIDTH', 'bubble_width', 'WIDTH'),
            ('FONT_SIZE', 'font_size', 'FONT_SIZE'),
            ('BORDER_RADIUS', 'border_radius', 'RADIUS'),
            ('DISMISS_MS', 'dismiss_ms', 'DISMISS_MS'),
        ):
            mapped['PET_BUBBLE_' + card_key] = value(opening_key, name)
        for key, name in (('FONT_FAMILY', 'font_family'), ('TEXT_COLOR', 'text_color'),
                          ('BG_COLOR', 'background_color'), ('BORDER_COLOR', 'border_color')):
            mapped['PET_BUBBLE_' + key] = (value(key, name)
                or fields.get('PET_BUBBLE_' + key, chat[name]))

        animation = fields.get('PET_OPENING_ANIMATIONS', opening['animations'])
        if animation == '':
            animation = fields.get('PET_UI_ANIMATIONS', chat['animations'])
        animated = str(animation).lower() not in ('false', '0', 'no', 'off')
        interval = int(value('TYPEWRITER_MS', 'typewriter_interval_ms'))
        mapped['PET_UI_ANIMATIONS'] = animated
        mapped['PET_BUBBLE_CHARS_PER_SECOND'] = (
            max(1, min(60, round(1000 / interval))) if animated and interval > 0 else 0)
        mapped['PET_BUBBLE_PREVIEW_CHARS'] = 1000

        padding = int(value('PADDING', 'padding'))
        height = int(value('BUBBLE_HEIGHT', 'bubble_height')) + 2 * self.SHADOW_MARGIN
        if self.CARD_PADDING != padding or self.MAX_HEIGHT != height:
            self._stream_height = self._preview_start = 0
            self._preview_source = ''
        self.CARD_PADDING = padding
        self.MAX_HEIGHT = height
        inset = self.SHADOW_MARGIN + padding
        self.layout_box.setContentsMargins(inset, inset, inset, inset)
        super().apply_theme({**settings, 'fields': [
            {'key': key, 'value': item} for key, item in mapped.items()]})

    def _update_caption(self):
        self.caption.setText('•  %s  ·  见面问候' % self._character_name)

    def start_animation(self):
        """先浮现轻量状态卡，等待模型或本地兜底问候。"""
        self.begin_request()
        self._progress_text = '准备和你打个招呼'
        self.status.setText(self._progress_text + '…')
        self.caption.show()
        self._update_caption()
        self.reposition()

    def show_text(self, text):
        if not self.isVisible():
            self.start_animation()
        self.complete(str(text or '').strip())

    def mouseReleaseEvent(self, event):
        event.ignore()
