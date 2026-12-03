"""隔离实验数据与重复写入保护；不采用正式笔记路径配置。"""
import hashlib
import json
import threading
from dataclasses import asdict
from pathlib import Path

from notes_repository import NotesRepository
from practice_repository import PracticeRepository
from learning_repository import LearningRepository
from study_plan_repository import StudyPlanRepository

def find_attachment(name, folders):
    """Return a scoped exact filename, None for an ordinary miss, or a typed read error."""
    from companion_harness.documents import safe_name
    from companion_harness.document_errors import DocumentError
    try:
        safe_name(name)
    except ValueError:
        raise DocumentError('invalid_reference', '附件名称无效；只接受当前工作区的真实文件名。',
                            field='filename', execution_state='not_started') from None
    import stat
    for folder in folders:
        folder = folder.resolve(strict=True)
        entry = folder / name
        path = entry.resolve()
        if not path.is_relative_to(folder):
            raise DocumentError('invalid_reference', '文件名没有指向可读取的附件。', field='filename',
                                execution_state='not_started')
        try:
            info = path.stat()
        except FileNotFoundError:
            if entry.is_symlink() or (folder / (name + '.meta.json')).exists():
                raise DocumentError('source_unavailable', '已登记的附件原件无法读取，请重新提供原件。') from None
            continue
        if stat.S_ISREG(info.st_mode):
            return path
        raise DocumentError('invalid_reference', '文件名没有指向普通附件。', field='filename',
                            execution_state='not_started')
    return None


