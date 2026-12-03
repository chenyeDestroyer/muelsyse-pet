"""读取 Ark-codex-skill 动画包，并把透明帧画到现有桌宠的固定画布。

manifest.json 是外部数据，只描述帧和位置；这里不会执行里面的文字。
"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from threading import RLock, Thread, current_thread
from time import monotonic

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap


MAX_MANIFEST_BYTES = 256 * 1024
MAX_FRAMES_PER_STATE = 3000
MAX_STATES = 128
# 扩展动作种类时，仍保留原先 20×3000 帧的整包规模上限。
MAX_TOTAL_FRAMES = 60_000
FRAME_CACHE_BYTES = 192 * 1024 * 1024
PREFETCH_SHUTDOWN_TIMEOUT = 2.0
_STATE_NAME = re.compile(r'^[a-z][a-z0-9_]*$')
_UI_TO_PACK = {
    'idle': 'idle',
    'touch': 'interact',
    'move': 'move',
    'sit': 'sit',
    'sleep': 'sleep',
    # 来源包没有与模型回答同步的专用动作；先使用待机，不伪装成说话。
    'thinking': 'idle',
    'speaking': 'idle',
}


@dataclass(frozen=True)
class ArkAnimationState:
    name: str
    frames: tuple[Path, ...]
    bbox: tuple[int, int, int, int]
    folder: str

    @property
    def count(self) -> int:
        return len(self.frames)

    @property
    def width(self) -> int:
        return self.bbox[2] - self.bbox[0] + 1

    @property
    def height(self) -> int:
        return self.bbox[3] - self.bbox[1] + 1


@dataclass(frozen=True)
class ArkAnimationPack:
    root: Path
    fps: int
    size: int
    states: dict[str, ArkAnimationState]
    default_state: str

    def display_size(self, reference_height: int) -> QSize:
        """以待机高度定比例；大动作只扩展画布，不再缩小整个角色。"""
        margin = 4
        if (isinstance(reference_height, bool) or not isinstance(reference_height, int)
                or reference_height <= margin * 2):
            raise ValueError('桌宠参考高度必须是大于 8 的整数。')
        reference = self.states.get('idle') or self.states.get('relax') or self.states[self.default_state]
        scale = (reference_height - margin * 2) / reference.height
        width = max(state.width for state in self.states.values())
        height = max(state.height for state in self.states.values())
        return QSize(math.ceil(width * scale) + margin * 2,
                     math.ceil(height * scale) + margin * 2)

    @property
    def interval_ms(self) -> int:
        # 向下取整：60 FPS 用 16ms 唤醒，实际帧号由经过的时间确定。
        return max(1, int(1000 / self.fps))

    def resolve_state(self, ui_state: str) -> str:
        candidate = _UI_TO_PACK.get(ui_state, ui_state)
        if candidate in self.states:
            return candidate
        if ui_state in self.states:
            return ui_state
        return self.default_state


def _positive_int(value, label: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f'manifest.json 的 {label} 必须是 1 到 {maximum} 的整数。')
    return value


def load_ark_pack(folder) -> ArkAnimationPack:
    """先检查清单和每张预期帧，避免播放到一半才发现文件不见了。"""
    root = Path(folder).expanduser().resolve()
    manifest_path = root / 'manifest.json'
    try:
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ValueError('manifest.json 过大，请检查动画包。')
        manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f'无法读取 manifest.json：{manifest_path}') from error
    if not isinstance(manifest, dict):
        raise ValueError('manifest.json 顶层必须是对象。')
    fps = _positive_int(manifest.get('fps'), 'fps', 120)
    size = _positive_int(manifest.get('size'), 'size', 4096)
    raw_states = manifest.get('states')
    if not isinstance(raw_states, dict) or not raw_states or len(raw_states) > MAX_STATES:
        raise ValueError(f'manifest.json 的 states 至少需要一种动作，最多支持 {MAX_STATES} 种。')

    states = {}
    total_frames = 0
    for name, info in raw_states.items():
        if not isinstance(name, str) or not _STATE_NAME.fullmatch(name) or not isinstance(info, dict):
            raise ValueError('manifest.json 的动作名称或内容无效。')
        folder_name = info.get('folder', name)
        if not isinstance(folder_name, str) or not _STATE_NAME.fullmatch(folder_name):
            raise ValueError(f'{name} 的 folder 名称无效。')
        count = _positive_int(info.get('count'), f'{name}.count', MAX_FRAMES_PER_STATE)
        total_frames += count
        if total_frames > MAX_TOTAL_FRAMES:
            raise ValueError(f'manifest.json 的总帧数不能超过 {MAX_TOTAL_FRAMES}。')
        bbox = info.get('bbox')
        if (not isinstance(bbox, list) or len(bbox) != 4 or
                any(isinstance(n, bool) or not isinstance(n, int) for n in bbox)):
            raise ValueError(f'{name} 的 bbox 必须是四个整数 [左, 上, 右, 下]。')
        left, top, right, bottom = bbox
        if not (0 <= left <= right < size and 0 <= top <= bottom < size):
            raise ValueError(f'{name} 的 bbox 超出 {size}×{size} 画布。')
        frame_dir = root / 'frames' / folder_name
        frames = tuple(frame_dir / f'frame_{index:04d}.png' for index in range(count))
        missing = next((path for path in frames if not path.is_file()), None)
        if missing:
            raise ValueError(f'缺少动画帧：{missing}')
        states[name] = ArkAnimationState(name, frames, tuple(bbox), folder_name)
    if 'idle' in states:
        default_state = 'idle'
    elif 'relax' in states:
        default_state = 'relax'
    else:
        default_state = next(iter(states))
    return ArkAnimationPack(root, fps, size, states, default_state)


class ArkFrameAdapter:
    """按 bbox 裁切；所有动作使用同一缩放比例，再沿画布底边居中。"""

    def __init__(self, pack: ArkAnimationPack):
        self.pack = pack
        # 只缓存已经缩放的角色裁片与整数位置，不为每帧重复保存整块透明背景。
        self._cache: OrderedDict[tuple, tuple[QImage, int, int]] = OrderedDict()
        self.cache_budget = FRAME_CACHE_BYTES
        self._cache_bytes = 0
        self._lock = RLock()
        self._epoch = 0
        self._lifetime = 0
        self._warmup_queue = OrderedDict()
        self._warmup_worker = None
        self._warmup_active = False
        self._warmup_lifetime = None
        self._worker = None
        self._worker_epoch = None
        # 状态快速切换时旧批次还可能解码最后两张图，不能只保留最新线程。
        self._workers: set[Thread] = set()
        self._clearing = False
        self._clear_calls = 0
        self.max_width = max(state.width for state in pack.states.values())
        self.max_height = max(state.height for state in pack.states.values())

    def render(self, state_name: str, index: int, target: QSize) -> QPixmap:
        # QImage 可以在后台处理；QPixmap 只在窗口线程创建。
        return QPixmap.fromImage(self._render_image(state_name, index, target))

    def _frame_rect(self, state, target):
        margin = 4
        scale = min((target.width() - margin * 2) / self.max_width,
                    (target.height() - margin * 2) / self.max_height)
        if scale <= 0:
            raise ValueError('桌宠窗口太小，无法绘制动画。')
        width, height = state.width * scale, state.height * scale
        return QRectF((target.width() - width) / 2,
                      target.height() - margin - height, width, height)

    def reference_rect(self, target):
        """稳定的站立范围：小球和气泡不会随动作或透明留白上下跳。"""
        reference = (self.pack.states.get('idle') or self.pack.states.get('relax')
                     or self.pack.states[self.pack.default_state])
        return self._frame_rect(reference, target)

    def _storage_rect(self, frame_rect, target):
        # 取整并多留一圈像素，保留非整数缩放边缘的透明度与平滑插值结果。
        return frame_rect.toAlignedRect().adjusted(-1, -1, 1, 1).intersected(
            QRectF(0, 0, target.width(), target.height()).toRect())

    def _compose_cached(self, stored, target):
        crop, left, top = stored
        canvas = QImage(target, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        # 整数位置原尺寸放回，不再次缩放；Source保证半透明像素原样复制。
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(left, top, crop)
        painter.end()
        return canvas

    def _render_image(self, state_name, index, target, epoch=None, *, lifetime=None):
        state = self.pack.states[state_name]
        if not 0 <= index < state.count or target.width() <= 0 or target.height() <= 0:
            raise ValueError('动画帧序号或显示尺寸无效。')
        key = (state_name, str(state.frames[index]), target.width(), target.height())
        with self._lock:
            if lifetime is None:
                lifetime = self._lifetime
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
        if cached is not None:
            return self._compose_cached(cached, target)
        image = QImage(str(state.frames[index]))
        if image.isNull() or image.width() != self.pack.size or image.height() != self.pack.size:
            raise ValueError(f'动画帧损坏或画布尺寸不符：{state.frames[index]}')

        frame_rect = self._frame_rect(state, target)
        left, top, _, _ = state.bbox
        canvas = QImage(target, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(
            frame_rect,
            image,
            QRectF(left, top, state.width, state.height),
        )
        painter.end()
        storage_rect = self._storage_rect(frame_rect, target)
        stored = (canvas.copy(storage_rect), storage_rect.left(), storage_rect.top())
        with self._lock:
            if self._clearing or lifetime != self._lifetime or (epoch is not None and epoch != self._epoch):
                return canvas
            if key not in self._cache:
                self._cache[key] = stored
                self._cache_bytes += stored[0].sizeInBytes()
            while self._cache_bytes > self.cache_budget and self._cache:
                _, removed = self._cache.popitem(last=False)
                self._cache_bytes -= removed[0].sizeInBytes()
        return canvas

    def prepare_actions(self, state_names, target, *, frame_count=4):
        """在切换前预热开头几帧；只操作 QImage，不取消正在播放动作的预读。"""
        target = QSize(target)
        with self._lock:
            if self._clearing:
                return
            for name in state_names:
                state = self.pack.states.get(name)
                if state is None:
                    continue
                for index in range(min(state.count, frame_count)):
                    key = (name, str(state.frames[index]), target.width(), target.height())
                    if key in self._cache:
                        self._cache.move_to_end(key)
                    else:
                        self._warmup_queue[key] = (name, index, target)
            if not self._warmup_queue:
                return
            if (self._warmup_active
                    and self._warmup_lifetime == self._lifetime):
                return
            lifetime = self._lifetime

            def warm():
                try:
                    while True:
                        with self._lock:
                            if lifetime != self._lifetime or not self._warmup_queue:
                                # 在锁内卸下登记，避免队列刚加任务时旧线程正准备退出。
                                if self._warmup_worker is current_thread():
                                    self._warmup_active = False
                                return
                            _, (name, index, size) = self._warmup_queue.popitem(last=False)
                        try:
                            self._render_image(name, index, size, lifetime=lifetime)
                        except ValueError:
                            # 正式播放负责报告损坏帧；后台不操作窗口或修改逻辑状态。
                            continue
                finally:
                    with self._lock:
                        if self._warmup_worker is current_thread():
                            self._warmup_active = False
                        self._workers.discard(current_thread())

            worker = Thread(target=warm, daemon=True, name='pet-action-warmup')
            self._warmup_worker, self._warmup_lifetime = worker, lifetime
            self._warmup_active = True
            self._workers.add(worker)
            worker.start()

    def prefetch(self, state_name, index, target, *, loop=True):
        """后台预读当前帧之后的窗口；有内存上限，不一次塞入所有大动作。"""
        with self._lock:
            if self._clearing:
                return
            if self._worker is not None and self._worker.is_alive() and self._worker_epoch == self._epoch:
                return
            epoch = self._epoch
        state = self.pack.states[state_name]
        storage_rect = self._storage_rect(self._frame_rect(state, target), target)
        capacity = max(1, self.cache_budget // max(1, storage_rect.width() * storage_rect.height() * 4) - 2)
        count = min(state.count, capacity, 360)
        if not loop:
            # 一次播放无需预读下一轮；否则临近结束会把尾帧和待机预热挤出缓存。
            count = min(count, max(0, state.count - index))
        if count == 0:
            return
        target = QSize(target)
        def warm():
            try:
                # 两个解码线程，每次最多两张在途；避免无限提交占满内存。
                with ThreadPoolExecutor(max_workers=2, thread_name_prefix='pet-image-decode') as decoder:
                    for offset in range(0, count, 2):
                        with self._lock:
                            if epoch != self._epoch:
                                return
                        futures = [decoder.submit(self._render_image, state_name,
                            (index + position) % state.count, target, epoch)
                            for position in range(offset, min(offset + 2, count))]
                        try:
                            for future in futures:
                                future.result()
                        except ValueError:
                            # 正式播放该帧时仍会报告错误，预读不在后台操作窗口。
                            return
            finally:
                # executor退出时已等待在途解码结束，此时才算整批预读结束。
                with self._lock:
                    self._workers.discard(current_thread())
        worker = Thread(target=warm, daemon=True, name='pet-frame-prefetch')
        with self._lock:
            # 创建线程期间可能恰好发生换动作/清理；过期任务不再启动。
            if self._clearing or epoch != self._epoch:
                return
            if self._worker is not None and self._worker.is_alive() and self._worker_epoch == epoch:
                return
            self._worker, self._worker_epoch = worker, epoch
            self._workers.add(worker)
            # 登记与start在同一个锁内完成，clear不会join到尚未start的线程。
            worker.start()

    def clear(self):
        """关闭或换包时取消所有批次，并短暂等待文件读取退出；之后仍可预读。"""
        with self._lock:
            self._epoch += 1
            self._lifetime += 1
            self._warmup_queue.clear()
            self._clear_calls += 1
            self._clearing = True
            workers = tuple(self._workers)
            self._cache.clear()
            self._cache_bytes = 0
        deadline = monotonic() + PREFETCH_SHUTDOWN_TIMEOUT
        try:
            # 解码完成需要写缓存锁，join必须放在锁外；总等待时间共享一个上限。
            for worker in workers:
                worker.join(max(0, deadline - monotonic()))
            if any(worker.is_alive() for worker in workers):
                raise RuntimeError('动画预读线程未能及时退出，请稍后再关闭或切换动画包。')
        finally:
            with self._lock:
                self._clear_calls -= 1
                self._clearing = self._clear_calls > 0

    def cancel_prefetch(self):
        with self._lock:
            self._epoch += 1
