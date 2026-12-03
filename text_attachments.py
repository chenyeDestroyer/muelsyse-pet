"""Validate user supplied text files and build a bounded, untrusted model context."""

import base64
import binascii
from pathlib import Path

MAX_FILES = 6
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
ALLOWED_SUFFIXES = {'.txt', '.md', '.py', '.json', '.csv', '.js', '.ts', '.html', '.css', '.yaml', '.yml', '.log'}
ALLOWED_SUFFIXES |= {'.pdf', '.docx', '.xlsx', '.pptx', '.xml', '.tex', '.sql', '.ipynb'}


def decode_attachments(items):
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > MAX_FILES:
        raise ValueError(f'每次最多添加 {MAX_FILES} 个文本文件')
    result = []
    total = 0
    for item in items:
        if not isinstance(item, dict) or set(item) != {'name', 'content_base64'}:
            raise ValueError('文本附件参数无效')
        name, encoded = item['name'], item['content_base64']
        if (not isinstance(name, str) or not name or len(name) > 120 or name != Path(name).name
                or '/' in name or '\\' in name or any(ord(char) < 32 for char in name)
                or Path(name).suffix.lower() not in ALLOWED_SUFFIXES or not isinstance(encoded, str)):
            raise ValueError('请添加受支持的文本文件，文件名不能包含路径')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('文本附件编码无效') from None
        total += len(raw)
        if not raw or len(raw) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError('文本附件不能为空、包含二进制内容，或超过大小限制')
        from companion_harness.documents import extract_document
        parsed = extract_document(name, raw)
        content = parsed['text']
        result.append({'name': name, 'content': content, 'size': len(raw), '_original_bytes': raw})
    return result


def attachment_context(files):
    """Keep the full files in storage but pass the decoded texts to the model."""
    if not files:
        return ''
    parts = []
    for file in files:
        content = file['content']
        parts.append(f"文件：{file['name']}（原文 {len(file['content'])} 字符）\n{content}")
    return '\n\n'.join(parts)
