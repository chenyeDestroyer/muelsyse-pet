"""图片上传共用限额；每次读取配置，使网页保存后可立即生效。"""

import os


DEFAULT_IMAGE_MAX_MB = 50
MAX_CONFIGURABLE_IMAGE_MB = 50
MAX_IMAGE_PIXELS = 60_000_000


def image_max_mb() -> int:
    raw = os.environ.get('PET_IMAGE_MAX_MB', str(DEFAULT_IMAGE_MAX_MB))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError('单张图片上限必须是 1–50 MB 的整数') from None
    if not 1 <= value <= MAX_CONFIGURABLE_IMAGE_MB:
        raise ValueError('单张图片上限必须是 1–50 MB 的整数')
    return value


def image_max_bytes() -> int:
    return image_max_mb() * 1024 * 1024
