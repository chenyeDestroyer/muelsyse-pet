"""可选状态资源：帧序列目录或单个 GIF。没有动画文件时保留静态立绘与轻微呼吸效果。

配置路径可以是两种：
- 目录：读取目录下的 PNG/WebP 帧，按文件名自然顺序播放；可选的 play.json 调节帧率。
- 文件：仍是 GIF，沿用旧的 QMovie 播放方式，兼容已有配置。
"""

import json
import os
import re
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPropertyAnimation, QEasingCurve, Qt, QTimer, Signal
from PySide6.QtGui import QMovie, QPixmap, QTransform

from character_profile import get_character
from pet_config import PROJECT_DIR
from ui.ark_pack_adapter import ArkFrameAdapter, load_ark_pack


DEFAULT_INTERVAL_MS = 80
MIN_INTERVAL_MS = 20
MAX_INTERVAL_MS = 2000
META_FILE = 'play.json'
FRAME_SUFFIXES = ('.png', '.webp')
TOUCH_RECOVER_MS = 850
_DIGITS = re.compile(r'(\d+)')


def natural_key(path):
    """让 2.png 排在 10.png 前面。数字段与文本段分别比较，避免 int 和 str 互比。"""
    return [(1, int(part), '') if part.isdigit() else (0, 0, part)
            for part in _DIGITS.split(path.stem)]


def resolve_asset_path(text):
    """相对路径以项目根为基准，绝对路径和 ~ 直接使用；空白视为未配置。"""
    text = (text or '').strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path


