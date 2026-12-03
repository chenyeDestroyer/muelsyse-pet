"""Qt直接采集/播放声音，不打开任何外部播放器窗口。"""
import audioop
import io
import time
import wave
from PySide6.QtCore import QObject, Signal, QByteArray, QBuffer, QIODevice, QTimer
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QAudioSource, QMediaDevices
try:
    from PySide6.QtMultimedia import QtAudio
except ImportError:  # 兼容Qt 6.6及更早的命名。
    from PySide6.QtMultimedia import QAudio as QtAudio
from voice_capture import VoiceActivityBuffer, normalize_pcm
from voice_levels import build_pcm_envelope


class AudioPlayer(QObject):
    finished = Signal()
    failed = Signal(str)
    level_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink = self.buffer = None
        self.active = False
        self._settled = False
        self._generation = 0
        self._level_timer = None
        self._envelope = None
        self._output_gain = 1.0

    def play(self, wav, volume=80):
        self.stop()
        try:
            with wave.open(io.BytesIO(wav), 'rb') as audio:
                if audio.getsampwidth() != 2:
                    raise ValueError('播放仅支持16位PCM WAV')
                rate, channels = audio.getframerate(), audio.getnchannels()
                pcm = audio.readframes(audio.getnframes())
            if not pcm:
                raise ValueError('音频没有有效声音数据')
            self._envelope = build_pcm_envelope(pcm, rate, channels)
            device = QMediaDevices.defaultAudioOutput()
            if device.isNull():
                raise ValueError('没有可用的声音输出设备')
            fmt = QAudioFormat()
            fmt.setSampleRate(rate)
            fmt.setChannelCount(channels)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if not device.isFormatSupported(fmt):
                raise ValueError('输出设备不支持这段音频的格式，请切换系统输出设备')
            self.buffer = QBuffer(self)
            self.buffer.setData(QByteArray(pcm))
            self.buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            self.sink = QAudioSink(device, fmt, self)
            self._output_gain = max(0, min(100, volume)) / 100
            self.sink.setVolume(self._output_gain)
            generation = self._generation
            sink = self.sink
            def changed():
                # Qt 6.11的信号签名仍写QAudio::State；不要跨Python转换旧枚举参数。
                if generation == self._generation and self.sink is sink:
                    self._state_changed(sink.state(), generation)
            sink.stateChanged.connect(changed)
            self.active, self._settled = True, False
            self.sink.start(self.buffer)
            if self.sink.error() != QtAudio.Error.NoError:
                raise ValueError('音频输出设备启动失败')
            # 每段有自己的定时器和generation；旧段排队的tick不能读新段进度。
            if self.active and generation == self._generation and self.sink is sink:
                self._level_timer = QTimer(self)
                self._level_timer.setInterval(33)
                self._level_timer.timeout.connect(lambda: self._emit_level(generation, sink))
                self._level_timer.start()
        except (OSError, EOFError, wave.Error, ValueError) as error:
            self.stop()
            self.failed.emit(str(error))

    def _emit_level(self, generation, sink):
        if generation != self._generation or self.sink is not sink or not self.active:
            return
        level = 0.0
        if not self._settled and self._envelope is not None and sink.state() == QtAudio.State.ActiveState:
            level = self._envelope.level_at(sink.processedUSecs()) * self._output_gain
        self.level_changed.emit(level)

    def _state_changed(self, state, generation=None):
        generation = self._generation if generation is None else generation
        if generation != self._generation or not self.active or self._settled:
            return
        if state != QtAudio.State.ActiveState:
            self.level_changed.emit(0.0)
        if state == QtAudio.State.IdleState:
            self._settled = True
            QTimer.singleShot(0, lambda: self._finish(generation))
        elif state == QtAudio.State.StoppedState and self.sink.error() != QtAudio.Error.NoError:
            self._settled = True
            QTimer.singleShot(0, lambda: self._fail('声音播放中断，请检查输出设备', generation))

    def _finish(self, generation):
        if self.active and generation == self._generation:
            self.stop()
            self.finished.emit()

    def _fail(self, message, generation):
        if generation != self._generation:
            return
        self.stop()
        self.failed.emit(message)

    def stop(self):
        self._generation += 1
        self.active = False
        if self._level_timer is not None:
            self._level_timer.stop()
            self._level_timer.timeout.disconnect()
            self._level_timer.deleteLater()
        self._level_timer = None
        self._envelope = None
        self.level_changed.emit(0.0)
        if self.sink:
            self.sink.stop()
            self.sink.deleteLater()
        if self.buffer:
            self.buffer.close()
            self.buffer.deleteLater()
        self.sink = self.buffer = None


