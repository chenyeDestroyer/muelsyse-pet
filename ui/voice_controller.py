"""语音是现有Agent的输入/输出适配器，不另造一套规划器。"""
from collections import deque
from datetime import datetime, timezone
import json
import math
import time
from pathlib import Path
from queue import Queue
from threading import Thread

from PySide6.QtCore import QObject, Signal
from voice_config import VoiceConfigStore
from voice_service import VoiceService, SentenceBuffer, VoiceError, NoSpeechError
from voice_assets import VoiceAssetService
from ui.audio_io import AudioPlayer, Microphone


class VoiceController(QObject):
    event_received = Signal(dict)
    audio_ready = Signal(int, object, str)
    asr_ready = Signal(int, str, str)
    phase_changed = Signal(str)
    phase_id_changed = Signal(str)
    waveform_level = Signal(str, float)

    def __init__(self, pet, runtime, *, service=None, player=None, microphone=None):
        super().__init__(pet)
        self.pet, self.runtime = pet, runtime
        self.root = Path(runtime._settings().project_dir)
        self.store = VoiceConfigStore(self.root)
        self.service = service or VoiceService(self.store)
        self.assets = VoiceAssetService(self.root / 'assets' / 'voices')
        self.player = player or AudioPlayer(self)
        self.microphone = microphone or Microphone(self)
        self.call_active = False
        self.audio_lock = False
        self._closed = False
        self._generation = 0
        self._run_id = ''
        self._call_session = ''
        self._pending_asr = False
        self._paused = False
        self._no_speech_count = 0
        self._run_done = True
        self._audio_started = False
        self._pending = 0
        self._queue = deque()
        self._sentences = SentenceBuffer()
        self._listening_to_run = False
        self._speaking_text = ''
        self._playing_action = False
        self._phase_id = 'ended'
        self._capture_stats = {}
        self._last_segment = {}
        self._last_capture_log_at = 0.0
        self._asr_attempts = self._asr_empty_returns = 0
        self._asr_started_at = None
        self._last_asr_ms = None
        self._jobs = Queue()
        self.refresh_config()
        self.event_received.connect(self._event)
        self.audio_ready.connect(self._audio_ready)
        self.asr_ready.connect(self._asr_ready)
        self.player.finished.connect(self._play_next)
        self.player.failed.connect(self._play_failed)
        self.microphone.utterance.connect(self._utterance)
        self.microphone.failed.connect(self._microphone_failed)
        # 旧夹具/第三方播放器未必有音量信号，保留已有注入接口。
        player_level = getattr(self.player, 'level_changed', None)
        microphone_level = getattr(self.microphone, 'level_changed', None)
        if player_level is not None:
            player_level.connect(self._assistant_level)
        if microphone_level is not None:
            microphone_level.connect(self._user_level)
        capture_status = getattr(self.microphone, 'capture_status', None)
        if capture_status is not None:
            capture_status.connect(self._capture_status)
        self._listener = self.event_received.emit
        runtime.add_listener(self._listener)
        pet.animation.state_changed.connect(self._action_voice)
        Thread(target=self._worker, daemon=True, name='pet-speech-synthesis').start()

    def refresh_config(self):
        self.config = self.store.public()

    @property
    def phase(self):
        return getattr(self, '_phase', '未开始通话')

    @property
    def phase_id(self):
        return self._phase_id

    def _set_phase(self, text, phase_id):
        self._phase = text
        changed = self._phase_id != phase_id
        if changed:
            self._phase_id = phase_id
            self._clear_waveform()
            self.phase_id_changed.emit(phase_id)
        self.phase_changed.emit(text)
        self._write_capture_diagnostics(force=changed)

    def _capture_status(self, stats):
        if self._closed or not isinstance(stats, dict):
            return
        # 只接收音量、时长等有限字段，第三方组件的额外内容不写入日志。
        fields = ('recording', 'level', 'peak_level', 'threshold', 'received_ms',
                  'buffered_ms', 'last_pcm_age_ms', 'sample_rate', 'wav_seconds')
        self._capture_stats = {key: value for key in fields if key in stats
                               and isinstance(value := stats[key], (bool, int, float))}
        state = stats.get('state')
        if state in ('waiting', 'recording', 'segment_ready', 'no_data'):
            self._capture_stats['state'] = state
        if state == 'segment_ready':
            self._last_segment = dict(self._capture_stats)
        if (self.call_active and not self._paused and self.microphone.active
                and self.phase_id in ('listening', 'recording')
                and state in ('waiting', 'recording')):
            recording = bool(stats.get('recording'))
            if recording:
                prefix = f'正在录音 · 停顿 {self.config.get("silence_ms", 900) / 1000:g} 秒后识别'
            else:
                prefix = '没有听清 · 等你重新说话' if self._no_speech_count else '等待说话 · 尚未达到录音门槛'
            self._set_phase(prefix + '\n最近音量峰值 '
                f'{stats.get("peak_level", 0):.4f}，门槛 {stats.get("threshold", 0):.4f}，'
                f'本段已录 {stats.get("buffered_ms", 0) / 1000:.2f} 秒',
                'recording' if recording else 'listening')
        else:
            self._write_capture_diagnostics()

    def _write_capture_diagnostics(self, *, force=False):
        now = time.monotonic()
        if not force and now - self._last_capture_log_at < 1:
            return
        self._last_capture_log_at = now
        try:
            path = self.root / 'data' / 'voice_capture_diagnostics.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'time_utc': datetime.now(timezone.utc).isoformat(),
                'stage': self.phase_id, 'capture': self._capture_stats,
                'last_segment': self._last_segment,
                'asr': {'attempts': self._asr_attempts, 'empty_results': self._asr_empty_returns,
                        'last_elapsed_ms': self._last_asr_ms},
            }, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            pass

    def _clear_waveform(self):
        self.waveform_level.emit('user', 0.0)
        self.waveform_level.emit('assistant', 0.0)

    def _user_level(self, level):
        allowed = (not self._closed and self.call_active and self.phase_id in ('listening', 'recording')
                   and self.microphone.active and not self._pending_asr)
        self._waveform_level('user', level if allowed else 0.0)

    def _assistant_level(self, level):
        allowed = (not self._closed and self.call_active and self.phase_id == 'speaking'
                   and self.player.active and not self._playing_action)
        self._waveform_level('assistant', level if allowed else 0.0)

    def _waveform_level(self, source, level):
        value = float(level)
        self.waveform_level.emit(source, max(0.0, min(1.0, value)) if math.isfinite(value) else 0.0)

    def toggle_call(self):
        if self.call_active:
            self.end_call()
        else:
            self.begin_call()

    def begin_call(self):
        if self._closed:
            return False
        try:
            self.refresh_config()
            self.store.provider('asr')
            self.store.provider('tts')
            if self.runtime.busy or self.runtime.side.active_run is not None:
                self._set_phase('请等本轮任务完成后开始通话', 'error')
                return False
        except (ValueError, RuntimeError) as error:
            self._set_phase(str(error), 'error')
            return False
        self._cancel_audio()
        self.pet.presentation.dismiss_opening()
        self.call_active = True
        self._paused = False
        self._no_speech_count = 0
        self._capture_stats = {}
        self._last_segment = {}
        self._asr_attempts = self._asr_empty_returns = 0
        self._asr_started_at = None
        self._last_asr_ms = None
        self._call_session = self.runtime.active_session_id
        self.pet._note_interaction(wake=False)
        if self.pet.animation.state in ('idle', 'sleep'):
            self.pet.animation.set_state('touch')
        self._listen()
        return self.call_active

    def end_call(self):
        self.call_active = False
        self._paused = False
        self.microphone.stop()
        self._pending_asr = False
        # 挂断既丢弃已排队的音频，也取消本轮后续文字的朗读。
        # 文字任务仍继续保存，下一轮普通请求再按auto_speak配置决定。
        self._listening_to_run = False
        self._sentences = SentenceBuffer()
        self._speaking_text = ''
        self._cancel_audio()
        self._set_phase('通话已结束', 'ended')
        self._restore_response_animation()

    def _restore_response_animation(self):
        """声音结束不一定等于文字播完，让展示协调器决定恢复哪个动作。"""
        presentation = getattr(self.pet, 'presentation', None)
        if presentation is not None:
            presentation.sync_response_animation()
        else:
            self.pet.animation.set_state('thinking' if self.runtime.busy else 'idle')

    def _listen(self, hint=None):
        if (self._closed or not self.call_active or self._paused or self.runtime.busy
                or self.audio_lock or self._pending_asr):
            return
        if self.runtime.side.active_run is not None:
            self._pause_call('busy', '侧栏任务正在执行，请等完成后重试')
            return
        self._set_phase(hint or '正在听 · 悬停后点击挂断按钮结束通话', 'listening')
        self.microphone.start(self.config)

    def _record_failure(self, stage, message):
        """只保留最近一次安全原因，不写入录音、识别正文或接口原文。"""
        try:
            path = self.root / 'data' / 'voice_last_error.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'time_utc': datetime.now(timezone.utc).isoformat(),
                'stage': stage, 'reason': str(message)[:500],
            }, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            pass  # 日志不可写不能再次打断通话。

    def _pause_call(self, stage, message):
        # “通话还在”不等于“正在录音”：暂停时明确停掉设备，等待用户重试。
        self._paused = True
        self._pending_asr = False
        self.microphone.stop()
        self._listening_to_run = False
        self._cancel_audio()
        self._record_failure(stage, message)
        self._set_phase(f'通话暂停 · {message}；点击波形条重试，或悬停后挂断', 'paused')
        if not self.runtime.busy:
            self._restore_response_animation()

    def retry_listening(self):
        """重试只重新开监听，不重复发送上一段录音或已完成的任务。"""
        if self._closed or not self.call_active or not self._paused:
            return False
        if self.runtime.busy or self.runtime.side.active_run is not None:
            self._set_phase('通话暂停 · 请等当前任务完成，再点击波形条重试', 'paused')
            return False
        try:
            self.refresh_config()
            self.store.provider('asr')
            self.store.provider('tts')
        except (ValueError, RuntimeError) as error:
            self._pause_call('configuration', str(error))
            return False
        self._paused = False
        self._no_speech_count = 0
        self._listen()
        return self.microphone.active and not self._paused

    def _utterance(self, wav):
        if not self.call_active or self._paused or self._pending_asr or self._closed:
            return
        self.microphone.stop()
        self._pending_asr = True
        generation = self._generation
        self._asr_attempts += 1
        self._asr_started_at = time.monotonic()
        self._set_phase('正在将语音转为文字', 'transcribing')
        def work():
            text, error = '', ''
            try:
                text = self.service.transcribe(wav)
            except NoSpeechError:
                pass  # 交给空文字分支，短暂没听清继续监听。
            except VoiceError as failure:
                error = str(failure)  # VoiceError 契约：只有安全公开说明。
            except Exception as failure:
                error = f'语音识别失败：{type(failure).__name__}，请检查ASR配置与网络'
            try:
                self.asr_ready.emit(generation, text, error)
            except RuntimeError:
                pass  # 窗口已关闭，不能再向已销毁QObject发信号。
        Thread(target=work, daemon=True, name='pet-speech-recognition').start()

    def _asr_ready(self, generation, text, error):
        if self._closed or generation != self._generation or not self.call_active or self._paused:
            return
        self._pending_asr = False
        if self._asr_started_at is not None:
            self._last_asr_ms = round((time.monotonic() - self._asr_started_at) * 1000)
            self._asr_started_at = None
        if error:
            self._pause_call('asr', error)
            return
        text = text.strip()
        if not text:
            self._asr_empty_returns += 1
            self._no_speech_count += 1
            if self._no_speech_count >= 3:
                self._pause_call('no_speech', '连续三段未识别出文字，请检查麦克风或录音门槛')
            else:
                self._listen('没有听清，继续说即可 · 悬停后可挂断')
            return
        self._no_speech_count = 0
        try:
            # 通话开始时固定所属会话，网页翻到B不把A的语音交给B。
            self.runtime.submit(self._call_session, text)
            # submit 可能同步触发 start；不能盖住已进入的其他阶段。
            if generation == self._generation and not self._paused:
                self._set_phase('已识别 · 正在回答', 'thinking')
        except Exception as failure:
            self._pause_call('submit', f'本轮语音提交失败：{type(failure).__name__}，请等待任务完成')

    def _event(self, event):
        if self._closed:
            return
        kind, data = event.get('type'), event.get('data') or {}
        if kind == 'side_start':
            if self.call_active and not self._paused:
                self._pause_call('busy', '侧栏任务正在执行，请等完成后重试')
            return
        if kind == 'voice_settings':
            self.refresh_config()
            if self.call_active and data.get('call_restart_required', True):
                self.end_call()
                self._set_phase('语音设置已更新，请重新开始通话', 'ended')
            else:
                # 外观/音量热更新让入口刷新样式，不打断当前听说与generation。
                self.phase_changed.emit(self.phase)
            return
        if kind == 'settings':
            self.refresh_config()
            return
        if kind == 'start':
            interrupted_asr = self._pending_asr
            self.microphone.stop()
            # _cancel_audio会更新generation，旧ASR返回后也会被忽略；
            # 同时清除等待标记，避免任务结束后麦克风永远无法恢复。
            self._pending_asr = False
            self._cancel_audio()
            if self.pet.animation.state != 'thinking':
                self.pet.animation.set_state('thinking')
            self._run_id = event.get('run_id') or ''
            self._run_done = False
            self._speaking_text = ''
            self._sentences = SentenceBuffer()
            # 通话固定属于开始时的会话，普通自动朗读不能突破这一范围。
            self._listening_to_run = (event.get('session_id') == self._call_session and not self._paused
                                      if self.call_active else bool(self.config.get('auto_speak')))
            if self.call_active and not self._paused:
                if interrupted_asr:
                    self._set_phase('通话暂停 · 当前任务结束后请重新说刚才的话', 'thinking')
                elif not self._listening_to_run:
                    self._set_phase('通话暂停 · 其他会话任务结束后继续听', 'thinking')
                else:
                    self._set_phase('正在思考', 'thinking')
            return
        if not self._run_id or event.get('run_id') != self._run_id:
            return
        if kind == 'chunk' and self._listening_to_run:
            text = data.get('text', '')
            self._speaking_text += text
            for sentence in self._sentences.feed(text):
                self._enqueue(sentence)
        elif kind in ('done', 'error'):
            self._run_done = True
            if self._listening_to_run:
                # 某些模型只返回最终全文，没有chunk；也能完整读一遍。
                if not self._speaking_text and kind == 'done':
                    for sentence in self._sentences.feed(data.get('answer', '')):
                        self._enqueue(sentence)
                for sentence in self._sentences.flush():
                    self._enqueue(sentence)
            self._settle()

    def _enqueue(self, text):
        if not text.strip():
            return
        # 长回答最多待合成128段，超限只截语音，完整文字仍正常保存和展示。
        if self._pending + len(self._queue) >= 128:
            return
        self.audio_lock = True
        self._pending += 1
        if not self.player.active:
            self._set_phase('正在合成语音 · 麦克风暂停', 'synthesizing')
        self._jobs.put((self._generation, text))

    def _worker(self):
        while True:
            job = self._jobs.get()
            if job is None:
                return
            generation, text = job
            if self._closed or generation != self._generation:
                continue
            wav, error = b'', ''
            try:
                wav = self.service.synthesize(text)
            except VoiceError as failure:
                error = str(failure)
            except Exception as failure:
                error = f'语音合成失败：{type(failure).__name__}，文字回答仍正常保留'
            try:
                self.audio_ready.emit(generation, wav, error)
            except RuntimeError:
                return

    def _audio_ready(self, generation, wav, error):
        if self._closed or generation != self._generation:
            return
        self._pending = max(0, self._pending - 1)
        if error:
            if self.call_active:
                self._pause_call('tts', error)
                return
            # 本轮停止进一步合成，避免一条配置错误重复请求几十次。
            self._generation += 1
            self._pending = 0
            self._listening_to_run = False
            # 下一句合成失败时，当前已经开始的播音仍优先显示实际音量。
            self._set_phase(error, 'speaking' if self.player.active else 'error')
        elif wav:
            self._queue.append(wav)
        self._play_next()

    def _play_next(self):
        if self._closed or self.player.active:
            return
        self._playing_action = False
        self.waveform_level.emit('assistant', 0.0)
        if self._queue:
            self._audio_started = True
            self.audio_lock = True
            self.player.play(self._queue.popleft(), self.config.get('output_volume', 80))
            # WAV到达只是准备好，播放器成功start后才进入speaking。
            if self.player.active:
                if self.pet.animation.state != 'speaking':
                    self.pet.animation.set_state('speaking')
                self._set_phase('正在说话 · 麦克风暂停', 'speaking')
        else:
            self._settle()

    def _settle(self):
        if self._paused:
            return
        if self._pending or self._queue or self.player.active:
            if not self.player.active:
                self._set_phase('正在合成语音 · 麦克风暂停', 'synthesizing')
            return
        if not self._run_done and self._listening_to_run:
            self._set_phase('正在等待后续回答', 'thinking')
            return  # 两句之间保持speaking，不误回到idle触发动作语音。
        was_speaking = self.audio_lock
        self.audio_lock = False
        self._audio_started = False
        if was_speaking:
            self._restore_response_animation()
        if self.call_active:
            self._listen()
        elif was_speaking and self.phase_id != 'error':
            self._set_phase('语音播放已结束', 'ended')

    def _play_failed(self, message):
        if self._closed:
            return
        if self.call_active:
            self._pause_call('playback', message)
            return
        self._cancel_audio()
        self._listening_to_run = False
        self._set_phase(message, 'error')
        self._restore_response_animation()

    def _microphone_failed(self, message):
        if self._closed:
            return
        if self.call_active:
            self._pause_call('microphone', message)
            return
        self.call_active = False
        self._pending_asr = False
        self.microphone.stop()
        self._cancel_audio()
        self._listening_to_run = False
        self._set_phase(message, 'error')

    def _cancel_audio(self):
        self._generation += 1
        self._pending = 0
        self._queue.clear()
        self.player.stop()
        self.audio_lock = False
        self._audio_started = False
        self._playing_action = False
        self._clear_waveform()

    def _action_voice(self, state):
        if self._closed or self.audio_lock or self.call_active or self.runtime.busy:
            return
        idle = getattr(self.pet, 'idle_behavior', None)
        if idle is not None and (idle.active or idle._mutating):
            return  # 自由动作默认静音，避免随机坐下/醒来不停播放角色台词。
        settings = self.runtime.settings_get()
        character = settings.get('running_character') or settings.get('character') or {}
        ref = (character.get('voice_map') or {}).get(state) or {}
        if not ref.get('pack_id') or not ref.get('track_id'):
            return
        try:
            path = self.assets.resolve_track(ref['pack_id'], ref['track_id'])
            if path.stat().st_size > 12 * 1024 * 1024:
                raise ValueError('动作语音文件过大')
            self._playing_action = True
            self.player.play(path.read_bytes(), self.config.get('output_volume', 80))
        except Exception as failure:
            self._set_phase(f'动作语音未能播放：{type(failure).__name__}', 'error')

    def close(self):
        self._closed = True
        self.call_active = False
        self._paused = False
        self.runtime.remove_listener(self._listener)
        self.microphone.stop()
        self._cancel_audio()
        self._set_phase('通话已结束', 'ended')
        self._jobs.put(None)