def read_play_meta(folder):
    """读取帧目录里的 play.json；缺失或损坏时使用默认值，不让坏配置拖垮播放。"""
    meta = {'interval_ms': DEFAULT_INTERVAL_MS, 'loop': True}
    try:
        raw = json.loads((folder / META_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError):
        return meta
    if not isinstance(raw, dict):
        return meta
    interval = raw.get('interval_ms')
    if isinstance(interval, (int, float)) and not isinstance(interval, bool):
        meta['interval_ms'] = max(MIN_INTERVAL_MS, min(MAX_INTERVAL_MS, int(interval)))
    meta['loop'] = bool(raw.get('loop', True))
    return meta


class PetAnimation(QObject):
    state_changed = Signal(str)
    action_finished = Signal(str)
    def __init__(self, pet, static_picture, ark_pack_dir=None, ark_state_map=None):
        super().__init__(pet)
        self.pet, self.static_picture = pet, static_picture
        self.ark_adapter = ArkFrameAdapter(load_ark_pack(ark_pack_dir)) if ark_pack_dir else None
        if self.ark_adapter is not None:
            self.static_picture = self.ark_adapter.render(self.ark_adapter.pack.default_state, 0, pet.size())
        self.ark_state_map = dict(ark_state_map or {})
        self._ark_state = None
        self.explicit_action = None
        self._action_once = False
        self._action_resume_idle = True
        self._return_prepared = False
        self.playback_revision = 0
        self._mirrored = False
        self.last_error = None
        self.state = 'idle'
        self.frames: list[QPixmap] = []
        self.meta = {'interval_ms': DEFAULT_INTERVAL_MS, 'loop': True}
        self.movie = None
        self._index = 0
        self._resume_offsets = {}
        self._started_at = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._touch_timer = QTimer(self)
        self._touch_timer.setSingleShot(True)
        self._touch_timer.timeout.connect(lambda: self.set_state('idle', resume=True))
        self.breathing = QPropertyAnimation(pet, b'windowOpacity', self)
        self.breathing.setDuration(2600)
        self.breathing.setStartValue(0.96)
        self.breathing.setEndValue(1.0)
        self.breathing.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.breathing.setLoopCount(-1)

    def set_state(self, state, resume=False, *, _action=None, _once=False, _resume_idle=True):
        previous_state = self.state
        # 离开循环动作时记住相位；拖动回来接着播，不再经历开头的停留。
        if self._ark_state is not None and self.state != 'touch' and self.explicit_action is None:
            source = self.ark_adapter.pack.states[self._ark_state]
            duration = source.count / self.ark_adapter.pack.fps
            self._resume_offsets[self.state] = max(0, time.monotonic() - self._started_at) % duration
        self.state = state
        self.playback_revision += 1
        self.explicit_action, self._action_once = _action, _once
        self._action_resume_idle = _resume_idle
        self._return_prepared = False
        self._touch_timer.stop()
        self.breathing.stop()
        self.pet.setWindowOpacity(1.0)
        self._clear_media()
        enabled = os.getenv('PET_UI_ANIMATIONS', 'true').lower() not in ('false', '0', 'no', 'off')
        if enabled and self.ark_adapter is not None:
            try:
                self._play_ark_state(state, resume=resume)
                self.last_error = None
            except ValueError as error:
                self.last_error = str(error)
                print(f'动画包播放失败：{error}')
        else:
            character = get_character()
            path = resolve_asset_path((character.get('animations') or {}).get(state, ''))
            if enabled and path is not None:
                if path.is_dir():
                    self._play_frames(path)
                elif path.is_file():
                    self._play_movie(path)
        self._apply_fallback(enabled)
        if state == 'touch' and self._ark_state is None:
            self._touch_timer.start(TOUCH_RECOVER_MS)
        if state != previous_state:
            self.state_changed.emit(state)

    def play_action(self, action, *, logical_state='idle', once=True, resume_idle=True):
        """素材可以是 special，逻辑上仍为 idle；小球仍能正常接收互动。"""
        if self.ark_adapter is None or action not in self.ark_adapter.pack.states:
            return False
        if os.getenv('PET_UI_ANIMATIONS', 'true').lower() in ('false','0','no','off'):
            return False
        self.set_state(logical_state, _action=action, _once=once, _resume_idle=resume_idle)
        return self._ark_state == action

    def prepare_actions(self, actions):
        if self.ark_adapter is not None:
            self.ark_adapter.prepare_actions(actions, self.pet.size(), frame_count=12)

    def prepare_idle(self):
        if self.ark_adapter is not None:
            pack = self.ark_adapter.pack
            self.prepare_actions((self.ark_state_map.get('idle', pack.resolve_state('idle')),))

    def time_to_cycle_end(self):
        """按素材原始帧数/帧率等到本轮尾部，不裁掉片头或片尾的自然停顿。"""
        if self._ark_state is None:
            return 0.0
        duration = self.ark_adapter.pack.states[self._ark_state].count / self.ark_adapter.pack.fps
        elapsed = max(0.0, time.monotonic() - self._started_at)
        return duration - elapsed % duration

    def set_facing(self, mirrored=False):
        """只翻转角色像素，窗口与文字组件的几何位置不变。"""
        if self._mirrored == bool(mirrored):
            return
        self._mirrored = bool(mirrored)
        if self._ark_state is not None:
            self._show_pixmap(self.ark_adapter.render(self._ark_state, self._index, self.pet.size()))

    def _show_pixmap(self, picture):
        if self._mirrored:
            picture = picture.transformed(QTransform().scale(-1, 1))
        self.pet.setPixmap(picture)

    def reload(self, character=None, static_picture=None):
        """先装载新包，成功后替换旧包；保持当前动作。"""
        character = character if character is not None else get_character()
        folder = resolve_asset_path(character.get('animation_pack', ''))
        adapter = ArkFrameAdapter(load_ark_pack(folder)) if folder else None
        if adapter is not None:
            target = static_picture.size() if static_picture is not None else self.pet.size()
            static_picture = adapter.render(adapter.pack.default_state, 0, target)
        if self.ark_adapter is not None:
            self.ark_adapter.clear()
        self._clear_media()
        self._resume_offsets.clear()
        self.ark_adapter = adapter
        self.ark_state_map = dict(character.get('animation_map') or {})
        if static_picture is not None:
            self.static_picture = static_picture
        self.set_state(self.state)

    def _clear_media(self):
        self._timer.stop()
        if self.ark_adapter is not None:
            self.ark_adapter.cancel_prefetch()
        self.frames = []
        self._index = 0
        self._ark_state = None
        if self.movie is not None:
            self.movie.stop()
            self.pet.setMovie(None)
            self.movie.deleteLater()
            self.movie = None

    def _play_ark_state(self, ui_state, resume=False):
        pack = self.ark_adapter.pack
        source_state = self.explicit_action or self.ark_state_map.get(ui_state, pack.resolve_state(ui_state))
        if source_state not in pack.states:
            source_state = pack.default_state
        # 第一张成功绘制后再标记为正在播放；损坏图片可回退到静态图。
        source = pack.states[source_state]
        offset = self._resume_offsets.get(ui_state, 0) if resume and ui_state != 'touch' and self.explicit_action is None else 0
        offset %= source.count / pack.fps
        self._index = int(offset * pack.fps) % source.count
        first = self.ark_adapter.render(source_state, self._index, self.pet.size())
        self._show_pixmap(first)
        self._ark_state = source_state
        self._started_at = time.monotonic() - offset
        self.ark_adapter.prefetch(source_state, self._index + 1, self.pet.size(),
                                  loop=not self._action_once and ui_state != 'touch')
        self._timer.start(pack.interval_ms)

    def _play_frames(self, folder):
        """按自然顺序装载帧序列；帧为空就静默退回静态立绘。"""
        target = self.pet.size()
        frames = []
        for path in sorted(folder.iterdir(), key=natural_key):
            if not path.is_file() or path.suffix.lower() not in FRAME_SUFFIXES:
                continue
            picture = QPixmap(str(path))
            # 各状态沿用同一张画布；缩放到窗口尺寸等价于旧 GIF 的 setScaledSize。
            if not picture.isNull():
                frames.append(picture.scaled(target, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
        if not frames:
            return
        self.frames = frames
        self.meta = read_play_meta(folder)
        self._index = 0
        self.pet.setPixmap(self.frames[0])
        self._timer.start(self.meta['interval_ms'])

    def _play_movie(self, path):
        movie = QMovie(str(path), parent=self)
        movie.setCacheMode(QMovie.CacheMode.CacheAll)
        if not movie.isValid():
            movie.deleteLater()
            return
        movie.setScaledSize(self.pet.size())
        self.movie = movie
        self.pet.setMovie(movie)
        movie.start()

    def _advance(self):
        if self._ark_state is not None:
            source = self.ark_adapter.pack.states[self._ark_state]
            frame = int(max(0, time.monotonic() - self._started_at) * self.ark_adapter.pack.fps)
            if (self.explicit_action and self._action_once and not self._return_prepared
                    and source.count - frame <= self.ark_adapter.pack.fps):
                self.prepare_idle()
                self._return_prepared = True
            if self.explicit_action and self._action_once and frame >= source.count:
                finished = self.explicit_action
                self.set_state('idle', resume=self._action_resume_idle)
                self.action_finished.emit(finished)
                return
            if self.state == 'touch' and frame >= source.count:
                self.set_state('idle', resume=True)
                return
            index = frame % source.count
            if index == self._index:
                return
            self._index = index
            try:
                self._show_pixmap(self.ark_adapter.render(self._ark_state, self._index, self.pet.size()))
                if self._index % 30 == 0:
                    self.ark_adapter.prefetch(self._ark_state, self._index + 1, self.pet.size(),
                                              loop=not self._action_once and self.state != 'touch')
            except ValueError as error:
                self.last_error = str(error)
                print(f'动画包播放失败：{error}')
                self._clear_media()
                self._apply_fallback(True)
            return
        if not self.frames:
            return
        if self._index + 1 >= len(self.frames):
            if self.meta['loop']:
                self._index = 0
            else:
                self._index = len(self.frames) - 1
                self._timer.stop()
        else:
            self._index += 1
        self.pet.setPixmap(self.frames[self._index])

    def _apply_fallback(self, enabled):
        """没有任何可用资源时回退到静态立绘；呼吸只在 idle 生效。"""
        if self.frames or self.movie is not None or self._ark_state is not None:
            return
        self.pet.setPixmap(self.static_picture)
        if enabled and self.state == 'idle' and self.pet.isVisible():
            self.breathing.start()

    def close(self):
        self._touch_timer.stop()
        self._timer.stop()
        self.breathing.stop()
        self.frames = []
        if self.ark_adapter is not None:
            self.ark_adapter.clear()
        if self.movie is not None:
            self.movie.stop()
