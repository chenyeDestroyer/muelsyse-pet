"""真实 Qt 气泡 + 模拟模型事件/音频结束；无模型、麦克风或播放器调用。"""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from PySide6.QtCore import QObject, Signal, QEvent
from PySide6.QtWidgets import QApplication, QWidget
from ui.speech_bubble import SpeechBubble
from ui.presentation_controller import PresentationController


class Client(QObject):
    event_received = Signal(dict)


class LegacyClient(QObject):
    chunk_received = Signal(str)
    succeeded = Signal(str)
    failed = Signal(str)


class Chat(QObject):
    request_started = Signal()
    snapshot_loaded = Signal(dict)


class Animation:
    def __init__(self):
        self.state = 'idle'
        self.changes = []
    def set_state(self, state, **kwargs):
        self.state = state
        self.changes.append(state)


class SpeakingPacingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.env = patch.dict(os.environ, {'PET_UI_ANIMATIONS': 'false',
            'PET_BUBBLE_CHARS_PER_SECOND': '10', 'PET_BUBBLE_DISMISS_MS': '8000'})
        self.env.start()
        self.loader = patch('pet_config._load_env'); self.loader.start()
        self.pet = QWidget()
        self.pet.resize(80, 120); self.pet.move(300, 300); self.pet.show()
        self.pet.animation = Animation()
        self.pet.drag_offset = None
        self.pet.voice = SimpleNamespace(audio_lock=False)
        self.chat = Chat()
        self.chat.session_id = 'a'
        self.chat.runtime = SimpleNamespace(snapshot=lambda: {'active_session_id': 'a', 'active_run': None})
        self.chat.client = Client()
        self.bubble = SpeechBubble(self.pet)
        self.pet.bubble = self.bubble
        self.controller = PresentationController(self.pet, self.chat, self.bubble)
        self.pet.presentation = self.controller
        self.seq = 0

    def tearDown(self):
        self.controller.close()
        self.controller.opening.close()
        self.bubble.close()
        self.pet.close(); self.pet.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.loader.stop(); self.env.stop()

    def event(self, kind, run='one', **data):
        self.seq += 1
        self.chat.client.event_received.emit({'id': self.seq, 'type': kind,
            'run_id': run, 'session_id': 'a', 'data': data})

    def finish_display(self):
        self.bubble.typewriter.advance(immediate=True)

    def test_done_keeps_speaking_until_last_visible_character_then_reading_is_idle(self):
        self.event('start', message='请解释')
        self.assertEqual(self.pet.animation.state, 'thinking')
        self.event('chunk', text='这是一段较长的解释，请慢慢阅读。')
        self.assertEqual(self.pet.animation.state, 'speaking')
        self.event('done', answer='这是一段较长的解释，请慢慢阅读。')
        self.assertTrue(self.bubble.typewriter.pending)
        self.assertEqual(self.pet.animation.state, 'speaking')
        self.assertEqual(self.pet.animation.changes.count('speaking'), 1)
        self.finish_display()
        self.assertEqual(self.pet.animation.state, 'idle')
        self.assertTrue(self.bubble.isVisible())
        self.assertEqual(self.bubble._dismiss_timer.interval(), 8000)
        self.bubble.hide(); self.bubble.replay_answer()
        self.assertEqual(self.pet.animation.state, 'idle')

    def test_final_only_answer_and_instant_display(self):
        self.event('start')
        self.event('done', answer='没有分片也应该按桌边文字进度播放。')
        self.assertEqual(self.pet.animation.state, 'speaking')
        self.bubble.typewriter.set_speed(0)
        self.assertEqual(self.pet.animation.state, 'idle')
        self.event('start', run='two')
        self.event('done', run='two', answer='即时模式')
        self.assertEqual(self.pet.animation.state, 'idle')

    def test_real_qt_timer_finishes_local_text_without_another_network_event(self):
        from PySide6.QtTest import QTest
        self.bubble.typewriter.set_speed(60)
        self.event('start')
        self.event('done', answer='逐字展示')
        self.assertEqual(self.pet.animation.state, 'speaking')
        QTest.qWait(500)
        self.assertEqual(self.bubble._display_text, '逐字展示')
        self.assertEqual(self.pet.animation.state, 'idle')
        self.assertTrue(self.bubble._dismiss_timer.isActive())

    def test_new_request_late_old_done_error_and_hide(self):
        self.event('start')
        self.event('done', answer='上一轮尚未播完的文字。' * 4)
        self.event('start', run='two')
        self.assertEqual(self.pet.animation.state, 'thinking')
        self.event('done', run='one', answer='迟到的旧事件')
        self.assertEqual(self.pet.animation.state, 'thinking')
        self.event('chunk', run='two', text='新回答正在输出')
        self.bubble.hide()
        self.assertEqual(self.pet.animation.state, 'idle')
        self.event('error', run='two', message='模拟错误')
        self.assertEqual(self.pet.animation.state, 'idle')

    def test_audio_finishing_first_does_not_cut_off_text_and_vice_versa(self):
        from ui.voice_controller import VoiceController
        self.event('start'); self.event('done', answer='语音和桌面文字有自己的速度。' * 3)
        voice = SimpleNamespace(_paused=False, _pending=0, _queue=[],
            player=SimpleNamespace(active=False), _run_done=True, _listening_to_run=True,
            audio_lock=True, _audio_started=True, call_active=False, phase_id='speaking',
            pet=self.pet, runtime=SimpleNamespace(busy=False), _set_phase=lambda *args: None)
        voice._restore_response_animation = lambda: VoiceController._restore_response_animation(voice)
        self.pet.voice = voice
        VoiceController._settle(voice)
        self.assertFalse(voice.audio_lock)
        self.assertEqual(self.pet.animation.state, 'speaking')
        voice.audio_lock = True
        self.finish_display()
        self.assertEqual(self.pet.animation.state, 'speaking')
        VoiceController._settle(voice)
        self.assertEqual(self.pet.animation.state, 'idle')

    def test_dragging_keeps_move_and_updates_release_state(self):
        self.event('start'); self.event('chunk', text='正在展示的内容')
        self.pet.drag_offset = object()
        self.pet.animation.set_state('move')
        self.event('done', answer='正在展示的内容')
        self.assertEqual(self.pet.animation.state, 'move')
        self.assertEqual(self.pet._drag_return_state, 'speaking')
        self.finish_display()
        self.assertEqual(self.pet.animation.state, 'move')
        self.assertEqual(self.pet._drag_return_state, 'idle')

    def test_random_actions_blocked_while_local_text_still_playing(self):
        from ui.idle_behavior import IdleBehavior
        self.pet.runtime = SimpleNamespace(busy=False, side=SimpleNamespace(active_run=None))
        self.pet.voice = SimpleNamespace(call_active=False, audio_lock=False, player=SimpleNamespace(active=False))
        self.pet.chat = SimpleNamespace(isVisible=lambda: False)
        self.pet.composer = SimpleNamespace(isVisible=lambda: False, has_draft=lambda: False)
        idle = SimpleNamespace(pet=self.pet)
        self.event('start'); self.event('done', answer='本地文字还没有播放完。' * 4)
        self.assertTrue(IdleBehavior._blocked(idle))
        self.finish_display()
        self.assertFalse(IdleBehavior._blocked(idle))

    def test_legacy_signals_follow_same_local_progress(self):
        self.controller.close(); self.controller.opening.close()
        self.chat.client = LegacyClient()
        self.controller = PresentationController(self.pet, self.chat, self.bubble)
        self.chat.request_started.emit()
        self.chat.client.chunk_received.emit('旧课堂入口也有逐字显示。')
        self.chat.client.succeeded.emit('旧课堂入口也有逐字显示。')
        self.assertEqual(self.pet.animation.state, 'speaking')
        self.finish_display()
        self.assertEqual(self.pet.animation.state, 'idle')


if __name__ == '__main__':
    unittest.main()
