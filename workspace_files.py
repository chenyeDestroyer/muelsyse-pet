"""Bounded text-file output inside the configured notes workspace."""

import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4


SUPPORTED_FORMATS = {'md', 'txt', 'json'}
MAX_FILE_BYTES = 256 * 1024


class WorkspaceFileStore:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()

    def save(self, title: str, content: str, *, relative_path: str = '', file_format: str = 'md') -> Path:
        if not isinstance(title, str) or not isinstance(content, str) or not title.strip() or not content.strip():
            raise ValueError('文件标题和内容不能为空')
        if not isinstance(relative_path, str) or not isinstance(file_format, str):
            raise ValueError('目标路径或文件格式无效')
        relative_path, file_format = relative_path.strip(), file_format.strip().lower().lstrip('.')
        if file_format not in SUPPORTED_FORMATS:
            raise ValueError('目前只支持 .md、.txt 和 .json 文本文件')
        if relative_path:
            if len(relative_path) > 240 or any(ord(char) < 32 for char in relative_path):
                raise ValueError('目标相对路径过长或包含无效字符')
            requested = Path(relative_path)
            if requested.is_absolute() or requested.drive or '..' in requested.parts or requested.is_reserved():
                raise ValueError('只能写入工作目录内的相对路径')
            target = (self.root / requested).resolve()
            if target == self.root or not target.is_relative_to(self.root):
                raise ValueError('目标路径超出工作目录')
            if target.suffix.lower() != f'.{file_format}':
                raise ValueError('文件后缀与指定格式不一致')
        else:
            filename = datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8]
            target = self.root / f'{filename}.{file_format}'

        if file_format == 'md':
            text = f'# {title.strip()}\n\n{content.strip()}\n'
        elif file_format == 'txt':
            text = content.strip() + '\n'
        else:
            try:
                parsed = json.loads(content)
            except (TypeError, ValueError):
                raise ValueError('JSON 正文不是有效的 JSON，文件未保存') from None
            text = json.dumps(parsed, ensure_ascii=False, indent=2) + '\n'
        if len(text.encode('utf-8')) > MAX_FILE_BYTES:
            raise ValueError('生成文件超过 256 KB，请拆分内容')

        target.parent.mkdir(parents=True, exist_ok=True)
        # Recheck after creating parents, including pre-existing junctions/symlinks.
        if not target.resolve().is_relative_to(self.root):
            raise ValueError('目标路径超出工作目录')
        created = False
        try:
            with target.open('x', encoding='utf-8', newline='\n') as stream:
                created = True
                stream.write(text)
        except FileExistsError:
            raise ValueError('目标文件已存在；请换一个文件名，当前不会覆盖旧文件') from None
        except OSError:
            if created:
                target.unlink(missing_ok=True)
            raise
        return target
