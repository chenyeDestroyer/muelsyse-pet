"""笔记存储模块：不依赖模型、LangGraph 或桌宠窗口。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from uuid import uuid4


@dataclass
class Note:
    note_id: str  # 相对笔记目录的路径去掉 .md 后缀，读取时使用这个 ID。
    title: str
    content: str
    path: Path
    modified_at: float


class NoteReferenceError(ValueError):
    """安全路径/编号校验拒绝，区别于解码、磁盘或仓库故障。"""


class NotesRepository:# 注意类中定义的函数的顺序是无关紧要的
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def save(self, title: str, content: str) -> Note:
        title, content = title.strip(), content.strip()
        if not title or not content:
            raise ValueError("笔记标题和内容不能为空")
        self.root.mkdir(parents=True, exist_ok=True) #如果路径中有多层不存在的文件夹（比如 notes/2023/10），它会自动递归创建所有缺失的父级目录。
        # 如果这个目录已经存在，程序会忽略它，不会报错
        note_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8] # 为这篇新笔记生成一个全局唯一的文件名
        path = self.root / f"{note_id}.md" # 拼接完整路径名
        with path.open("x", encoding="utf-8") as file: # 排他行创建，如果文件存在，会直接报错，打开文件并写入，随后关闭
            file.write(f"# {title}\n\n{content}\n")
        return self.read(note_id)

    def path_for(self, note_id: str) -> Path:
        # 允许子目录内的 Markdown ID，但不能借 ../ 或绝对路径读取别的目录。
        if not isinstance(note_id, str) or note_id in ('', '.', '..') or '\x00' in note_id or ':' in note_id:
            raise NoteReferenceError("无效的笔记 ID，请使用列表中显示的 ID")
        relative = Path(note_id)
        if relative.is_absolute() or '..' in relative.parts or relative.drive or relative.is_reserved():
            raise NoteReferenceError("无效的笔记 ID，请使用列表中显示的 ID")
        path = (self.root / f"{note_id}.md").resolve() # self.root就是文件夹位置
        if not path.is_relative_to(self.root):
            raise NoteReferenceError("笔记路径超出配置目录")
        return path

    def read(self, note_id: str) -> Note:
        path = self.path_for(note_id)
        raw = path.read_text(encoding="utf-8-sig")
        title = next((line[2:].strip() for line in raw.splitlines() if line.startswith("# ")), note_id)
        return Note(note_id, title, raw, path, path.stat().st_mtime) # 返回一个note的实例对象

    def list(self, limit: int | None = 20) -> list[Note]: # 整个函数的作用是找到库中前limit个文佳
        # 然后转换为实例对象，添加导列表中，最后取前limit个返回列表
        notes = []
        for path in self.root.rglob("*.md"):
            try:
                relative_id = path.relative_to(self.root).with_suffix('').as_posix()
                notes.append(self.read(relative_id))
            except (OSError, UnicodeError, ValueError):
                continue  # 单个不可读取的文件不影响其他笔记。
        notes.sort(key=lambda n: (n.modified_at, n.note_id), reverse=True)
        return notes[:limit]

    def catalog(self) -> list[dict]:
        """Read bounded title headers for location; original bodies stay behind read()."""
        rows = []
        for path in self.root.rglob('*.md'):
            if not path.resolve().is_relative_to(self.root):
                continue
            try:
                note_id = path.relative_to(self.root).with_suffix('').as_posix()
                with path.open(encoding='utf-8-sig') as stream:
                    header = stream.read(4096)
                title = next((line[2:].strip() for line in header.splitlines() if line.startswith('# ')), note_id)
                rows.append({'note_id': note_id, 'title': title, 'modified_at': path.stat().st_mtime})
            except (OSError, UnicodeError):
                continue
        return sorted(rows, key=lambda row: row['note_id'])

    def search(self, query: str, limit: int = 5) -> list[Note]:
        # 第一版是关键词检索：查询拆成词，标题命中的权重大于正文。
        # 没有语义向量，所以不同措辞可能搜不到；以后可以替换此方法。
        terms = list(dict.fromkeys(re.findall(r"[\w]+", query.casefold()))) # 将用户给点查询词全部变为小写 然后返回关键词
        if not terms:
            return []
        ranked = []
        for note in self.list(limit=None): # 把系统中所有笔记都拉出来准备检查
            title, body = note.title.casefold(), note.content.casefold() #把笔记标题和内容全部变为小写并进行赋值
            score = sum(4 * title.count(term) + body.count(term) for term in terms)
            if score:
                ranked.append((score, note))
        ranked.sort(key=lambda pair: (pair[0], pair[1].modified_at, pair[1].note_id), reverse=True)
        return [note for _, note in ranked[:limit]] # 把一个元组添加导rank当中，然后筛选得分前列返回元组的笔记
