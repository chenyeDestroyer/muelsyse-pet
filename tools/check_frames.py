"""检查状态帧序列的画布一致性和角色对齐。

用法：
    python tools/check_frames.py data/pet_assets/缪尔赛思
    python tools/check_frames.py data/pet_assets/缪尔赛思/speaking

每个状态的帧应该和基准帧落在同一个位置。切换状态时角色跳位，
绝大多数是这里的偏差超限，而不是动画本身的问题。
基准帧是 data/pet_assets/<角色>/reference_frame.png，
即立绘缩放到 1024x1024 的未标注版本（也可直接当 speaking/01.png 复用）。
"""

import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ui.pet_animation import FRAME_SUFFIXES, natural_key  # noqa: E402

ASSET_ROOT = Path(__file__).resolve().parents[1] / 'data' / 'pet_assets'
REFERENCE_NAME = 'reference_frame.png'
REFERENCE_PREFIX = 'reference'   # 基准帧和标注参考图都不算状态帧
BOX_TOLERANCE = 0.03   # 归一化后允许 3% 画布的偏差
MIN_FRAMES = 2


def find_reference(start):
    """向上找到包含基准帧的目录，或直接接受显式给出的基准帧路径。"""
    current = Path(start).resolve()
    if current.is_file() and current.name == REFERENCE_NAME:
        return current
    if current.is_file():
        current = current.parent
    for candidate in [current, *current.parents]:
        target = candidate / REFERENCE_NAME
        if target.is_file():
            return target
        nested = candidate
        break
    for candidate in [nested, *nested.parents, ASSET_ROOT]:
        target = candidate / REFERENCE_NAME
        if target.is_file():
            return target
    return None


def frame_paths(folder, skip=()):
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in FRAME_SUFFIXES
                   and p.name not in skip
                   and not p.name.startswith(REFERENCE_PREFIX)),
                  key=natural_key)


def alpha_box(path):
    with Image.open(path) as image:
        if image.mode not in ('RGBA', 'LA'):
            return None, image.size
        return image.getchannel('A').getbbox(), image.size


def normalize(box, size):
    """bbox 是 (l, t, r, b)，size 是 (w, h)，不能直接 zip——那会被截成两项。"""
    width, height = size
    left, top, right, bottom = box
    return tuple(round(value * 100 / extent, 1)
                 for value, extent in ((left, width), (top, height),
                                       (right, width), (bottom, height)))


def check_state(folder, reference_box, reference_size):
    paths = frame_paths(folder)
    if not paths:
        return False, '没有找到帧文件'
    if len(paths) < MIN_FRAMES:
        return False, f'只有 {len(paths)} 帧，至少需要 {MIN_FRAMES} 帧才能形成循环'

    problems = []
    worst = ('', 0.0)
    baseline = normalize(reference_box, reference_size)
    for path in paths:
        box, size = alpha_box(path)
        if box is None:
            problems.append(f'{path.name} 没有透明通道（可能是不透明背景）')
            continue
        if size != reference_size:
            problems.append(f'{path.name} 画布 {size[0]}x{size[1]} 与基准 '
                            f'{reference_size[0]}x{reference_size[1]} 不一致')
        current = normalize(box, size)
        offset = max(abs(a - b) for a, b in zip(current, baseline))
        if offset > worst[1]:
            worst = (path.name, offset)
        if offset > BOX_TOLERANCE * 100:
            problems.append(f'{path.name} 角色区 {current}% 偏离基准 '
                            f'{baseline}% 达 {offset:.1f}%，切换时会跳位')

    summary = f'{len(paths)} 帧，最大偏差 {worst[1]:.1f}%（{worst[0]}）'
    if problems:
        return False, summary + '\n      ✗ ' + '\n      ✗ '.join(problems)
    return True, summary + '  ✓'


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    target = Path(argv[1])
    if not target.exists():
        print(f'找不到：{target}')
        return 2
    reference = find_reference(target)
    if reference is None:
        print(f'找不到基准帧 {REFERENCE_NAME}，请先在角色素材目录下放置它')
        return 2
    reference_box, reference_size = alpha_box(reference)
    if reference_box is None:
        print(f'基准帧 {reference} 没有透明通道，无法作为对齐基准')
        return 2

    print(f'基准 {reference.name} {reference_size[0]}x{reference_size[1]} '
          f'角色区 {normalize(reference_box, reference_size)}（%）\n')

    if frame_paths(target, skip=(REFERENCE_NAME,)):
        folders = [target]
    elif target.is_dir():
        folders = sorted(p for p in target.iterdir() if p.is_dir())
    else:
        folders = []
    if not folders:
        print(f'{target} 下没有可检查的帧目录')
        return 1

    failed = False
    for folder in folders:
        ok, result = check_state(folder, reference_box, reference_size)
        failed = failed or not ok
        print(f'[{folder.name}] {result}\n')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))