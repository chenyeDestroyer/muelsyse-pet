"""同一次请求同时驱动完整聊天和气泡，并协调启动开场白。"""

import os
from PySide6.QtCore import QEvent, QObject, QTimer

from opening_greeting import OpeningGreetingClient, fallback_opening_greeting
from pet_config import get_opening_greeting_settings
from ui.opening_bubble import OpeningBubble
from character_profile import get_character


class PresentationController(QObject):
    """桌宠窗口、聊天气泡与启动问候气泡之间的信号协调。"""

    def __init__(self, pet, chat, bubble):
        super().__init__(pet)
        self.pet = pet
        self.chat = chat
        self.bubble = bubble
        self.opening = OpeningBubble(pet)
        self.greeting_client = OpeningGreetingClient(self)
        self._opening_allowed = False
        self._opening_action = None
        self._opening_session_id = chat.session_id
        self._closed = False
        bubble.presentation_changed.connect(self.sync_response_animation)
        self._visible_session_id = chat.session_id
        self._bubble_cursor = 0
        self._greeting_timer = QTimer(self)
        self._greeting_timer.setSingleShot(True)
        self._greeting_timer.timeout.connect(self._start_opening)
        self.opening.installEventFilter(self)

        # 正式入口按请求自己的 session_id/run_id 收消息，不能依赖网页当前选择。
        # 课堂旧入口没有共享事件流，继续兼容原来的几个信号。
        self._shared_events = hasattr(chat.client, 'event_received')
        if self._shared_events:
            chat.client.event_received.connect(self._request_event)
        else:
            chat.request_started.connect(bubble.show_thinking)
            chat.client.chunk_received.connect(bubble.append_text)
            chat.client.succeeded.connect(bubble.complete)
            chat.client.failed.connect(bubble.show_error)
        bubble.open_chat.connect(self._open_bubble_chat)
        self.greeting_client.succeeded.connect(self._opening_ready)
        self.greeting_client.failed.connect(self._opening_failed)
        chat.request_started.connect(self.dismiss_opening)
        if not self._shared_events and hasattr(chat.client, 'task_progress'):
            chat.client.task_progress.connect(bubble.show_task_progress)
        if not self._shared_events and hasattr(chat.client, 'trace_received'):
            chat.client.trace_received.connect(bubble.show_trace_progress)
        if hasattr(chat, 'snapshot_loaded'):
            chat.snapshot_loaded.connect(self._session_changed)
        bubble.open_trace.connect(self._show_trace)
        if self._shared_events:
            self._session_changed(chat.runtime.snapshot())

    def _open_bubble_chat(self):
        """预览是某次回答的封面；点击打开那次回答所属的会话。"""
        if self.pet.web_service is not None:
            self.pet.open_web(session_id=self.bubble.session_id or self.chat.session_id)
        else:
            self.pet.show_chat()

    def _set_animation(self, state):
        if hasattr(self.pet, 'animation'):
            if getattr(getattr(self.pet, 'voice', None), 'audio_lock', False) and state != 'speaking':
                return  # 文本done比声音早，不能提前回idle触发另一段动作语音。
            if getattr(self.pet, 'drag_offset', None) is not None:
                self.pet._drag_return_state = state
                return  # 拖动先保持移动，放下时恢复最新的展示状态。
            if self.pet.animation.state == state:
                return  # 流式每片段都重复set_state会不断重启同一动画。
            self.pet.animation.set_state(state)

    def sync_response_animation(self):
        """模型完成≠桌宠展示完成；最后一个字或最后一段音频结束后才待机。"""
        if self._closed or not hasattr(self.pet, 'animation'):
            return
        state = self.bubble.output_state
        if (state == 'idle' and self.pet.animation.state not in ('thinking', 'speaking')
                and getattr(self.pet, 'drag_offset', None) is None):
            return  # 回看/收起旧气泡不覆盖点击、睡眠或随机动作。
        self._set_animation(state)

    def _request_event(self, event):
        if self._closed or event.get('id', 0) <= self._bubble_cursor:
            return
        self._bubble_cursor = event.get('id', self._bubble_cursor)
        kind, data = event.get('type'), event.get('data') or {}
        if kind == 'start':
            self.dismiss_opening()
            self.bubble.begin_request(data.get('message', ''),
                                      session_id=event.get('session_id') or '',
                                      run_id=event.get('run_id') or '')
            return
        # 同一个会话的新旧两次请求也有不同 run_id，不能只比会话名。
        if not event.get('run_id') or event.get('run_id') != self.bubble.run_id:
            return
        if kind == 'chunk':
            text = data.get('text', '')
            self.bubble.append_text(text)
        elif kind == 'task':
            self.bubble.show_task_progress(data.get('text', ''))
        elif kind == 'trace':
            self.bubble.show_trace_progress(data)
        elif kind == 'done':
            self.bubble.complete(data.get('answer', ''))
        elif kind == 'error':
            self.bubble.show_error(data.get('message', '这次请求没有完成。'))

    def _current_character(self):
        return getattr(self.pet, '_character', None) or get_character()

    def _opening_settings(self):
        """伙伴只覆盖自己填写的值；旧资料继续继承原来的全局设置。"""
        settings = get_opening_greeting_settings()
        profile = self._current_character().get('opening') or {}
        for key in ('enabled', 'delay_ms'):
            if profile.get(key) is not None:
                settings[key] = profile[key]
        settings['mode'] = profile.get('mode') or os.getenv('PET_OPENING_MODE', 'memory')
        settings['action'] = profile.get('action', '')
        settings['playback'] = profile.get('playback', 'once')
        return settings

    def is_opening_active(self):
        return self._opening_allowed and (self._greeting_timer.isActive()
                or self.opening.isVisible() or self.greeting_client._running)

    def _opening_is_blocked(self):
        """延迟计时和模型回包时都复查：用户可能已经开始通话或输入。"""
        runtime = getattr(self.pet, 'runtime', None)
        voice = getattr(self.pet, 'voice', None)
        composer = getattr(self.pet, 'composer', None)
        return bool((runtime and (runtime.busy or getattr(getattr(runtime, 'side', None), 'active_run', None)))
                    or (voice and (voice.call_active or voice.audio_lock or voice.player.active))
                    or getattr(self.pet, 'drag_offset', None) is not None
                    or (composer and (composer.isVisible() or composer.has_draft()))
                    or self.chat.isVisible())

    def _stop_opening_action(self):
        action, self._opening_action = self._opening_action, None
        animation = getattr(self.pet, 'animation', None)
        # 只收回登场动作，不能盖掉后来开始的思考、说话或点击动作。
        if action and animation and animation.explicit_action == action and animation.state == 'idle':
            animation.set_state('idle', resume=True)

    def eventFilter(self, watched, event):
        if watched is self.opening and event.type() == QEvent.Type.Hide:
            self._stop_opening_action()
        return super().eventFilter(watched, event)

    def start_opening_greeting(self):
        settings = self._opening_settings()
        if not settings["enabled"]:
            return
        self._opening_allowed = True
        self._greeting_timer.stop()
        self._greeting_timer.start(max(1, int(settings["delay_ms"])))

    def _start_opening(self):
        if not self._opening_allowed or self._closed:
            return
        if self._opening_is_blocked():
            self.dismiss_opening()
            return
        settings = self._opening_settings()
        idle = getattr(self.pet, 'idle_behavior', None)
        if idle is not None:
            idle.cancel()
        animation = getattr(self.pet, 'animation', None)
        if settings['action'] and animation and animation.state == 'idle':
            if animation.play_action(settings['action'], once=settings['playback'] == 'once'):
                self._opening_action = settings['action']
        self.opening.start_animation()
        if settings['mode'] == 'fixed':
            self._opening_ready(self._current_character().get('greeting') or fallback_opening_greeting(self.chat.repository, self.chat.session_id))
        else:
            runtime = getattr(self.pet, 'runtime', None) or getattr(self.chat, 'runtime', None)
            if runtime is not None:
                self._opening_session_id = runtime.refresh_selection()
            else:
                selected = self.chat.repository.last_selected()
                self._opening_session_id = selected['session_id'] if selected else self.chat.session_id
            if not self.greeting_client.request(self.chat.repository, self._opening_session_id):
                self._opening_failed('busy')

    def _opening_ready(self, text):
        if self._opening_allowed and not self._closed:
            if self._opening_is_blocked():
                self.dismiss_opening()
                return
            self.opening.show_text(text)

    def _opening_failed(self, error):
        # 启动问候不应因为网络/密钥问题让用户看到空白窗口，使用本地兜底。
        self._opening_ready(fallback_opening_greeting(self.chat.repository, self._opening_session_id))

    def dismiss_opening(self):
        self._opening_allowed = False
        self.greeting_client.cancel()
        self._greeting_timer.stop()
        self.opening.hide()
        self._stop_opening_action()

    def close(self):
        self._closed = True
        self.dismiss_opening()

    def _show_trace(self):
        self.pet.show_chat()
        if hasattr(self.chat, 'show_trace'):
            self.chat.show_trace()

    def _session_changed(self, snapshot):
        if self._shared_events:
            self._visible_session_id = snapshot['active_session_id']
            run = snapshot.get('active_run') or {}
            # 切换网页只改变阅读位置，不抹掉桌宠正在显示的 A 会话回答。
            if run and run.get('run_id') != self.bubble.run_id:
                self.dismiss_opening()
                self._bubble_cursor = max(self._bubble_cursor, snapshot.get('event_cursor', 0))
                self.bubble.begin_request(run.get('message', ''),
                                          session_id=run['session_id'], run_id=run['run_id'])
                partial = run.get('partial_answer', '')
                if partial:
                    self.bubble.append_text(partial)
                self._set_animation('speaking' if partial else 'thinking')
            return
        session_id = snapshot['active_session_id']
        run = snapshot.get('active_run') or {}
        restoring_run = run.get('session_id') == session_id
        # 同一会话也可能已开始下一轮，而上一轮完成信号仍在 Qt 队列里。
        # 此时必须按新运行快照重置气泡，不能把新片段接在旧回答后面。
        if session_id == self._visible_session_id and not restoring_run:
            return
        self._visible_session_id = session_id
        self.dismiss_opening()
        self.bubble.hide_preview()
        if hasattr(self.pet, 'animation'):
            self.pet.animation.set_state('idle')
        # 回到仍在执行的会话时，恢复它的预览；其它会话的结果不会混进来。
        if restoring_run:
            self.bubble.show_thinking()
            if run.get('partial_answer'):
                self.bubble.append_text(run['partial_answer'])
            if hasattr(self.pet, 'animation'):
                self.pet.animation.set_state('speaking' if run.get('partial_answer') else 'thinking')
