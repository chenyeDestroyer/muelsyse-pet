"""角色显示与鼠标交互，气泡和聊天窗口由独立组件管理。"""

import os
import time
from pathlib import Path
from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent, QPixmap, QRegion
from PySide6.QtWidgets import QLabel, QMenu
from ui.chat_window import ChatWindow
from ui.speech_bubble import SpeechBubble
from ui.presentation_controller import PresentationController
from ui.pet_animation import PetAnimation
from ui.pet_animation import resolve_asset_path
from ui.ark_pack_adapter import load_ark_pack
from character_profile import get_character
from ui.pet_chat_launcher import PetChatLauncher
from ui.pet_composer import PetComposer
from ui.pet_composer_controller import PetComposerController
from ui.idle_behavior import IdleBehavior

_LEGACY_IMAGE = Path(__file__).resolve().parents[2] / "立绘库" / "缪尔赛思_精一立绘.png"
DEFAULT_IMAGE = (_LEGACY_IMAGE if _LEGACY_IMAGE.is_file() else
                 Path(__file__).resolve().parents[1] / "assets" / "default-pet.svg")
PET_HEIGHT = 360  # 小练习：改成 480，重新运行，观察变化。

class DesktopPet(QLabel):
    """QLabel 本来用来显示图片；没有父窗口时，它自己就是窗口。"""
    closing = Signal()
    activity = Signal()

    def __init__(self, image_path: Path, height: int = PET_HEIGHT, runtime=None, web_service=None):
        super().__init__()
        self.setWindowTitle("缪尔赛思 · 学习陪伴")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint  # 去掉标题栏和边框
            | Qt.WindowType.WindowStaysOnTopHint  # 留在普通窗口上方
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        if height <= 0:
            raise ValueError("图片高度必须大于 0")
        character = get_character()
        self._character = character
        self._fallback_height = height
        height = int(character.get('pet_height') or height)
        self._base_image_path = Path(image_path)
        self._height = height
        self._resource_signature = None
        self._behavior_signature = None
        self._appearance_signature = None
        self._sleep_after_ms = int(os.getenv('PET_SLEEP_AFTER_MS', '60000'))
        self.setWindowTitle(character['name'] + ' · 学习陪伴')
        pack_dir = resolve_asset_path(character.get('animation_pack', ''))
        if pack_dir is not None:
            pack = load_ark_pack(pack_dir)
            picture = QPixmap(pack.display_size(height))
            picture.fill(Qt.GlobalColor.transparent)
        else:
            picture = QPixmap(str(image_path))
            if picture.isNull():
                raise ValueError(f"无法读取立绘，请检查图片路径：{image_path}")
            picture = picture.scaledToHeight(height, Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(picture)
        self.setFixedSize(picture.size())
        self._static_body_rect = self._picture_body_rect(picture)
        self.setToolTip("单击互动 · 对话小球聊天 · 左键拖动 · 右键菜单")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.drag_offset: QPoint | None = None
        self.press_global: QPoint | None = None
        self.was_dragged = False
        self._drag_return_state = 'idle'
        self._last_interaction = time.monotonic()
        self.runtime, self.web_service = runtime, web_service
        self.animation = PetAnimation(self, picture, ark_pack_dir=pack_dir,
                                      ark_state_map=character.get('animation_map'))
        if runtime is None:
            # 保留旧课堂示例 / 测试的入口；正式 main 使用共享内核的小聊天框。
            self.chat = ChatWindow(self)
        else:
            from ui.compact_chat import CompactChat
            self.chat = CompactChat(self, runtime)
            self.chat.open_web.connect(self.open_web)
        self.bubble = SpeechBubble(self)
        self.presentation = PresentationController(self, self.chat, self.bubble)
        self.composer = PetComposer(self)
        self.composer_controller = PetComposerController(self)
        self.launcher = PetChatLauncher(self)
        from ui.study_choices import StudyChoices
        self.study_choices = StudyChoices(self)
        self.voice = None
        if runtime is not None:
            from ui.voice_controller import VoiceController
            self.voice = VoiceController(self, runtime)
            self.launcher.attach_voice(self.voice)
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setSingleShot(True)
        self._sleep_timer.timeout.connect(self._enter_sleep)
        self.idle_behavior = IdleBehavior(self, character)
        self.activity.connect(self._note_interaction)
        self._runtime_activity_listener = None
        if runtime is not None:
            self._runtime_activity_listener = lambda event: (
                self.activity.emit() if event.get('type') in ('start', 'done', 'error') else None)
            runtime.add_listener(self._runtime_activity_listener)
        self.chat.request_started.connect(self._note_interaction)
        self.chat.client.succeeded.connect(lambda _: self._note_interaction())
        self.chat.client.failed.connect(lambda _: self._note_interaction())
        if runtime is not None:
            self.apply_settings(runtime.snapshot().get('settings') or {})
            self.chat.client.settings_changed.connect(self.apply_settings)
            self.chat.snapshot_loaded.connect(lambda data: self.apply_settings(data.get('settings') or {}))

        # 使用可用桌面区域，给任务栏留出位置。
        screen = self.screen().availableGeometry()
        # 下方同时给小球与空输入条留足空间；主动拖到边缘时组件自行避让。
        bottom_margin = max(30, self.launcher.orb.height() + 24, self.composer.height() + 24)
        self.move(screen.right() - self.width() - 30, screen.bottom() - self.height() - bottom_margin)
        self.setToolTip('单击互动 · 对话小球聊天 · 双击应用 · 拖动移动 · 右键菜单')
        self._note_interaction()

    def _note_interaction(self, *, wake=True):
        """一次实际互动会唤醒桌宠，并重新开始一分钟倒计时。"""
        self._last_interaction = time.monotonic()
        self.idle_behavior.interaction(wake=wake)
        if wake and self.animation.state == 'sleep':
            self.animation.set_state('idle')
        if self.idle_behavior.enabled:
            self._sleep_timer.stop()
        elif self.animation.ark_adapter is not None:
            interval = self._sleep_after_ms
            self._sleep_timer.start(max(1000, interval))

    def _enter_sleep(self):
        if self.idle_behavior.enabled:
            return  # 随机模式由短睡调度器管理，不再被旧一分钟计时器覆盖。
        if self.animation.ark_adapter is None:
            return
        busy = self.runtime is not None and self.runtime.snapshot().get('busy')
        if self.animation.state != 'idle' or busy:
            self._sleep_timer.start(max(1000, self._sleep_after_ms))
            return
        self.animation.set_state('sleep')

    def start_opening_greeting(self):
        """由 main 在窗口显示后调用，延迟启动模型问候和气泡动画。"""
        self.presentation.start_opening_greeting()
        self.animation.set_state('idle')

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            # 按下时还不知道是单击还是拖动；不要先睡眠→待机再切一次动作。
            self._note_interaction(wake=False)
            self._drag_return_state = (self.animation.state
                                       if self.animation.state in ('idle', 'thinking', 'speaking')
                                       else 'idle')
            # 偏移量 = 鼠标屏幕坐标 - 窗口左上角屏幕坐标。
            self.press_global = event.globalPosition().toPoint()
            self.drag_offset = self.press_global - self.pos()
            self.was_dragged = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            self._note_interaction()
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        if self.drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            current = event.globalPosition().toPoint()
            if self.press_global is not None and (current - self.press_global).manhattanLength() > 5:
                self.was_dragged = True
            if self.was_dragged:
                self._note_interaction(wake=False)
                if self.animation.ark_adapter is not None and self.animation.state != 'move':
                    # 拖动期间若聊天状态已更新，以最新状态作为放下后的返回动作。
                    self._drag_return_state = (self.animation.state
                                               if self.animation.state in ('idle', 'thinking', 'speaking')
                                               else 'idle')
                    self.animation.set_state('move')
                self.move(current - self.drag_offset)
                self.launcher.update_hover(current)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._note_interaction(wake=False)
            clicked = self.drag_offset is not None and not self.was_dragged
            self.drag_offset = None
            self.press_global = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self.was_dragged and self.animation.state == 'move':
                # 恢复离开前的播放位置，避免每次放下都重播片头的静止帧。
                self.animation.set_state(self._drag_return_state, resume=True)
            if clicked:
                if self.animation.state in ('idle', 'sleep'):
                    self.animation.set_state('touch')
            elif self.was_dragged:
                self.launcher.update_hover(event.globalPosition().toPoint())
        super().mouseReleaseEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        if hasattr(self, 'bubble') and self.bubble.isVisible():
            self.bubble.reposition()
        if hasattr(self, 'presentation') and self.presentation.opening.isVisible():
            self.presentation.opening.reposition()
        if hasattr(self, 'chat') and self.chat.isVisible() and hasattr(self.chat, 'reposition'):
            self.chat.reposition()
        if hasattr(self, 'launcher'):
            self.launcher.reposition()
        if hasattr(self, 'study_choices') and self.study_choices.isVisible():
            self.study_choices.reposition()

    def closeEvent(self, event):
        self.idle_behavior.close()
        self._sleep_timer.stop()
        if self.voice is not None:
            self.voice.close()
        self.launcher.close()
        self.study_choices.close()
        if self.runtime is not None and self._runtime_activity_listener is not None:
            self.runtime.remove_listener(self._runtime_activity_listener)
            self._runtime_activity_listener = None
        self.presentation.close()
        self.animation.close()
        self.bubble.hide_preview()
        if hasattr(self.chat, 'dispose'):
            self.chat.dispose()
        else:
            self.chat.close()
        self.closing.emit()
        super().closeEvent(event)

    def open_chat_from_orb(self, origin=None):
        """小球是聊天入口；睡眠点击直接互动，不先切一次待机。"""
        self._note_interaction(wake=False)
        if self.animation.state in ('idle', 'sleep'):
            self.animation.set_state('touch')
        self.presentation.dismiss_opening()
        self.composer_controller.sync()
        self.composer.open_from_orb(origin)

    def show_chat(self, *, wake=True):
        self._note_interaction(wake=wake)
        # QDialog 是非模态窗口：聊天窗口出现后，桌宠仍能拖动。
        self.presentation.dismiss_opening()
        self.composer.dismiss(immediate=True)  # 打开历史窗不会删除未发送草稿。
        self.chat.show()
        if hasattr(self.chat, 'reposition'):
            self.chat.reposition()
        self.chat.raise_()
        self.chat.activateWindow()
        self.chat.input.setFocus()

    @staticmethod
    def _picture_body_rect(picture):
        """静态图片只在加载时计算一次透明边界，不逐帧扫描。"""
        region = QRegion(picture.mask()).boundingRect()
        return region if not region.isEmpty() else picture.rect()

    def companion_geometry(self):
        """返回角色站立范围的屏幕坐标，给所有桌边组件作为锚点。"""
        adapter = self.animation.ark_adapter
        if adapter is not None and hasattr(adapter, 'reference_rect'):
            local = adapter.reference_rect(self.size()).toAlignedRect()
        else:
            local = self._static_body_rect
        return QRect(self.mapToGlobal(local.topLeft()), local.size())

    def companion_hover_geometry(self):
        """休眠可能躺宽了：鼠标判断用当前动作，组件位置仍用站立锚点。"""
        adapter = self.animation.ark_adapter
        state = getattr(self.animation, '_ark_state', None)
        if adapter is not None and state is not None and hasattr(adapter, 'pack'):
            local = adapter._frame_rect(adapter.pack.states[state], self.size()).toAlignedRect()
            return QRect(self.mapToGlobal(local.topLeft()), local.size())
        return self.companion_geometry()

    def open_web(self, settings=False, *, session_id=None):
        if self.web_service is None:
            self.show_chat()
            return
        target = session_id or (self.runtime.active_session_id if self.runtime else '')
        opener = getattr(self.web_service, 'open_application', None)
        if opener:
            opener(self.web_service.chat_url(target or None, settings=settings))
        else:
            self.show_chat()

    def apply_settings(self, settings):
        character = settings.get('running_character') or settings.get('character') or get_character()
        # 已经开始的问候属于旧资料；切换伙伴/问候配置时取消旧回答和动作。
        opening_keys = ('name', 'greeting', 'persona', 'animation_pack', 'opening')
        if any(self._character.get(key) != character.get(key) for key in opening_keys):
            self.presentation.dismiss_opening()
        self._character = character
        name = character.get('name') or '缪尔赛思'
        self.setWindowTitle(name + ' · 学习陪伴')
        values = {field['key']: field.get('value') for field in settings.get('fields', [])}
        appearance = (settings.get('theme'), name, tuple(sorted(
            (key, value) for key, value in values.items()
            if key.startswith(('PET_BUBBLE_', 'PET_OPENING_')) or key == 'PET_UI_ANIMATIONS')))
        if appearance != self._appearance_signature:
            self.bubble.apply_theme(settings)
            self.presentation.opening.apply_theme(settings)
            self._appearance_signature = appearance
        self.launcher.apply_settings(settings)
        height = int(character.get('pet_height') or values.get('PET_HEIGHT') or self._fallback_height)
        self._sleep_after_ms = int(values.get('PET_SLEEP_AFTER_MS') or self._sleep_after_ms)
        signature = (character.get('avatar'), character.get('animation_pack'),
                     repr(character.get('animation_map')), repr(character.get('animations')),
                     height, values.get('PET_UI_ANIMATIONS'))
        if signature != self._resource_signature:
            try:
                self.idle_behavior.cancel()
                folder = resolve_asset_path(character.get('animation_pack', ''))
                if folder:
                    pack = load_ark_pack(folder)
                    picture = QPixmap(pack.display_size(height))
                    picture.fill(Qt.GlobalColor.transparent)
                else:
                    avatar = resolve_asset_path(character.get('avatar')) or self._base_image_path
                    picture = QPixmap(str(avatar))
                    if picture.isNull():
                        raise ValueError(f'无法读取立绘：{avatar}')
                    picture = picture.scaledToHeight(height, Qt.TransformationMode.SmoothTransformation)
                bottom = self.y() + self.height()
                center = self.x() + self.width() / 2
                self.animation.reload(character, picture)
                self._static_body_rect = self._picture_body_rect(picture)
                self.setFixedSize(picture.size())
                # reload 的第一帧按旧尺寸绘制；新尺寸确定后再绘制一次。
                self.animation.set_state(self.animation.state)
                self.move(round(center - self.width() / 2), bottom - self.height())
                self._height = height
                self._resource_signature = signature
                self.setToolTip('单击互动 · 对话小球聊天 · 双击应用 · 拖动移动 · 右键菜单')
            except (ValueError, OSError) as error:
                self.setToolTip(f'新素材未能载入，保留原桌宠：{error}')
                print(f'桌宠热重载失败：{error}')
        behavior_signature = (repr(character.get('behavior')), character.get('animation_pack'),
                              settings.get('active_character'), height, values.get('PET_UI_ANIMATIONS'))
        if behavior_signature != self._behavior_signature:
            self.idle_behavior.configure(character)
            self._behavior_signature = behavior_signature
        if self.idle_behavior.enabled:
            self._sleep_timer.stop()
        elif self.animation.ark_adapter is not None and self.animation.state != 'sleep':
            remaining = self._sleep_after_ms - int((time.monotonic() - self._last_interaction) * 1000)
            self._sleep_timer.start(max(1, remaining))
        elif self.animation.ark_adapter is None:
            self._sleep_timer.stop()
        if self.bubble.isVisible():
            self.bubble.reposition()
        if self.chat.isVisible() and hasattr(self.chat, 'reposition'):
            self.chat.reposition()
        self.launcher.reposition()

    def enterEvent(self, event):
        if self.animation.state == 'sleep':
            # 鼠标路过不算唤醒：保持睡眠，也不弹出闲置问候。
            super().enterEvent(event)
            return
        # 悬停只交给 launcher 显示操作小球，不重放问候或历史回答。
        self._note_interaction()
        super().enterEvent(event)

    def show_last_answer(self):
        """只有明确点击菜单才回看；不调用模型，也不改变回答的会话归属。"""
        if self.bubble.can_replay_answer():
            self.presentation.dismiss_opening()
            self.bubble.replay_answer()

    def mouseDoubleClickEvent(self, event):
        self._note_interaction()
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_web()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):
        self._note_interaction()
        menu = QMenu(self)
        replay = menu.addAction('查看上一条回答', self.show_last_answer)
        replay.setEnabled(self.bubble.can_replay_answer())
        menu.addAction('桌边聊天', self.show_chat)
        menu.addAction('打开应用聊天', self.open_web)
        menu.addAction('设置', lambda: self.open_web(settings=True))
        menu.addSeparator()
        exit_action = menu.addAction('退出' + get_character().get('name', '桌宠'))
        exit_action.triggered.connect(self.close)
        menu.exec(event.globalPos())