# 这里就是建立一个沙箱
class Workspace: # 这个类在初始化的瞬间 就在你的硬盘上圈了一块地（root），并在里面建好了一堆设施（文件/数据库）。
    """
    输入空目录或已有实验目录；创建模拟材料和独立仓库。
workspace.root      # 实验数据根目录
workspace.notes     # 管理实验笔记的仓库对象
workspace.practice  # 管理练习的仓库对象
workspace.learning  # 管理学习记录的仓库对象
workspace.plans     # 管理学习计划的仓库对象
    并且提供一些基本方法进行交互
    
    """

    def __init__(self, root, thread_id='lab-thread'): # “自动化装修脚本”：默认会话兼容旧实验。
        self.root = Path(root).resolve() # 确定根目录 self.root。
        self.root.mkdir(parents=True, exist_ok=True) # 挂牌子
        marker = self.root / '.agent-lab'
        if not marker.exists() and any(self.root.iterdir()): # 第一次运行的时候，会预制一堆内容
            raise ValueError('请选择空目录或带 .agent-lab 标记的实验目录')
        marker.write_text('isolated learning lab', encoding='utf-8')
        self.lock = threading.RLock()  # 所有本进程写入串行，模型网络调用不占此锁。
        if not isinstance(thread_id, str) or not thread_id.strip() or len(thread_id) > 100:
            raise ValueError('会话编号需要1～100字符')
        self.thread_id = thread_id.strip()  # 由启动参数指定，不交给模型随意填写。
        self.notes = NotesRepository(self.root / 'notes')
        self.practice = PracticeRepository(self.root / 'learning.sqlite', 'lab-user') #创建一个联系档案管理系统的对象
        self.learning = LearningRepository(self.root / 'learning.sqlite', 'lab-user')
        self.plans = StudyPlanRepository(self.root / 'learning.sqlite', 'lab-user')
        self.assets = self.root / 'assets'
        self.assets.mkdir(exist_ok=True)
        self.receipts_path = self.root / 'receipts.json'
        self.receipts = json.loads(self.receipts_path.read_text(encoding='utf-8')) if self.receipts_path.exists() else {}
        if not (self.root / 'seeded').exists():
            self.notes.save('Python self', 'self 是实例方法的第一个参数的惯用名称，表示当前实例。self.name 访问实例属性。')
            self.notes.save('实例属性与类属性', '实例属性保存在各实例上；类属性定义在类上。实例访问时可能先找到自己的同名属性。')
            self.learning.record('Python self', 'review', '模拟记录：需要练习区分实例属性和类属性。')
            (self.assets / 'example.txt').write_text('学习附件：请解释 self.name 与类属性的关系。', encoding='utf-8')
            from PIL import Image, ImageDraw
            picture = Image.new('RGB', (420, 120), 'white')
            ImageDraw.Draw(picture).text((20, 40), 'self.name = "Alice"', fill='black')
            picture.save(self.assets / 'example.png')
            (self.root / 'seeded').write_text('1', encoding='utf-8')
        from .conversation_store import ConversationStore  # 对话事实完整留在实验库，不依赖进程内 history。
        from .plan_service import PlanService  # 复用已有计划仓库，补上草案和真实确认。
        from .practice_workflow import PracticeWorkflow  # 练习、阶段和学习证据的事务边界。
        self.conversation = ConversationStore(self.root / 'learning.sqlite', 'lab-user')
        self.plan_service = PlanService(self)
        self.workflow = PracticeWorkflow(self)

    def asset(self, name): # 获取路径，确保只能拿到assets文件夹里的路径
        """输入相对附件名；返回实验 assets 内的路径，拒绝越界及符号链接逃逸。"""
        path = (self.assets / name).resolve()
        if not path.is_relative_to(self.assets.resolve()) or not path.is_file():
            raise ValueError('附件必须位于实验 assets 目录')
        return path

    def text_attachment(self, name):
        """Check one exact text filename inside the teaching workspace."""
        return find_attachment(name, (self.assets,))

    def once(self, kind, key, arguments, action):
        """按操作键持久化回执；重复同参数写入复用结果，异参同键拒绝。"""
        if not key.strip() or len(key) > 120:
            raise ValueError('写操作必须提供稳定的 operation_key')
        identity = kind + ':' + key
        fingerprint = hashlib.sha256(json.dumps(arguments, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.lock:
            if identity in self.receipts:
                receipt = self.receipts[identity]
                if receipt['fingerprint'] != fingerprint:
                    raise ValueError('相同操作键不能改变参数')
                return receipt['result']
            result = action()
            self.receipts[identity] = {'fingerprint': fingerprint, 'result': result}
            temporary = self.receipts_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.receipts, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(self.receipts_path)
            return result  # 原仓库与 JSON 回执并非跨文件原子事务；异常退出不自动重放。

    def read_note(self, note_id):
        """返回实际正文和内容版本；版本用于更新时检测冲突。"""
        with self.lock:
            note = self.notes.read(note_id)
            version = hashlib.sha256(note.path.read_bytes()).hexdigest()
            return {'id': note.note_id, 'title': note.title, 'content': note.content,
                    'version': version, 'truncated': False}

    def update_note(self, note_id, content, expected_version, preserve_title=False, append_only=False):
        """替换实验笔记正文，检查版本并备份旧文件；不接收任意绝对路径。"""
        with self.lock:
            note = self.notes.read(note_id)
            original = note.path.read_bytes()
            if hashlib.sha256(original).hexdigest() != expected_version:
                from companion_harness.document_errors import DocumentError
                raise DocumentError('version_conflict','笔记版本不匹配，尚未写入；请重新读取完整正文及版本，再确认需要的修改。',
                                    field='expected_version',execution_state='not_started')
            if not content.strip():
                raise ValueError('正文为空')
            from companion_harness.note_commit import append_note_line, prepare_note_update
            if append_only:
                appended = append_note_line(original, content)
            else:
                content = prepare_note_update(note.content, content, preserve_title)
            backup = self.root / 'backups'
            backup.mkdir(exist_ok=True)
            (backup / (expected_version + '.md')).write_bytes(original)
            temporary = note.path.with_suffix('.tmp')
            if append_only:
                temporary.write_bytes(appended)
            else:
                temporary.write_text(content, encoding='utf-8')
            temporary.replace(note.path)
            return {'saved': True, 'note_id': note_id}
