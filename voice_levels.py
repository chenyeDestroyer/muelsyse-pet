"""16位PCM的音量包络：每25ms存一个数字，不保存原始声音或访问设备。"""
import audioop
from dataclasses import dataclass


@dataclass(frozen=True)
class PcmEnvelope:
    sample_rate: int
    window_frames: int
    frame_count: int
    levels: tuple

    def level_at(self, processed_us):
        """按实际处理进度定位；0表示还未播放，结尾之后也归零。"""
        if processed_us <= 0 or processed_us * self.sample_rate >= self.frame_count * 1_000_000:
            return 0.0
        frame = int(processed_us) * self.sample_rate // 1_000_000
        return self.levels[frame // self.window_frames]


def build_pcm_envelope(pcm, sample_rate, channels, window_ms=25):
    """左右声道按共同能量计算RMS，避免反相立体声被误判为静音。"""
    if sample_rate <= 0 or channels not in (1, 2) or window_ms <= 0:
        raise ValueError('音量计算需要有效采样率、单/双声道与正数时间窗')
    frame_bytes = channels * 2
    if len(pcm) % frame_bytes:
        raise ValueError('PCM数据包含不完整的声音帧')
    window_frames = max(1, int(sample_rate * window_ms / 1000))
    window_bytes = window_frames * frame_bytes
    levels = tuple(audioop.rms(pcm[start:start + window_bytes], 2) / 32768
                   for start in range(0, len(pcm), window_bytes))
    return PcmEnvelope(sample_rate, window_frames, len(pcm) // frame_bytes, levels)
