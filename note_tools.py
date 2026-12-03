"""供图调用的笔记工具。实际文件操作集中在 NotesRepository。"""

from pathlib import Path
import re

from pet_config import get_notes_dir
from notes_repository import NotesRepository
from workspace_files import WorkspaceFileStore


def get_repository() -> NotesRepository: # 豁免的部分是类型注释，对实际运行没有任何影响
    return NotesRepository(get_notes_dir())


def save_note(title: str, content: str, *, relative_path: str = '', file_format: str = 'md') -> str:
    # 旧的 Markdown 笔记保留原有 ID 和检索行为；指定文件单独走工作目录写入。
    if not relative_path and file_format == 'md':
        return str(get_repository().save(title, content).path)
    return str(WorkspaceFileStore(get_notes_dir()).save(
        title, content, relative_path=relative_path, file_format=file_format))


_TARGET = re.compile(r'(?:保存到|写入到|写到|导出到|存成|保存为)\s*[`“"]([^`”"\r\n]+)[`”"]')
_BARE_FILE = re.compile(r'(?:保存到|写入到|写到|导出到|存成|保存为)\s*[^\s`“"，。；;]+\.[A-Za-z0-9]{1,8}\b')


def requested_output(user_text: str, instruction: str = '') -> tuple[str, str]:
    """Only the user's current request can name a destination; model text cannot."""
    paths = _TARGET.findall(user_text)
    if paths:
        if len(paths) > 1:
            paths = [path for path in paths if path in instruction]
            if len(paths) != 1:
                raise ValueError('这轮有多个目标文件，请分别指定每份内容对应的路径')
        path = paths[0].strip()
        return path, Path(path).suffix.lower().lstrip('.')
    if _BARE_FILE.search(user_text):
        raise ValueError('请把目标相对路径放在反引号中，例如：保存到 `Python/self.txt`')
    if re.search(r'(?:保存|写入|存成|导出).{0,20}(?:\bjson\b|JSON文件)', user_text, re.I):
        return '', 'json'
    if re.search(r'(?:保存|写入|存成|导出).{0,20}(?:\btxt\b|文本文件)', user_text, re.I):
        return '', 'txt'
    return '', 'md'