class Microphone(QObject):
    utterance = Signal(bytes)
    level_changed = Signal(float)
    failed = Signal(str)
    capture_status = Signal(dict)
    DATA_TIMEOUT_SECONDS = 3.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.source = self.device = self.capture = None
        self.active = False
        self._generation = 0
        self._watch_timer = None
        self.last_diagnostics = {}

    def start(self, config):
        self.stop()
        choices = QMediaDevices.audioInputs()
        name = config.get('input_device', '')
        if name:
            device = next((item for item in choices if item.description() == name), None)
            if device is None:
                self.failed.emit('找不到指定麦克风：' + name + '。请连接设备或在设置中重新选择。')
                return
        else:
            device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            self.failed.emit('没有可用麦克风，请检查系统麦克风权限')
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(16000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(fmt):
            fmt = device.preferredFormat()
        if fmt.channelCount() not in (1, 2):
            self.failed.emit('当前输入设备声道不支持，请切换麦克风')
            return
        self.format = fmt
        self._carry = b''
        self.capture = VoiceActivityBuffer(fmt.sampleRate(), threshold=config.get('vad_threshold', .025),
            silence_ms=config.get('silence_ms', 900), maximum_seconds=config.get('max_record_seconds', 30))
        self.source = QAudioSource(device, fmt, self)
        source, generation = self.source, self._generation
        def changed():
            if generation == self._generation and self.source is source:
                self._state_changed(source.state())
        source.stateChanged.connect(changed)
        self.device = self.source.start()
        if self.device is None or self.source.error() != QtAudio.Error.NoError:
            self.stop()
            self.failed.emit('麦克风启动失败，请检查权限或设备占用')
            return
        self.active = True
        self.device.readyRead.connect(self._read)
        self._last_data_at = time.monotonic()
        self._last_status_at = self._last_data_at - 1
        self._received_bytes = 0
        self._peak_level = 0.0
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(100)
        self._watch_timer.timeout.connect(lambda: self._check_capture(generation))
        self._watch_timer.start()
        self._emit_capture_status(self._last_data_at, force=True)

    def _state_changed(self, state):
        if self.active and state == QtAudio.State.StoppedState and self.source.error() != QtAudio.Error.NoError:
            self.stop()
            self.failed.emit('麦克风采集已中断，请检查输入设备')

    def _read(self):
        if not self.active:
            return
        sample_types = {QAudioFormat.SampleFormat.Int16: 'int16', QAudioFormat.SampleFormat.Int32: 'int32',
            QAudioFormat.SampleFormat.Float: 'float', QAudioFormat.SampleFormat.UInt8: 'uint8'}
        try:
            raw = self._carry + bytes(self.device.readAll())
            boundary = len(raw) // self.format.bytesPerFrame() * self.format.bytesPerFrame()
            self._carry = raw[boundary:]
            pcm = normalize_pcm(raw[:boundary], self.format.channelCount(),
                                sample_types[self.format.sampleFormat()])
            now = time.monotonic()
            if pcm:
                self._last_data_at = now
                self._received_bytes += len(pcm)
                frame_bytes = max(2, int(self.format.sampleRate() * .02) * 2)
                self._peak_level = max(self._peak_level, max(
                    audioop.rms(pcm[offset:offset + frame_bytes], 2) / 32768
                    for offset in range(0, len(pcm), frame_bytes)))
            wav = self.capture.feed(pcm, now)
            self.level_changed.emit(self.capture.level)
            if wav:
                self._deliver_utterance(wav, now)
            else:
                self._emit_capture_status(now)
        except (ValueError, KeyError) as error:
            self.stop()
            self.failed.emit(str(error))

    def _check_capture(self, generation):
        """读音频事件之外也检查交卷与断流，旧定时器不能碰新录音。"""
        if not self.active or generation != self._generation:
            return
        try:
            available = getattr(self.device, 'bytesAvailable', None)
            if callable(available) and available() > 0:
                self._read()
            if not self.active:
                return
            now = time.monotonic()
            wav = self.capture.finish_if_due(now)
            if wav:
                self._deliver_utterance(wav, now)
                return
            if now - self._last_data_at >= self.DATA_TIMEOUT_SECONDS:
                self._emit_capture_status(now, force=True, state='no_data')
                self.stop()
                self.failed.emit('麦克风没有持续收到音频数据，请检查输入设备、权限或蓝牙连接')
                return
            self._emit_capture_status(now)
        except (RuntimeError, OSError):
            self.stop()
            self.failed.emit('麦克风读取音频数据失败，请重新连接设备后重试')

    def _emit_capture_status(self, now, *, force=False, state=None, wav_seconds=None):
        if not self.capture or (not force and now - self._last_status_at < .5):
            return
        self._last_status_at = now
        recording = self.capture.started_at is not None
        stats = {
            'state': state or ('recording' if recording else 'waiting'),
            'recording': recording, 'level': round(self.capture.level, 6),
            'peak_level': round(self._peak_level, 6), 'threshold': self.capture.threshold,
            'received_ms': round(self._received_bytes / (self.format.sampleRate() * 2) * 1000),
            'buffered_ms': round(len(self.capture.buffer) / (self.format.sampleRate() * 2) * 1000),
            'last_pcm_age_ms': round(max(0, now - self._last_data_at) * 1000),
            'sample_rate': self.format.sampleRate(),
        }
        if wav_seconds is not None:
            stats['wav_seconds'] = wav_seconds
        self.last_diagnostics = stats
        self.capture_status.emit(dict(stats))

    def _deliver_utterance(self, wav, now):
        with wave.open(io.BytesIO(wav), 'rb') as audio:
            duration = round(audio.getnframes() / audio.getframerate(), 3)
        self._emit_capture_status(now, force=True, state='segment_ready', wav_seconds=duration)
        self.stop()
        self.utterance.emit(wav)

    def stop(self):
        self._generation += 1
        self.active = False
        if self._watch_timer is not None:
            self._watch_timer.stop()
            self._watch_timer.timeout.disconnect()
            self._watch_timer.deleteLater()
            self._watch_timer = None
        self.level_changed.emit(0.0)
        if self.source:
            self.source.stop()
            self.source.deleteLater()
        self.source = self.device = self.capture = None
