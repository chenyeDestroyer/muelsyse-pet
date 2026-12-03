"""麦克风的一小段PCM如何变成一句WAV；这里不访问麦克风和网络。"""
import audioop
import io
import struct
import wave


def wav_bytes(pcm, sample_rate=16000):
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        audio.writeframes(pcm)
    return output.getvalue()


def normalize_pcm(data, channels, sample_type):
    """声卡若输出浮点或双声道，转成ASR易处理的单声道16位PCM。"""
    if sample_type == 'float':
        count = len(data) // 4
        values = (max(-32768, min(32767, round(value * 32767)))
                  for (value,) in struct.iter_unpack('<f', data[:count * 4]))
        data = b''.join(struct.pack('<h', value) for value in values)
    elif sample_type == 'int32':
        data = audioop.lin2lin(data[:len(data) // 4 * 4], 4, 2)
    elif sample_type == 'uint8':
        data = audioop.lin2lin(audioop.bias(data, 1, -128), 1, 2)
    if channels == 2:
        data = audioop.tomono(data[:len(data) // 4 * 4], 2, .5, .5)
    elif channels != 1:
        raise ValueError('当前麦克风只支持单声道或双声道，请切换输入设备')
    return data[:len(data) // 2 * 2]


class VoiceActivityBuffer:
    """像等别人说完一句话：声音超过门槛开始记，连续安静一会儿交卷。"""
    def __init__(self, sample_rate, *, threshold=.025, silence_ms=900, maximum_seconds=30):
        self.sample_rate = sample_rate
        self.threshold = float(threshold)
        self.silence_seconds = silence_ms / 1000
        self.max_bytes = int(maximum_seconds * sample_rate * 2)
        self.maximum_seconds = float(maximum_seconds)
        self._frame_bytes = max(2, int(sample_rate * .02) * 2)
        self._preroll_bytes = int(sample_rate * .2) * 2
        self.reset()

    def reset(self):
        self.buffer = bytearray()
        self.preroll = b''
        self.started_at = None
        self.last_voice = None
        self.level = 0.0
        self._audio_end = None

    def feed(self, pcm, now):
        if not pcm:
            return self.finish_if_due(now)
        # 声卡一次可能交来「前面说话、后面安静」的一大包数据。
        # 每20ms判断一次，不能用整包平均音量把后面的停顿吞掉。
        duration = len(pcm) / (self.sample_rate * 2)
        started = now - duration
        if self._audio_end is not None:
            # 多个排队读块可能几乎同时抵达；音频顺序仍按样本长度推进。
            started = max(started, self._audio_end)
        self._audio_end = started + duration
        for offset in range(0, len(pcm), self._frame_bytes):
            frame = pcm[offset:offset + self._frame_bytes]
            frame_end = started + (offset + len(frame)) / (self.sample_rate * 2)
            self.level = audioop.rms(frame, 2) / 32768
            audible = self.level >= self.threshold
            if self.started_at is None:
                if not audible:
                    self.preroll = (self.preroll + frame)[-self._preroll_bytes:]
                    continue
                self.started_at = frame_end - len(frame) / (self.sample_rate * 2)
                self.buffer.extend(self.preroll)
            if audible:
                self.last_voice = frame_end
            self.buffer.extend(frame)
            result = self.finish_if_due(frame_end)
            if result is not None:
                return result
        return None

    def finish_if_due(self, now):
        """定时器也能检查交卷时间；不伪造静音，也不提交尚未开口的空音频。"""
        if self.started_at is None:
            return None
        reached_limit = (len(self.buffer) >= self.max_bytes
                         or now - self.started_at >= self.maximum_seconds)
        ended = (self.last_voice is not None
                 and now - self.last_voice >= self.silence_seconds - 1e-9)
        if reached_limit or ended:
            duration = len(self.buffer) / (self.sample_rate * 2)
            result = wav_bytes(bytes(self.buffer[:self.max_bytes]), self.sample_rate) if duration >= .25 else None
            self.reset()
            return result
        return None
