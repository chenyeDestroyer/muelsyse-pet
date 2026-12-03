"""Validated attachment drafts shared by desktop-composer UI actions.

Selecting a file does not send it or save a second copy. Immutable bytes stay in
memory until AppRuntime accepts the request and stores its session attachments.
"""

import base64
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Iterable, Literal
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from image_limits import MAX_IMAGE_PIXELS, image_max_bytes, image_max_mb

from text_attachments import (
    ALLOWED_SUFFIXES,
    MAX_FILES,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    decode_attachments,
)


IMAGE_SUFFIXES = {'.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG', '.webp': 'WEBP'}
_FORMAT_SUFFIX = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}
_PASTED_IMAGE_NAME = '粘贴的图片.png'


@dataclass(frozen=True)
class PendingAttachment:
    """An unsubmitted file: stable ID, displayed name and original encoded bytes."""

    id: str
    kind: Literal['image', 'text']
    name: str
    data: bytes


def _check_name(name: str, suffixes) -> None:
    if (not isinstance(name, str) or not name or len(name) > 120
            or name != Path(name).name or '/' in name or '\\' in name
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or any(char in name for char in ':<>"|?*')
            or Path(name).suffix.lower() not in suffixes):
        raise ValueError('请添加受支持的文件，文件名不能包含路径或特殊字符')


def _check_image(data: bytes) -> str:
    if not isinstance(data, bytes) or not data:
        raise ValueError('图片不能为空或无法识别')
    maximum_mb = image_max_mb()
    if len(data) > maximum_mb * 1024 * 1024:
        raise ValueError(f'图片不能超过 {maximum_mb} MB')
    try:
        with Image.open(BytesIO(data)) as picture:
            format = picture.format
            if format not in _FORMAT_SUFFIX:
                raise ValueError('只支持 PNG、JPEG 或 WebP 图片')
            if picture.width * picture.height > MAX_IMAGE_PIXELS:
                raise ValueError(f'图片不能超过 {MAX_IMAGE_PIXELS // 10_000} 万像素')
            picture.verify()
        # verify() checks the file structure; loading also detects bad pixel data.
        with Image.open(BytesIO(data)) as picture:
            picture.load()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError('图片无法识别或已损坏') from None
    return format


def _text_payload(item: PendingAttachment) -> dict:
    return {'name': item.name, 'content_base64': base64.b64encode(item.data).decode('ascii')}


def _validate_items(items: list[PendingAttachment]) -> None:
    """Validate the whole proposed draft before changing the existing one."""
    if any(not isinstance(item, PendingAttachment) for item in items):
        raise ValueError('附件草稿无效')
    ids = [item.id for item in items]
    if any(not isinstance(identifier, str) or not identifier for identifier in ids):
        raise ValueError('附件编号无效')
    if len(set(ids)) != len(ids):
        raise ValueError('附件编号重复')
    images = [item for item in items if item.kind == 'image']
    files = [item for item in items if item.kind == 'text']
    if len(images) + len(files) != len(items):
        raise ValueError('附件类型无效')
    if len(images) > 1:
        raise ValueError('目前每次只支持 1 张图片，请先删除现有图片再添加')
    if len(files) > MAX_FILES:
        raise ValueError(f'每次最多添加 {MAX_FILES} 个文件')
    for item in images:
        _check_name(item.name, IMAGE_SUFFIXES)
        format = _check_image(item.data)
        if IMAGE_SUFFIXES[Path(item.name).suffix.lower()] != format:
            raise ValueError('图片实际格式与文件名后缀不一致，请使用正确的后缀')
    total = 0
    for item in files:
        _check_name(item.name, ALLOWED_SUFFIXES)
        if not isinstance(item.data, bytes) or not item.data:
            raise ValueError('文件附件不能为空')
        if len(item.data) > MAX_FILE_BYTES:
            raise ValueError(f'单个文件附件不能超过 {MAX_FILE_BYTES / (1024 * 1024):g} MiB')
        total += len(item.data)
        if total > MAX_TOTAL_BYTES:
            raise ValueError(f'文件附件合计不能超过 {MAX_TOTAL_BYTES / (1024 * 1024):g} MiB')
    # 统一解析器按格式读取文本、PDF 和 Office；原始容器不能直接当 UTF-8 解码。
    # 只在所有文件通过后提交草稿，损坏文件和超限不会丢失已有附件。
    decode_attachments([_text_payload(item) for item in files])


