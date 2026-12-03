"""随机待机调度器：只是前端计时与抽签，不请求大模型。

一次自动行为拥有当前素材，用户操作或模型状态变化会立即收回所有权。
睡眠有截止时间；行走使用单调时钟，机器帧率变化不会改变行走速度。
"""
import os
import math
import random
import time

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication

from pet_behavior import action_kind, choose_action, normalize_behavior


def horizontal_step(position, direction, distance, left, right):
    """在一段可用屏幕范围内折返，支持带负坐标的副屏。"""
    if right <= left:
        return float(left), direction
    position = min(right, max(left, position))
    target = position + direction * distance
    while target < left or target > right:
        if target > right:
            target, direction = 2 * right - target, -1
        if target < left:
            target, direction = 2 * left - target, 1
    return target, direction


class IdleBehavior(QObject):
    def __init__(self, pet, character, *, clock=time.monotonic, rng=None):
        super().__init__(pet)
        self.pet, self.clock, self.rng = pet, clock, rng or random.Random()
        self.active = False
        self.action = None
        self.previous = None
        self.next_at = 0.0
        self.deadline = 0.0
        self._sleep_until = 0.0
        self._closed = False
        self._mutating = False
        self._last_tick = clock()
        self._walk_x = float(pet.x())
        self._walk_direction = 1
        self._walk_remaining = 0.0
        self._walk_return_prepared = False
        self._pending_action = None
        self._pending_at = 0.0
        self._pending_revision = None
        self._active_revision = None
        self._ending_at = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.tick)
        pet.animation.state_changed.connect(self._state_changed)
        pet.animation.action_finished.connect(self._action_finished)
        self.configure(character)

    @property
    def enabled(self):
        animation = self.pet.animation
        adapter = getattr(animation, 'ark_adapter', None)
        return (not self._closed and self.settings['enabled'] and adapter is not None
                and hasattr(adapter, 'pack')
                and os.getenv('PET_UI_ANIMATIONS', 'true').lower() not in ('false','0','no','off'))

    def configure(self, character):
        self.cancel()
        self.settings = normalize_behavior(character.get('behavior'))
        self.previous = None
        self._sleep_until = 0
        self._schedule()
        if self.enabled:
            self._timer.start(150)
        else:
            self._timer.stop()

    def _schedule(self):
        self.next_at = self.clock() + self.rng.uniform(
            self.settings['interval_min_ms'], self.settings['interval_max_ms']) / 1000
        if self.enabled:
            animation = self.pet.animation
            animation.ark_adapter.prepare_actions(
                [item['name'] for item in self.settings['actions']], self.pet.size())

    def _available(self):
        adapter = getattr(self.pet.animation, 'ark_adapter', None)
        return {name: state.folder for name, state in adapter.pack.states.items()} if adapter else {}

    def _pointer_near(self):
        position = QCursor.pos()
        launcher = getattr(self.pet, 'launcher', None)
        if launcher is not None:
            return launcher._entry_near(position)
        return self.pet.companion_hover_geometry().contains(position)

    def _blocked(self):
        pet = self.pet
        if not pet.isVisible() or pet.drag_offset is not None:
            return True
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return True
        runtime = getattr(pet, 'runtime', None)
        if runtime is not None and (runtime.busy or getattr(getattr(runtime, 'side', None), 'active_run', None)):
            return True
        voice = getattr(pet, 'voice', None)
        if voice and (voice.call_active or voice.audio_lock or voice.player.active):
            return True
        if pet.chat.isVisible() or pet.composer.isVisible() or pet.composer.has_draft():
            return True
        presentation = getattr(pet, 'presentation', None)
        if presentation and presentation.is_opening_active():
            return True
        if getattr(getattr(pet, 'bubble', None), 'output_state', 'idle') != 'idle':
            return True  # 网络请求已结束时，气泡可能仍在逐字播放。
        return False

    def tick(self):
        if not self.enabled:
            if self.active or self._pending_action:
                self.cancel()
            return
        now = self.clock()
        if self._blocked():
            self.cancel()
            self._schedule()
            return
        if self.active:
            kind = action_kind(self.action)
            if kind != 'sleep' and self._pointer_near():
                self.cancel()
                self._schedule()
                return
            # 动画文件读取失败回退时，也要收回控制权。
            if (self.pet.animation.explicit_action != self.action or self.pet.animation.last_error
                    or self._active_revision != self.pet.animation.playback_revision):
                self.cancel(restore=False)
                self._schedule()
                return
            walking = kind == 'move' and self.settings['walk_enabled']
            if self._ending_at is not None:
                if walking:
                    # 位移和脚步共用结束时刻；晚到的 tick 只补到结尾，不能多走。
                    walk_now = min(now, self._ending_at)
                    self._walk(walk_now)
                    self._last_tick = walk_now
                    if not self._walk_return_prepared and self._ending_at - now <= 1:
                        self.pet.animation.prepare_idle()
                        self._walk_return_prepared = True
                if now >= self._ending_at:
                    self.cancel(resume=False)
                    self._schedule()
                return
            if now >= self.deadline and not walking:
                if kind == 'sleep':
                    self._finish_cycle(now)
                else:
                    self.cancel()
                    self._schedule()
                return
            self._last_tick = now
            return
        if self.pet.animation.state != 'idle' or self.pet.animation.explicit_action or self._pointer_near():
            self.cancel()
            self._schedule()
            return
        if self._pending_action:
            if self._pending_revision != self.pet.animation.playback_revision:
                self.cancel()
                self._schedule()
                return
            if now >= self._pending_at:
                action = self._pending_action
                self._pending_action = None
                self._begin(action, now)
            return
        if now < self.next_at:
            return
        action = choose_action(self.settings, self._available(), previous=self.previous,
                               allow_sleep=now >= self._sleep_until, rng=self.rng)
        if action is None:
            self._schedule()
            return
        self._pending_action = action
        self._pending_revision = self.pet.animation.playback_revision
        self._pending_at = now + self.pet.animation.time_to_cycle_end()
        self.pet.animation.prepare_actions((action,))
        self._timer.setInterval(16)

    def _finish_cycle(self, now):
        # 睡够时长后完成当前 sleep；行走在开始时就对齐完整循环。
        self._ending_at = now + self.pet.animation.time_to_cycle_end()
        self.pet.animation.prepare_idle()
        self._timer.setInterval(16)

    def _begin(self, action, now):
        kind = action_kind(action)
        source = self.pet.animation.ark_adapter.pack.states[action]
        duration = source.count / self.pet.animation.ark_adapter.pack.fps
        cycle_duration, walk_cycles = duration, 0
        self.active, self.action, self.previous = True, action, action
        self._ending_at = None
        self._walk_return_prepared = False
        self._last_tick = now
        if kind == 'sleep':
            duration = self.rng.uniform(self.settings['sleep_min_ms'], self.settings['sleep_max_ms']) / 1000
            self._sleep_until = now + duration + 60  # 小睡之间至少相隔一分钟。
        elif kind == 'move' and self.settings['walk_enabled']:
            requested_duration = self.settings['walk_distance_px'] / self.settings['walk_speed_px_s']
            # 距离是参考值：凑足完整脚步循环，避免先停止位移再原地收尾。
            # 极小容差避免浮点误差把恰好两轮误算成三轮。
            walk_cycles = max(1, math.ceil(requested_duration / cycle_duration - 1e-9))
            duration = walk_cycles * cycle_duration
            self._walk_x = float(self.pet.x())
            self._walk_direction = self.rng.choice((-1, 1))
            self.pet.animation.set_facing(self._walk_direction < 0)
        self._mutating = True
        try:
            started = self.pet.animation.play_action(action, logical_state='sleep' if kind == 'sleep' else 'idle',
                                                      once=kind != 'sleep' and not (kind == 'move' and self.settings['walk_enabled']),
                                                      resume_idle=False)
        finally:
            self._mutating = False
        self._active_revision = self.pet.animation.playback_revision
        # 普通动作等播放器的完整一轮结束信号；这里只设置额外的失效兜底时间。
        self.deadline = self.clock() + duration + (0 if kind == 'sleep' else 1)
        self._last_tick = self.clock()
        if started and walk_cycles:
            # 首帧真正开始后再锚定时间，启动读图的耗时不算进走动时间。
            self._ending_at = (self._last_tick + self.pet.animation.time_to_cycle_end()
                               + (walk_cycles - 1) * cycle_duration)
            self._walk_remaining = (self._ending_at - self._last_tick) * self.settings['walk_speed_px_s']
        if not started:
            self.cancel()
            self._schedule()
        self._timer.setInterval(16 if self.active and kind == 'move' and self.settings['walk_enabled'] else 100)

    def _available_area(self):
        screen = QGuiApplication.screenAt(self.pet.frameGeometry().center()) or self.pet.screen()
        return screen.availableGeometry()

    def _walk(self, now):
        area = self._available_area()
        distance = min(self._walk_remaining, max(0, now-self._last_tick) * self.settings['walk_speed_px_s'])
        self._walk_x, self._walk_direction = horizontal_step(
            self._walk_x, self._walk_direction, distance, area.left(), area.right()-self.pet.width()+1)
        self._walk_remaining -= distance
        self.pet.animation.set_facing(self._walk_direction < 0)
        self.pet.move(round(self._walk_x), self.pet.y())

    def cancel(self, *, restore=True, resume=True):
        was_active, action = self.active, self.action
        self.active, self.action = False, None
        self._pending_action = None
        self._ending_at = None
        self.deadline = 0
        self._walk_remaining = 0
        animation = self.pet.animation
        if was_active:
            if action_kind(action) == 'sleep':
                self._sleep_until = max(self._sleep_until, self.clock() + 60)
            animation.set_facing(False)
            if restore and animation.explicit_action == action:
                self._mutating = True
                try:
                    animation.set_state('idle', resume=resume)
                finally:
                    self._mutating = False
        self._timer.setInterval(150)

    def interaction(self, *, wake=True):
        # 按下鼠标时保留 sleep 逻辑状态；松开确认点击后直接互动，不闪过 idle。
        self.cancel(restore=wake or self.pet.animation.state != 'sleep')
        self._schedule()

    def _state_changed(self, state):
        if self._mutating or self._closed:
            return
        if self.active or self._pending_action:
            self.cancel(restore=False)
            self._schedule()

    def _action_finished(self, action):
        if self.active and action == self.action:
            self.cancel(restore=False)
            self._schedule()

    def close(self):
        self._closed = True
        self.cancel(restore=False)
        self._timer.stop()