class AttachmentDraft:
    """A basket of chosen attachments; failed additions keep the basket intact."""

    def __init__(self):
        self.items: list[PendingAttachment] = []

    def _add(self, kind: Literal['image', 'text'], name: str, data: bytes) -> PendingAttachment:
        item = PendingAttachment(uuid4().hex, kind, name, data)
        proposed = [*self.items, item]
        _validate_items(proposed)
        self.items.append(item)
        return item

    def add_file(self, path) -> PendingAttachment:
        """Read at most the accepted size plus one byte before decoding a file."""
        try:
            path = Path(path)
        except (TypeError, ValueError):
            raise ValueError('文件路径无效') from None
        suffix = path.suffix.lower()
        if suffix not in IMAGE_SUFFIXES and suffix not in ALLOWED_SUFFIXES:
            raise ValueError('支持 PNG/JPEG/WebP 图片、文本或代码，以及 PDF/DOCX/XLSX/PPTX 文件')
        maximum = image_max_bytes() if suffix in IMAGE_SUFFIXES else MAX_FILE_BYTES
        try:
            with path.open('rb') as file:
                data = file.read(maximum + 1)
        except (OSError, ValueError):
            raise ValueError('无法读取文件，请确认文件存在且可以打开') from None
        if suffix in IMAGE_SUFFIXES:
            return self.add_image(data, path.name)
        return self.add_text(data, path.name)

    def add_image(self, data: bytes, name: str = _PASTED_IMAGE_NAME) -> PendingAttachment:
        if any(item.kind == 'image' for item in self.items):
            raise ValueError('目前每次只支持 1 张图片，请先删除现有图片再添加')
        format = _check_image(data)
        if name == _PASTED_IMAGE_NAME:
            name = '粘贴的图片' + _FORMAT_SUFFIX[format]
        return self._add('image', name, data)

    def add_text(self, data: bytes, name: str) -> PendingAttachment:
        return self._add('text', name, data)

    def add_draft_text(self, text: str) -> PendingAttachment:
        """Stage a TXT attachment when the user selects that action."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError('输入框没有可转为附件的文本')
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        name = f'聊天草稿-{stamp}-{uuid4().hex[:8]}.txt'
        return self.add_text(text.encode('utf-8'), name)

    def remove(self, identifier: str) -> bool:
        for index, item in enumerate(self.items):
            if item.id == identifier:
                del self.items[index]
                return True
        return False

    def clear_sent(self, identifiers: Iterable[str]) -> int:
        """Delete accepted IDs, preserving attachments added after submission."""
        identifiers = set(identifiers)
        before = len(self.items)
        self.items[:] = [item for item in self.items if item.id not in identifiers]
        return before - len(self.items)

    def clear(self) -> None:
        self.items.clear()

    def restore(self, items: Iterable[PendingAttachment]) -> None:
        proposed = list(items)
        _validate_items(proposed)
        self.items[:] = proposed

    def snapshot(self) -> tuple[PendingAttachment, ...]:
        return tuple(self.items)

    def payload(self) -> dict:
        """Build the existing runtime's transport shape without storing it anywhere."""
        _validate_items(self.items)
        picture = next((item for item in self.items if item.kind == 'image'), None)
        return {
            'image': ({'content_base64': base64.b64encode(picture.data).decode('ascii')}
                      if picture is not None else None),
            'attachments': [_text_payload(item) for item in self.items if item.kind == 'text'],
        }
